"""Sharpen and noise reduction dialogs with a live preview. / Диалоги резкости и шумоподавления с предпросмотром в реальном времени.

The picture of the clip is processed by the very same ffmpeg filter that is used when rendering.
Картинка клипа обрабатывается тем же фильтром ffmpeg, что и при рендере.
"""
import os
import shutil
import tempfile

from PySide6.QtCore import Qt, QRectF, QPointF, QTimer, QThread, Signal
from PySide6.QtGui import QColor, QPainter, QImage, QPen
from PySide6.QtWidgets import (QDialog, QVBoxLayout, QHBoxLayout, QFormLayout, QPushButton, QLabel,
                               QSlider, QWidget, QGroupBox, QCheckBox, QComboBox, QSizePolicy)

from core.media import find_ffmpeg, run_tool
from core.model import (clip_sharpen, clip_denoise, clip_oldfilm, default_sharpen, default_denoise,
                        default_oldfilm, SHARPEN_METHODS, DENOISE_METHODS)
from core.render import sharpen_filter, denoise_filter, oldfilm_filter
from i18n import tr

WORK_WIDTH = 1280      # the preview picture is limited to this width / ширина картинки предпросмотра ограничена этим значением


def filter_picture(path, chain):
    """Run a filter chain on one picture; returns a QImage or None. / Применить цепочку фильтров к картинке; возвращает QImage или None."""
    try:
        result = run_tool([find_ffmpeg(), "-v", "error", "-i", path, "-vf",
                           "format=rgba," + chain + ",format=rgba", "-frames:v", "1",
                           "-f", "image2pipe", "-vcodec", "png", "-"], timeout=120)
    except Exception:
        return None
    if result.returncode != 0 or not result.stdout:
        return None
    image = QImage()
    return image if image.loadFromData(result.stdout, "PNG") else None


class _Job(QThread):
    """Processes the picture in the background so that the window stays responsive. / Обрабатывает картинку в фоне, чтобы окно не зависало."""
    done_picture = Signal(object)

    def __init__(self, path, chain, parent=None):
        super().__init__(parent)
        self.path = path
        self.chain = chain

    def run(self):
        self.done_picture.emit(filter_picture(self.path, self.chain))


class _ZoomCanvas(QWidget):
    """Picture view: fitted to the window or at 100 % (drag with the mouse to move). / Просмотр картинки: по размеру окна или 100 % (перетаскивание мышью)."""

    def __init__(self, parent=None):
        super().__init__(parent)
        self.image = None
        self.actual = False
        self.center = QPointF(0.5, 0.5)     # picture point in the middle of the view (0..1) / точка картинки в центре (0..1)
        self._drag = None
        self.setMinimumSize(520, 340)
        self.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Expanding)

    def _target(self):
        if self.image is None:
            return QRectF()
        area = QRectF(self.rect()).adjusted(8, 8, -8, -8)
        w, h = self.image.width(), self.image.height()
        if self.actual:
            return QRectF(area.center().x() - self.center.x() * w,
                          area.center().y() - self.center.y() * h, w, h)
        scale = min(area.width() / w, area.height() / h)
        return QRectF(area.center().x() - w * scale / 2, area.center().y() - h * scale / 2,
                      w * scale, h * scale)

    def paintEvent(self, event):
        p = QPainter(self)
        p.fillRect(self.rect(), QColor("#1e2328"))
        if self.image is None:
            return
        area = QRectF(self.rect()).adjusted(8, 8, -8, -8)
        p.setClipRect(area)
        p.setRenderHint(QPainter.SmoothPixmapTransform, not self.actual)
        p.drawImage(self._target(), self.image)

    def mousePressEvent(self, event):
        if self.actual and event.button() == Qt.LeftButton:
            self._drag = (event.position(), QPointF(self.center))
            self.setCursor(Qt.ClosedHandCursor)

    def mouseMoveEvent(self, event):
        if self._drag is not None and self.image is not None:
            start, center = self._drag
            delta = event.position() - start
            self.center = QPointF(
                max(0.0, min(1.0, center.x() - delta.x() / self.image.width())),
                max(0.0, min(1.0, center.y() - delta.y() / self.image.height())))
            self.update()

    def mouseReleaseEvent(self, event):
        self._drag = None
        self.setCursor(Qt.OpenHandCursor if self.actual else Qt.ArrowCursor)

    def set_actual(self, actual):
        self.actual = bool(actual)
        self.setCursor(Qt.OpenHandCursor if self.actual else Qt.ArrowCursor)
        self.update()


