"""Green screen dialog with a live preview. / Диалог хромакея с предпросмотром в реальном времени.

The picture below the clip (the timeline without the selected clip) is the background; the picture of
the green screen clip is keyed by the very same ffmpeg filter that is used when rendering and laid over it.
Картинка под клипом (таймлайн без выбранного клипа) — фон; картинка клипа вырезается тем же фильтром
ffmpeg, что и при рендере, и накладывается поверх.
"""
import os
import shutil
import tempfile

from PySide6.QtCore import Qt, QRectF, Signal, QTimer, QThread
from PySide6.QtGui import QColor, QPainter, QImage, QPen
from PySide6.QtWidgets import (QDialog, QVBoxLayout, QHBoxLayout, QFormLayout, QPushButton,
                               QLabel, QSlider, QWidget, QGroupBox, QCheckBox, QSizePolicy)

from colorpick import pick_color
from core.media import find_ffmpeg, run_tool
from core.model import default_chroma, clip_chroma
from core.render import chroma_filter
from i18n import tr

WORK_WIDTH = 720


def key_picture(path, values):
    """Run the render filter on one picture; returns a QImage with alpha or None. / Применить фильтр рендера к картинке; возвращает QImage с альфой или None."""
    chain = chroma_filter({"chroma": values})
    try:
        result = run_tool([find_ffmpeg(), "-v", "error", "-i", path, "-vf",
                           "format=rgba," + chain + "format=rgba", "-frames:v", "1",
                           "-f", "image2pipe", "-vcodec", "png", "-"], timeout=20)
    except Exception:
        return None
    if result.returncode != 0 or not result.stdout:
        return None
    image = QImage()
    return image if image.loadFromData(result.stdout, "PNG") else None


class _KeyJob(QThread):
    """Keys the picture in the background so that the window stays responsive. / Вырезает картинку в фоне, чтобы окно не зависало."""
    keyed = Signal(object)

    def __init__(self, path, values, parent=None):
        super().__init__(parent)
        self.path = path
        self.values = dict(values)

    def run(self):
        self.keyed.emit(key_picture(self.path, self.values))


class _KeyCanvas(QWidget):
    picked = Signal(float, float)       # position in the picture, 0..1 / позиция на картинке, 0..1

    def __init__(self, parent=None):
        super().__init__(parent)
        self.image = None
        self.setMinimumSize(480, 300)
        self.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Expanding)
        self.setCursor(Qt.CrossCursor)

    def _target(self):
        if self.image is None:
            return QRectF()
        area = QRectF(self.rect()).adjusted(8, 8, -8, -8)
        w, h = self.image.width(), self.image.height()
        scale = min(area.width() / w, area.height() / h)
        return QRectF(area.center().x() - w * scale / 2, area.center().y() - h * scale / 2,
                      w * scale, h * scale)

    def paintEvent(self, event):
        p = QPainter(self)
        p.fillRect(self.rect(), QColor("#1e2328"))
        target = self._target()
        if not target.isEmpty():
            p.setRenderHint(QPainter.SmoothPixmapTransform, True)
            p.drawImage(target, self.image)
            p.setPen(QPen(QColor("#555d66"), 1))
            p.drawRect(target)

    def mousePressEvent(self, event):
        target = self._target()
        if event.button() == Qt.LeftButton and not target.isEmpty() \
                and target.contains(event.position()):
            self.picked.emit((event.position().x() - target.x()) / target.width(),
                             (event.position().y() - target.y()) / target.height())