# kind -> (title key, [(method, name key, description key)], sliders)
# slider: (value key, label key, minimum, maximum, default)
SPECS = {
    "sharpen": {
        "title": "SHARPEN_TITLE",
        "methods": [("unsharp", "SHARPEN_M_UNSHARP", "SHARPEN_D_UNSHARP"),
                    ("cas", "SHARPEN_M_CAS", "SHARPEN_D_CAS")],
        "sliders": [("amount", "SHARPEN_AMOUNT", 1, 300, "%"),
                    ("radius", "SHARPEN_RADIUS", 1, 6, " px")],
        "note": "FILTER_NOTE",
    },
    "denoise": {
        "title": "DENOISE_TITLE",
        "methods": [("hqdn3d", "DENOISE_M_HQDN3D", "DENOISE_D_HQDN3D"),
                    ("nlmeans", "DENOISE_M_NLMEANS", "DENOISE_D_NLMEANS"),
                    ("atadenoise", "DENOISE_M_ATA", "DENOISE_D_ATA")],
        "sliders": [("strength", "DENOISE_STRENGTH", 1, 100, "%"),
                    ("temporal", "DENOISE_TEMPORAL", 0, 100, "%")],
        "note": "FILTER_NOTE_DENOISE",
    },
    # "Old film" (VHS look): one look, six strength sliders. / «Старая плёнка» (look VHS): один вид, шесть ползунков силы.
    "oldfilm": {
        "title": "OLDFILM_TITLE",
        "group": "OLDFILM_LOOK",
        "methods": [("vhs", "OLDFILM_M_VHS", "OLDFILM_D_VHS")],
        "sliders": [("bleed", "OLDFILM_BLEED", 0, 100, "%"),
                    ("soften", "OLDFILM_SOFTEN", 0, 100, "%"),
                    ("fade", "OLDFILM_FADE", 0, 100, "%"),
                    ("lines", "OLDFILM_LINES", 0, 100, "%"),
                    ("noise", "OLDFILM_NOISE", 0, 100, "%"),
                    ("jitter", "OLDFILM_JITTER", 0, 100, "%")],
        "note": "OLDFILM_NOTE",
    },
}
# Which sliders a method uses. / Какие ползунки использует метод.
USED = {"unsharp": ("amount", "radius"), "cas": ("amount",),
        "hqdn3d": ("strength", "temporal"), "nlmeans": ("strength",),
        "atadenoise": ("strength", "temporal"),
        "vhs": ("bleed", "soften", "fade", "lines", "noise", "jitter")}


class FilterDialog(QDialog):
    """Sharpen / noise reduction: method, sliders, live preview of one frame. / Резкость / шумоподавление: метод, ползунки, предпросмотр кадра."""

    def __init__(self, kind, sample, values=None, parent=None):
        super().__init__(parent)
        self.kind = kind
        spec = SPECS[kind]
        self.spec = spec
        self.setWindowTitle(tr(spec["title"]))
        self.setWindowFlags(self.windowFlags() | Qt.WindowMinimizeButtonHint
                            | Qt.WindowMaximizeButtonHint)
        self.resize(1000, 640)
        self.removed = False
        if kind == "sharpen":
            self.values = clip_sharpen({"sharpen": values}) if values else default_sharpen()
        elif kind == "oldfilm":
            self.values = clip_oldfilm({"oldfilm": values}) if values else default_oldfilm()
        else:
            self.values = clip_denoise({"denoise": values}) if values else default_denoise()

        if sample is None or sample.isNull():
            sample = QImage(640, 360, QImage.Format_RGB32)
            sample.fill(QColor("#808080"))
        if sample.width() > WORK_WIDTH:
            sample = sample.scaledToWidth(WORK_WIDTH, Qt.SmoothTransformation)
        self.original = sample.convertToFormat(QImage.Format_ARGB32)
        self.temp_dir = tempfile.mkdtemp(prefix="simplecut_flt_")
        self.src_path = os.path.join(self.temp_dir, "src.png")
        self.original.save(self.src_path, "PNG")

        root = QHBoxLayout(self)
        self.canvas = _ZoomCanvas()
        root.addWidget(self.canvas, 1)
        side = QVBoxLayout()
        root.addLayout(side)

        box = QGroupBox(tr(spec.get("group", "FILTER_METHOD")))
        column = QVBoxLayout(box)
        self.method = QComboBox()
        for method, name, _desc in spec["methods"]:
            self.method.addItem(tr(name), method)
        self.method.setCurrentIndex(max(0, self.method.findData(self.values.get("method", spec["methods"][0][0]))))
        column.addWidget(self.method)
        self.method.setVisible(len(spec["methods"]) > 1)     # a single look needs no choice / единственный вид не требует выбора
        self.description = QLabel("")
        self.description.setWordWrap(True)
        self.description.setMaximumWidth(300)
        self.description.setMinimumHeight(110)
        self.description.setAlignment(Qt.AlignTop | Qt.AlignLeft)
        column.addWidget(self.description)
        side.addWidget(box)

        params = QGroupBox(tr("FILTER_SETTINGS"))
        form = QFormLayout(params)
        self.sliders = {}
        self.labels = {}
        for key, label, low, high, unit in spec["sliders"]:
            self.sliders[key] = self._slider(form, key, label, low, high, unit)
        self.streaks = None
        if kind == "oldfilm":
            # Optional tracking streaks, off by default. / Необязательные полосы сбоя, по умолчанию выключены.
            self.streaks = QCheckBox(tr("OLDFILM_STREAKS"))
            self.streaks.setFocusPolicy(Qt.NoFocus)
            self.streaks.setChecked(bool(self.values.get("streaks")))
            self.streaks.toggled.connect(self._changed)
            form.addRow(self.streaks)
        side.addWidget(params)

        self.show_original = QCheckBox(tr("FILTER_ORIGINAL"))
        self.show_original.setFocusPolicy(Qt.NoFocus)
        self.show_original.toggled.connect(self._compose)
        side.addWidget(self.show_original)
        self.actual = QCheckBox(tr("FILTER_ZOOM"))
        self.actual.setFocusPolicy(Qt.NoFocus)
        self.actual.toggled.connect(self.canvas.set_actual)
        side.addWidget(self.actual)
        note = QLabel(tr(spec["note"]))
        note.setWordWrap(True)
        note.setMaximumWidth(300)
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
        remove = QPushButton(tr("FILTER_REMOVE"))
        remove.setEnabled(bool(values))
        remove.clicked.connect(self._remove)
        side.addWidget(remove)
        side.addStretch(1)

        self.result_image = None
        self._job = None
        self._dirty = False
        self._timer = QTimer(self)
        self._timer.setSingleShot(True)
        self._timer.timeout.connect(self._request)
        self.method.currentIndexChanged.connect(self._method_changed)
        self._load_values()
        self._method_changed()

    def _slider(self, form, key, label, low, high, unit):
        slider = QSlider(Qt.Horizontal)
        slider.setRange(low, high)
        slider.setFocusPolicy(Qt.NoFocus)
        text = QLabel("")
        text.setFixedWidth(text.fontMetrics().horizontalAdvance("300 %") + 6)
        text.setAlignment(Qt.AlignRight | Qt.AlignVCenter)
        slider.valueChanged.connect(
            lambda v, lab=text, u=unit: lab.setText("{}{}".format(v, u if u == " px" else " " + u)))
        slider.valueChanged.connect(self._changed)
        box = QWidget()
        line = QHBoxLayout(box)
        line.setContentsMargins(0, 0, 0, 0)
        line.addWidget(slider, 1)
        line.addWidget(text)
        name = QLabel(tr(label))
        form.addRow(name, box)
        self.labels[key] = (name, box, text)
        return slider

    def _load_values(self):
        for key, slider in self.sliders.items():
            slider.blockSignals(True)
            slider.setValue(int(self.values.get(key, slider.minimum())))
            slider.blockSignals(False)
            slider.valueChanged.emit(slider.value())

    def _method_changed(self, *_):
        method = self.method.currentData()
        for method_id, _name, desc in self.spec["methods"]:
            if method_id == method:
                self.description.setText(tr(desc))
        if self.kind == "sharpen":
            # CAS strength is 0..100 %. / Сила CAS — 0..100 %.
            self.sliders["amount"].setMaximum(300 if method == "unsharp" else 100)
        for key, slider in self.sliders.items():
            used = key in USED[method]
            slider.setEnabled(used)
            name, box, text = self.labels[key]
            name.setEnabled(used)
            text.setEnabled(used)
        self._request_later()

    def result_values(self):
        values = {"method": self.method.currentData()}
        for key, slider in self.sliders.items():
            values[key] = slider.value()
        if self.streaks is not None:
            values["streaks"] = 1 if self.streaks.isChecked() else 0
        return values

    def _chain(self):
        data = {self.kind: self.result_values()}
        if self.kind == "sharpen":
            return sharpen_filter(data)
        if self.kind == "oldfilm":
            # Sizes relative to the preview picture; the leading comma is dropped here. / Размеры относительно картинки предпросмотра; запятая в начале убирается.
            return oldfilm_filter(data, self.original.width(), self.original.height(), preview=True).lstrip(",")
        return denoise_filter(data)[0]

    # ---- live preview / предпросмотр в реальном времени ----
    def _changed(self, *_):
        self._request_later()

    def _request_later(self):
        self._timer.start(60)

    def _request(self):
        """Start processing; a running job only remembers that new values are waiting. / Запуск обработки; если задача идёт, только запоминаем, что есть новые значения."""
        if self._job is not None:
            self._dirty = True
            return
        chain = self._chain()
        if not chain:
            return
        self._dirty = False
        self._job = _Job(self.src_path, chain, self)
        self._job.done_picture.connect(self._job_done)
        self._job.finished.connect(self._job_finished)
        self._job.start()

    def _job_done(self, image):
        if image is not None:
            self.result_image = image
            self._compose()

    def _job_finished(self):
        job, self._job = self._job, None
        if job is not None:
            job.deleteLater()
        if self._dirty:
            self._request()

    def _compose(self, *_):
        show = self.original if (self.show_original.isChecked() or self.result_image is None) \
            else self.result_image
        self.canvas.image = show
        self.canvas.update()

    def _remove(self):
        self.removed = True
        self.accept()

    def done(self, code):
        # Let a running ffmpeg finish before the temporary files are removed.
        # Дожидаемся запущенного ffmpeg, прежде чем удалять временные файлы.
        self._timer.stop()
        if self._job is not None:
            self._dirty = False
            self._job.wait(130000)
        shutil.rmtree(self.temp_dir, ignore_errors=True)
        super().done(code)