def checkerboard(width, height):
    image = QImage(width, height, QImage.Format_ARGB32)
    painter = QPainter(image)
    for y in range(0, height, 12):
        for x in range(0, width, 12):
            painter.fillRect(x, y, 12, 12, QColor("#c8c8c8" if (x // 12 + y // 12) % 2 == 0
                                                   else "#969696"))
    painter.end()
    return image


class GreenScreenDialog(QDialog):
    def __init__(self, foreground, rect, background, project_size, chroma=None, parent=None):
        super().__init__(parent)
        self.setWindowTitle(tr("GREENSCREEN_TITLE"))
        self.setWindowFlags(self.windowFlags() | Qt.WindowMinimizeButtonHint
                            | Qt.WindowMaximizeButtonHint)
        self.resize(1000, 640)
        self.values = clip_chroma({"chroma": chroma}) if chroma else default_chroma()

        # Composition: background (or checkerboard) + clip picture in its rectangle.
        # Композиция: фон (или шахматка) + картинка клипа в своём прямоугольнике.
        if background is None or background.isNull():
            ratio = project_size[0] / float(project_size[1])
            background = checkerboard(WORK_WIDTH, max(2, int(WORK_WIDTH / ratio)))
        self.background = background.convertToFormat(QImage.Format_ARGB32)
        W, H = self.background.width(), self.background.height()
        self.rect_px = QRectF(rect[0] * W, rect[1] * H, rect[2] * W, rect[3] * H)
        if foreground is None or foreground.isNull():
            foreground = QImage(64, 36, QImage.Format_RGB32)
            foreground.fill(QColor("#00c800"))
        fw = max(2, int(self.rect_px.width()) // 2 * 2)
        fh = max(2, int(self.rect_px.height()) // 2 * 2)
        self.foreground = foreground.convertToFormat(QImage.Format_ARGB32).scaled(
            fw, fh, Qt.IgnoreAspectRatio, Qt.SmoothTransformation)
        self.temp_dir = tempfile.mkdtemp(prefix="simplecut_gs_")
        self.fg_path = os.path.join(self.temp_dir, "fg.png")
        self.foreground.save(self.fg_path, "PNG")

        root = QHBoxLayout(self)
        self.canvas = _KeyCanvas()
        self.canvas.picked.connect(self._picked)
        root.addWidget(self.canvas, 1)
        side = QVBoxLayout()
        root.addLayout(side)

        box = QGroupBox(tr("GREENSCREEN_COLOR"))
        column = QVBoxLayout(box)
        self.color_btn = QPushButton(tr("GREENSCREEN_PICK"))
        self.color_btn.setFocusPolicy(Qt.NoFocus)
        self.color_btn.clicked.connect(self._pick_dialog)
        column.addWidget(self.color_btn)
        hint = QLabel(tr("GREENSCREEN_CLICK_HINT"))
        hint.setWordWrap(True)
        hint.setMaximumWidth(280)
        column.addWidget(hint)
        side.addWidget(box)

        params = QGroupBox(tr("GREENSCREEN_PARAMS"))
        form = QFormLayout(params)
        self.tolerance = self._slider(1, 100, self.values["tolerance"], form, "GREENSCREEN_TOLERANCE")
        self.softness = self._slider(0, 100, self.values["softness"], form, "GREENSCREEN_SOFTNESS")
        self.despill = self._slider(0, 100, self.values["despill"], form, "GREENSCREEN_DESPILL")
        side.addWidget(params)

        self.show_original = QCheckBox(tr("GREENSCREEN_ORIGINAL"))
        self.show_original.setFocusPolicy(Qt.NoFocus)
        self.show_original.toggled.connect(self._compose)
        side.addWidget(self.show_original)
        note = QLabel(tr("GREENSCREEN_NOTE"))
        note.setWordWrap(True)
        note.setMaximumWidth(280)
        side.addWidget(note)
        side.addSpacing(14)
        row = QHBoxLayout()
        ok = QPushButton(tr("APPLY"))
        ok.setDefault(True)
        cancel = QPushButton(tr("CANCEL"))
        ok.clicked.connect(self.accept)
        cancel.clicked.connect(self.reject)
        row.addWidget(ok)
        row.addWidget(cancel)
        side.addLayout(row)
        side.addStretch(1)

        self.keyed = None
        self._job = None
        self._dirty = False
        self._timer = QTimer(self)
        self._timer.setSingleShot(True)
        self._timer.timeout.connect(self._request)
        self._swatch()
        self._compose()
        self._request()

    def _slider(self, low, high, value, form, key):
        slider = QSlider(Qt.Horizontal)
        slider.setRange(low, high)
        slider.setValue(value)
        slider.setFocusPolicy(Qt.NoFocus)
        label = QLabel("{} %".format(value))
        label.setFixedWidth(label.fontMetrics().horizontalAdvance("100 %") + 6)
        label.setAlignment(Qt.AlignRight | Qt.AlignVCenter)
        slider.valueChanged.connect(lambda v, lab=label: lab.setText("{} %".format(v)))
        slider.valueChanged.connect(self._changed)
        box = QWidget()
        row = QHBoxLayout(box)
        row.setContentsMargins(0, 0, 0, 0)
        row.addWidget(slider, 1)
        row.addWidget(label)
        form.addRow(tr(key), box)
        return slider

    def result_chroma(self):
        return {"color": self.values["color"], "tolerance": self.tolerance.value(),
                "softness": self.softness.value(), "despill": self.despill.value()}

    def _swatch(self):
        c = self.values["color"]
        text = "#000000" if QColor(c).lightness() > 128 else "#ffffff"
        self.color_btn.setStyleSheet("background:{};color:{};min-height:26px;".format(c, text))

    def _set_color(self, name):
        self.values["color"] = name
        self._swatch()
        self._request()

    def _pick_dialog(self):
        color = pick_color(QColor(self.values["color"]), self, tr("GREENSCREEN_PICK_TITLE"))
        if color.isValid():
            self._set_color(color.name())

    def _picked(self, fx, fy):
        """Click into the picture: take the colour of the clip picture at that spot. / Клик по картинке: берём цвет картинки клипа в этой точке."""
        x = fx * self.background.width() - self.rect_px.x()
        y = fy * self.background.height() - self.rect_px.y()
        if 0 <= x < self.rect_px.width() and 0 <= y < self.rect_px.height():
            px = int(x * self.foreground.width() / self.rect_px.width())
            py = int(y * self.foreground.height() / self.rect_px.height())
            px = max(0, min(self.foreground.width() - 1, px))
            py = max(0, min(self.foreground.height() - 1, py))
            self._set_color(self.foreground.pixelColor(px, py).name())

    # ---- live preview / предпросмотр в реальном времени ----
    def _changed(self, *_):
        self._timer.start(30)

    def _request(self):
        """Start keying; if a job is running only remember that new values are waiting. / Запуск вырезания; если задача идёт, только запоминаем, что есть новые значения."""
        if self._job is not None:
            self._dirty = True
            return
        self._dirty = False
        self._job = _KeyJob(self.fg_path, self.result_chroma(), self)
        self._job.keyed.connect(self._job_done)
        self._job.finished.connect(self._job_finished)
        self._job.start()

    def _job_done(self, image):
        if image is not None:
            self.keyed = image
            self._compose()

    def _job_finished(self):
        job, self._job = self._job, None
        if job is not None:
            job.deleteLater()
        if self._dirty:
            self._request()

    def _compose(self, *_):
        image = QImage(self.background)
        painter = QPainter(image)
        painter.setRenderHint(QPainter.SmoothPixmapTransform)
        layer = self.foreground if (self.show_original.isChecked() or self.keyed is None) else self.keyed
        painter.drawImage(self.rect_px, layer)
        painter.end()
        self.canvas.image = image
        self.canvas.update()

    def done(self, code):
        # Let a running ffmpeg finish before the temporary files are removed.
        # Дожидаемся запущенного ffmpeg, прежде чем удалять временные файлы.
        if self._job is not None:
            self._dirty = False
            self._job.wait(5000)
        shutil.rmtree(self.temp_dir, ignore_errors=True)
        super().done(code)
