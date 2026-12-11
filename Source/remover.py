"""SimpleCut object remover window. / Окно удаления объектов SimpleCut.

Regions of the source frame are covered with a solid colour, blurred or "smeared"
from the surrounding pixels (X / Y mix). The effect is applied only at render time.
Области исходного кадра закрашиваются, размываются или «растягиваются» из окружающих
пикселей (смесь X / Y). Эффект применяется только при рендере.
"""
import copy
import math
from itertools import accumulate

from PySide6.QtCore import Qt, QRectF, QPointF, Signal, QTimer, QEvent
from PySide6.QtGui import QColor, QPainter, QPen, QImage, QBrush
from PySide6.QtWidgets import (
    QDialog, QVBoxLayout, QHBoxLayout, QFormLayout, QSpinBox, QCheckBox, QPushButton,
    QLabel, QSlider, QWidget, QGroupBox, QRadioButton, QListWidget, QMenu,
    QStackedWidget, QSizePolicy, QApplication, QAbstractSpinBox, QLineEdit
)

from colorpick import pick_color
from core.model import default_remover, clip_removers, BLUR_MAX
from i18n import tr

TYPES = ("solid", "blur", "xy", "pixelate")
HANDLE = 7  # handle size in px / размер маркера в пикселях


def _fit(area, width, height):
    """Largest rectangle of the image ratio inside area. / Наибольший прямоугольник с пропорциями кадра."""
    if width <= 0 or height <= 0 or area.width() <= 0 or area.height() <= 0:
        return QRectF()
    scale = min(area.width() / width, area.height() / height)
    w, h = width * scale, height * scale
    return QRectF(area.center().x() - w / 2, area.center().y() - h / 2, w, h)


def box_blur_rows(rows, radius):
    """One box-blur pass over every row, edge pixels replicated. / Один проход размытия по строкам, края повторяются."""
    if radius <= 0:
        return rows
    size = 2 * radius + 1
    result = []
    for row in rows:
        padded = [row[0]] * radius + list(row) + [row[-1]] * radius
        acc = list(accumulate(padded, initial=0))
        result.append([(acc[i + size] - acc[i]) / size for i in range(len(row))])
    return result


def _box_radii(sigma, passes=3):
    """Box widths whose combined variance equals sigma squared (Kutskir). / Ширины боксов, суммарная дисперсия которых равна sigma²."""
    ideal = math.sqrt(12.0 * sigma * sigma / passes + 1.0)
    low = int(math.floor(ideal))
    if low % 2 == 0:
        low -= 1
    low = max(1, low)
    high = low + 2
    count = int(round((12.0 * sigma * sigma - passes * low * low - 4.0 * passes * low - 3.0 * passes)
                      / (-4.0 * low - 4.0)))
    return [(low if i < count else high) // 2 for i in range(passes)]


def blur_plane(rows, sigma):
    """Gaussian blur of one colour plane (three box passes per direction). / Гауссово размытие одной цветовой плоскости (три прохода боксов на направление)."""
    radii = _box_radii(sigma)
    if max(radii) <= 0:
        return rows
    for radius in radii:
        rows = box_blur_rows(rows, radius)
    cols = [list(c) for c in zip(*rows)]
    for radius in radii:
        cols = box_blur_rows(cols, radius)
    return [list(r) for r in zip(*cols)]


def mix_ramp(fraction):
    """How far the X (or Y) stretch has moved from the first to the second neighbour; matches the
    area-scaling used by ffmpeg. / Положение растяжения между соседями; совпадает с масштабированием
    area в ffmpeg."""
    return max(0.0, min(1.0, 2.0 * fraction - 0.5))


def _planes(image):
    image = image.convertToFormat(QImage.Format_RGB888)
    w, h, stride = image.width(), image.height(), image.bytesPerLine()
    data = bytes(image.constBits())
    return [[list(data[y * stride + c: y * stride + 3 * w: 3]) for y in range(h)]
            for c in range(3)], w, h


def _image_from_planes(planes, w, h):
    stride = (3 * w + 3) // 4 * 4
    out = bytearray(stride * h)
    for c in range(3):
        for y in range(h):
            row = planes[c][y]
            out[y * stride + c: y * stride + 3 * w: 3] = bytes(
                max(0, min(255, int(v + 0.5))) for v in row)
    return QImage(bytes(out), w, h, stride, QImage.Format_RGB888).copy()


def blur_image(image, sigma):
    if sigma < 0.3:
        return image
    planes, w, h = _planes(image)
    return _image_from_planes([blur_plane(p, sigma) for p in planes], w, h)


WORK_SIZE = 420  # longest side of a blur working image / наибольшая сторона рабочего изображения


def render_patch(image, item):
    """Preview of one region computed like the ffmpeg render. / Предпросмотр области, рассчитанный так же, как рендер ffmpeg.
    Returns (QImage, smooth) where smooth=False means 'enlarge without smoothing'."""
    iw, ih = image.width(), image.height()
    x = max(0, min(iw - 2, int(round(item["x"] * iw))))
    y = max(0, min(ih - 2, int(round(item["y"] * ih))))
    w = max(2, min(iw - x, int(round(item["w"] * iw))))
    h = max(2, min(ih - y, int(round(item["h"] * ih))))
    sigma = max(0.1, item["blur"] * ih / 1080.0)
    if item["type"] == "pixelate":
        block = max(2, int(round(item["block"] * ih / 1080.0)))
        small = image.copy(x, y, w, h).scaled(max(1, -(-w // block)), max(1, -(-h // block)),
                                              Qt.IgnoreAspectRatio, Qt.SmoothTransformation)
        return small, False
    if item["type"] == "blur":
        margin = int(math.ceil(3 * sigma))
        mx, my = max(0, x - margin), max(0, y - margin)
        mw, mh = min(iw, x + w + margin) - mx, min(ih, y + h + margin) - my
        factor = min(1.0, WORK_SIZE / float(max(mw, mh)))
        work = image.copy(mx, my, mw, mh)
        if factor < 1.0:
            work = work.scaled(max(2, int(mw * factor)), max(2, int(mh * factor)),
                               Qt.IgnoreAspectRatio, Qt.SmoothTransformation)
        work = blur_image(work, sigma * factor)
        sx, sy = work.width() / float(mw), work.height() / float(mh)
        return work.copy(int((x - mx) * sx), int((y - my) * sy),
                         max(1, int(w * sx)), max(1, int(h * sy))), True
    # XY: stretch the neighbouring pixel columns / rows over the region
    # XY: растягиваем соседние столбцы / строки пикселей на область
    cw, ch = min(w, 160), min(h, 160)
    xl, xr = max(0, x - 1), min(iw - 1, x + w)
    yt, yb = max(0, y - 1), min(ih - 1, y + h)
    left = [image.pixelColor(xl, y + int((j + 0.5) * h / ch)) for j in range(ch)]
    right = [image.pixelColor(xr, y + int((j + 0.5) * h / ch)) for j in range(ch)]
    top = [image.pixelColor(x + int((i + 0.5) * w / cw), yt) for i in range(cw)]
    bottom = [image.pixelColor(x + int((i + 0.5) * w / cw), yb) for i in range(cw)]
    mix = item["mix"]
    planes = [[[0.0] * cw for _ in range(ch)] for _ in range(3)]
    # Side choice: "left" / "right" / "top" / "bottom" use only that neighbour.
    # Выбор стороны: «слева» / «справа» / «сверху» / «снизу» используют только этого соседа.
    xs, ys = item.get("xs", "both"), item.get("ys", "both")
    for j in range(ch):
        ty = 0.0 if ys == "top" else 1.0 if ys == "bottom" else mix_ramp((j + 0.5) / ch)
        for i in range(cw):
            tx = 0.0 if xs == "left" else 1.0 if xs == "right" else mix_ramp((i + 0.5) / cw)
            for c, getter in enumerate(("red", "green", "blue")):
                vx = getattr(left[j], getter)() * (1 - tx) + getattr(right[j], getter)() * tx
                vy = getattr(top[i], getter)() * (1 - ty) + getattr(bottom[i], getter)() * ty
                planes[c][j][i] = vx * (1 - mix) + vy * mix
    if item["xy_blur"]:
        planes = [blur_plane(p, sigma * cw / float(w)) for p in planes]
    return _image_from_planes(planes, cw, ch), True


class _RemoverCanvas(QWidget):
    """Frame with draggable regions. / Кадр с перетаскиваемыми областями."""
    changed = Signal()
    picked = Signal(int)

    def __init__(self, image, items, parent=None):
        super().__init__(parent)
        self.image = image
        self.items = items
        self.current = -1
        self._drag = None
        self.setMinimumSize(420, 300)
        self.setMouseTracking(True)
        self.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Expanding)
        self._cache = {}
        self._hold = False        # no heavy previews while moving / нет тяжёлого предпросмотра при движении
        self._hold_timer = QTimer(self)
        self._hold_timer.setSingleShot(True)
        self._hold_timer.timeout.connect(self._release_hold)
        self.setFocusPolicy(Qt.StrongFocus)

    def hold_for(self, ms):
        """Pause the expensive preview until changes have settled. / Приостановить тяжёлый предпросмотр, пока правки не закончатся."""
        self._hold = True
        self._hold_timer.start(ms)

    def _release_hold(self):
        if self._drag is None:
            self._hold = False
            self.update()

    def frame_rect(self):
        return _fit(QRectF(self.rect()).adjusted(8, 8, -8, -8), self.image.width(), self.image.height())

    def _rect_of(self, item):
        f = self.frame_rect()
        return QRectF(f.x() + item["x"] * f.width(), f.y() + item["y"] * f.height(),
                      item["w"] * f.width(), item["h"] * f.height())

    def _handles(self, r):
        cx, cy = r.center().x(), r.center().y()
        return {"tl": QPointF(r.left(), r.top()), "t": QPointF(cx, r.top()),
                "tr": QPointF(r.right(), r.top()), "r": QPointF(r.right(), cy),
                "br": QPointF(r.right(), r.bottom()), "b": QPointF(cx, r.bottom()),
                "bl": QPointF(r.left(), r.bottom()), "l": QPointF(r.left(), cy)}

    def paintEvent(self, event):
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        p.fillRect(self.rect(), QColor("#1e2328"))
        f = self.frame_rect()
        if f.isEmpty():
            return
        p.drawImage(f, self.image)
        for n, item in enumerate(self.items):
            r = self._rect_of(item)
            if item["type"] == "solid":
                c = QColor(item["color"])
                c.setAlphaF(item["alpha"])
                p.fillRect(r, c)
            else:
                key = (item["type"], round(item["x"], 4), round(item["y"], 4), round(item["w"], 4),
                       round(item["h"], 4), round(item["mix"], 2), item["xy_blur"],
                       round(item["blur"]), item["block"], item["xs"], item["ys"])
                if key not in self._cache and not self._hold:
                    if len(self._cache) > 24:
                        self._cache.clear()
                    QApplication.setOverrideCursor(Qt.WaitCursor)
                    try:
                        self._cache[key] = render_patch(self.image, item)
                    finally:
                        QApplication.restoreOverrideCursor()
                if key in self._cache:
                    patch, smooth = self._cache[key]
                    p.save()
                    p.setRenderHint(QPainter.SmoothPixmapTransform, smooth)
                    p.drawImage(r, patch)
                    p.restore()
            sel = n == self.current
            p.setPen(QPen(QColor("#6e9bc8" if sel else "#d0d6dc"), 2 if sel else 1,
                          Qt.SolidLine if sel else Qt.DashLine))
            p.setBrush(Qt.NoBrush)
            p.drawRect(r)
            # Number centred in the frame, with a dark outline for readability.
            # Номер по центру рамки с тёмной обводкой для читаемости.
            p.setPen(QColor("#000000"))
            p.drawText(r.translated(1, 1), Qt.AlignCenter, str(n + 1))
            p.setPen(QColor("#ffffff"))
            p.drawText(r, Qt.AlignCenter, str(n + 1))
        if 0 <= self.current < len(self.items):
            r = self._rect_of(self.items[self.current])
            p.setPen(QPen(QColor("#6e9bc8"), 1))
            p.setBrush(QBrush(QColor("#ffffff")))
            for pt in self._handles(r).values():
                p.drawRect(QRectF(pt.x() - HANDLE / 2, pt.y() - HANDLE / 2, HANDLE, HANDLE))

    def _hit(self, pos):
        if 0 <= self.current < len(self.items):
            for name, pt in self._handles(self._rect_of(self.items[self.current])).items():
                if abs(pos.x() - pt.x()) <= HANDLE and abs(pos.y() - pt.y()) <= HANDLE:
                    return self.current, name
        for n in range(len(self.items) - 1, -1, -1):
            if self._rect_of(self.items[n]).contains(pos):
                return n, "move"
        return -1, None

    def mousePressEvent(self, event):
        if event.button() != Qt.LeftButton:
            return
        n, mode = self._hit(event.position())
        if n >= 0:
            self.current = n
            self.picked.emit(n)
            item = self.items[n]
            self._drag = (mode, event.position(), dict(item))
            self._hold = True
        elif self.current != -1:
            # A click on an empty spot deselects: all regions get the plain dashed frame.
            # Клик по пустому месту снимает выбор: у всех областей обычная пунктирная рамка.
            self.current = -1
            self.picked.emit(-1)
        self.setFocus()
        self.update()

    def mouseMoveEvent(self, event):
        pos = event.position()
        if self._drag is None:
            n, mode = self._hit(pos)
            cursors = {"move": Qt.SizeAllCursor, "l": Qt.SizeHorCursor, "r": Qt.SizeHorCursor,
                       "t": Qt.SizeVerCursor, "b": Qt.SizeVerCursor, "tl": Qt.SizeFDiagCursor,
                       "br": Qt.SizeFDiagCursor, "tr": Qt.SizeBDiagCursor, "bl": Qt.SizeBDiagCursor}
            self.setCursor(cursors.get(mode, Qt.ArrowCursor))
            return
        mode, start, orig = self._drag
        f = self.frame_rect()
        if f.isEmpty():
            return
        dx, dy = (pos.x() - start.x()) / f.width(), (pos.y() - start.y()) / f.height()
        left, top = orig["x"], orig["y"]
        right, bottom = orig["x"] + orig["w"], orig["y"] + orig["h"]
        if mode == "move":
            left = max(0.0, min(1.0 - orig["w"], left + dx))
            top = max(0.0, min(1.0 - orig["h"], top + dy))
            right, bottom = left + orig["w"], top + orig["h"]
        else:
            if "l" in mode:
                left = max(0.0, min(right - 0.01, left + dx))
            if "r" in mode:
                right = min(1.0, max(left + 0.01, right + dx))
            if "t" in mode:
                top = max(0.0, min(bottom - 0.01, top + dy))
            if "b" in mode:
                bottom = min(1.0, max(top + 0.01, bottom + dy))
        item = self.items[self.current]
        item.update(x=left, y=top, w=right - left, h=bottom - top)
        self.changed.emit()
        self.update()

    def mouseReleaseEvent(self, event):
        # The final coordinates are known now: compute the preview. / Координаты окончательны: считаем предпросмотр.
        self._drag = None
        self._hold = False
        self.update()

    def wheelEvent(self, event):
        """Mouse wheel enlarges / shrinks the selected region around its centre. / Колесо мыши увеличивает / уменьшает выбранную область вокруг центра."""
        if not (0 <= self.current < len(self.items)):
            event.ignore()
            return
        steps = event.angleDelta().y() / 120.0
        if steps == 0:
            return
        item = self.items[self.current]
        factor = 1.06 ** steps
        cx, cy = item["x"] + item["w"] / 2.0, item["y"] + item["h"] / 2.0
        w = max(0.01, min(1.0, item["w"] * factor))
        h = max(0.01, min(1.0, item["h"] * factor))
        x = max(0.0, min(1.0 - w, cx - w / 2.0))
        y = max(0.0, min(1.0 - h, cy - h / 2.0))
        item.update(x=x, y=y, w=w, h=h)
        self.hold_for(220)
        self.changed.emit()
        self.update()
        event.accept()


class ObjectRemoverDialog(QDialog):
    def __init__(self, image, items, parent=None):
        super().__init__(parent)
        self.setWindowTitle(tr("REMOVER_TITLE"))
        self.setWindowFlags(self.windowFlags() | Qt.WindowMinimizeButtonHint
                            | Qt.WindowMaximizeButtonHint)
        self.resize(1000, 640)
        self.image = image if image is not None and not image.isNull() else _blank()
        self.iw, self.ih = self.image.width(), self.image.height()
        self.items = copy.deepcopy(clip_removers({"removers": items}))
        self._syncing = False

        root = QHBoxLayout(self)
        self.canvas = _RemoverCanvas(self.image, self.items)
        root.addWidget(self.canvas, 1)
        side = QVBoxLayout()
        root.addLayout(side)

        # Operation type / Тип операции
        box = QGroupBox(tr("REMOVER_TYPE"))
        col = QVBoxLayout(box)
        self.radios = {}
        for key, label in (("solid", "REMOVER_SOLID"), ("blur", "REMOVER_BLUR"), ("xy", "REMOVER_XY"),
                           ("pixelate", "REMOVER_PIXELATE")):
            radio = QRadioButton(tr(label))
            radio.toggled.connect(lambda on, k=key: on and self._type_changed(k))
            self.radios[key] = radio
            col.addWidget(radio)
        self.radios["solid"].setChecked(True)
        row = QHBoxLayout()
        self.add_btn = QPushButton(tr("REMOVER_ADD"))
        self.del_btn = QPushButton(tr("DELETE"))
        self.add_btn.clicked.connect(self.add_item)
        self.del_btn.clicked.connect(self.delete_item)
        row.addWidget(self.add_btn)
        row.addWidget(self.del_btn)
        col.addLayout(row)
        side.addWidget(box)

        # Entries / Записи
        self.list = QListWidget()
        self.list.setMaximumHeight(120)
        self.list.itemSelectionChanged.connect(self._selection_cleared)
        self.list.currentRowChanged.connect(self._row_changed)
        self.list.setContextMenuPolicy(Qt.CustomContextMenu)
        self.list.customContextMenuRequested.connect(self._list_menu)
        side.addWidget(self.list)

        # Geometry in source pixels / Геометрия в пикселях источника
        geo = QGroupBox(tr("REMOVER_REGION"))
        form = QFormLayout(geo)
        self.fields = {}
        for key, label, top in (("x", "X", self.iw), ("y", "Y", self.ih),
                                ("w", tr("REMOVER_W"), self.iw), ("h", tr("REMOVER_H"), self.ih)):
            spin = QSpinBox()
            spin.setRange(0 if key in "xy" else 2, max(2, top))
            spin.setKeyboardTracking(False)
            spin.valueChanged.connect(self._field_changed)
            self.fields[key] = spin
            form.addRow(label, spin)
        side.addWidget(geo)

        # Parameters per type / Параметры по типам
        self.stack = QStackedWidget()
        side.addWidget(self.stack)
        page = QWidget()
        form = QFormLayout(page)
        self.color_btn = QPushButton()
        self.color_btn.clicked.connect(self._pick_color)
        form.addRow(tr("REMOVER_COLOR"), self.color_btn)
        self.alpha = self._slider(0, 100, self._param_changed)
        self.alpha_label = QLabel("0 %")
        form.addRow(tr("REMOVER_TRANSPARENCY"), self._with_label(self.alpha, self.alpha_label, "{} %"))
        self.stack.addWidget(page)

        page = QWidget()
        form = QFormLayout(page)
        self.blur = self._slider(0, int(BLUR_MAX), self._param_changed)
        self.blur_label = QLabel("0")
        form.addRow(tr("REMOVER_BLUR"), self._with_label(self.blur, self.blur_label, "{}"))
        self.stack.addWidget(page)

        page = QWidget()
        form = QFormLayout(page)
        self.mix = self._slider(0, 100, self._param_changed)
        mix_row = QHBoxLayout()
        mix_row.addWidget(QLabel("X"))
        mix_row.addWidget(self.mix, 1)
        mix_row.addWidget(QLabel("Y"))
        form.addRow(mix_row)
        self.xy_blur = QCheckBox(tr("REMOVER_XY_BLUR"))
        self.xy_blur.toggled.connect(self._param_changed)
        self.xy_int = self._slider(0, int(BLUR_MAX), self._param_changed)
        self.xy_label = QLabel("0")
        # Checkbox "Blur" with its trackbar to the right / Флажок «Размытие» с ползунком справа
        blur_row = QHBoxLayout()
        blur_row.addWidget(self.xy_blur)
        blur_row.addWidget(self._with_label(self.xy_int, self.xy_label, "{}"), 1)
        form.addRow(blur_row)
        # Which neighbouring pixels are taken: X (left / right) and Y (top / bottom).
        # Какие соседние пиксели берутся: X (слева / справа) и Y (сверху / снизу).
        self.side_radios = {}
        sides = QHBoxLayout()
        for axis, title, options in (
                ("xs", "X", (("both", "REMOVER_BOTH"), ("left", "REMOVER_LEFT"),
                                          ("right", "REMOVER_RIGHT"))),
                ("ys", "Y", (("both", "REMOVER_BOTH"), ("top", "REMOVER_TOP"),
                                          ("bottom", "REMOVER_BOTTOM")))):
            group = QGroupBox(title)
            column = QVBoxLayout(group)
            for value, label in options:
                radio = QRadioButton(tr(label))
                radio.toggled.connect(
                    lambda on, a=axis, v=value: on and self._side_changed(a, v))
                self.side_radios[(axis, value)] = radio
                column.addWidget(radio)
            self.side_radios[(axis, "both")].setChecked(True)
            sides.addWidget(group)
        form.addRow(sides)
        self.stack.addWidget(page)

        page = QWidget()
        form = QFormLayout(page)
        self.block = self._slider(2, 200, self._param_changed)
        self.block_label = QLabel("16")
        form.addRow(tr("REMOVER_BLOCK"), self._with_label(self.block, self.block_label, "{}"))
        self.stack.addWidget(page)

        note = QLabel(tr("REMOVER_HINT"))
        note.setWordWrap(True)
        note.setMaximumWidth(280)
        side.addWidget(note)
        side.addSpacing(14)
        buttons = QHBoxLayout()
        ok = QPushButton(tr("APPLY"))
        ok.setDefault(True)
        cancel = QPushButton(tr("CANCEL"))
        ok.clicked.connect(self.accept)
        cancel.clicked.connect(self.reject)
        buttons.addWidget(ok)
        buttons.addWidget(cancel)
        side.addLayout(buttons)
        side.addStretch(1)

        # Clicking these must not take the keyboard focus away from the frame, so the arrow keys
        # and the wheel keep working for the selected region.
        # Эти элементы не забирают фокус клавиатуры у рамки, чтобы стрелки и колесо продолжали
        # работать для выбранной области.
        for widget in (list(self.radios.values()) + [self.add_btn, self.del_btn, ok, cancel,
                       self.color_btn, self.alpha, self.blur, self.mix, self.xy_int, self.block,
                       self.xy_blur] + list(self.side_radios.values())):
            widget.setFocusPolicy(Qt.NoFocus)

        self.canvas.changed.connect(self._canvas_changed)
        self.canvas.picked.connect(self._canvas_picked)
        self._refresh_list()
        if self.items:
            self.list.setCurrentRow(0)
        self._enable()

    @staticmethod
    def _with_label(slider, label, pattern):
        """Slider with its current value shown next to it. / Ползунок с текущим значением рядом."""
        box = QWidget()
        row = QHBoxLayout(box)
        row.setContentsMargins(0, 0, 0, 0)
        row.addWidget(slider, 1)
        # Fixed width: "5 %" and "100 %" occupy the same space, the frame does not jump.
        # Фиксированная ширина: «5 %» и «100 %» занимают одно место, рамка не прыгает.
        label.setFixedWidth(label.fontMetrics().horizontalAdvance(pattern.format(100)) + 6)
        label.setAlignment(Qt.AlignRight | Qt.AlignVCenter)
        row.addWidget(label)
        slider.valueChanged.connect(lambda v: label.setText(pattern.format(v)))
        return box

    @staticmethod
    def _slider(low, high, slot):
        s = QSlider(Qt.Horizontal)
        s.setRange(low, high)
        s.valueChanged.connect(slot)
        return s

    def result_items(self):
        return copy.deepcopy(self.items)

    def _current(self):
        row = self.canvas.current
        return self.items[row] if 0 <= row < len(self.items) else None

    def _enable(self):
        on = self._current() is not None
        for w in list(self.fields.values()) + [self.stack, self.del_btn]:
            w.setEnabled(on)

    def _refresh_list(self):
        self.list.blockSignals(True)
        self.list.clear()
        for n in range(len(self.items)):
            self.list.addItem(str(n + 1))
        self.list.setCurrentRow(self.canvas.current)
        self.list.blockSignals(False)

    def _load_item(self):
        item = self._current()
        self._syncing = True
        if item is not None:
            self.fields["x"].setValue(int(round(item["x"] * self.iw)))
            self.fields["y"].setValue(int(round(item["y"] * self.ih)))
            self.fields["w"].setValue(int(round(item["w"] * self.iw)))
            self.fields["h"].setValue(int(round(item["h"] * self.ih)))
            self.radios[item["type"]].setChecked(True)
            self.stack.setCurrentIndex(TYPES.index(item["type"]))
            self.color_btn.setStyleSheet("background:%s;min-height:20px;" % item["color"])
            self.alpha.setValue(int(round((1.0 - item["alpha"]) * 100)))
            self.blur.setValue(int(round(item["blur"])))
            self.mix.setValue(int(round(item["mix"] * 100)))
            self.xy_blur.setChecked(item["xy_blur"])
            self.side_radios[("xs", item["xs"])].setChecked(True)
            self.side_radios[("ys", item["ys"])].setChecked(True)
            self.xy_int.setValue(int(round(item["blur"])))
            self.block.setValue(int(item["block"]))
        self._syncing = False
        self._enable()

    def _selection_cleared(self):
        """Clicking an empty part of the list also deselects. / Клик по пустой части списка тоже снимает выбор."""
        if not self.list.selectedItems() and self.canvas.current != -1:
            self.canvas.current = -1
            self.canvas.update()
            self._load_item()

    def _row_changed(self, row):
        self.canvas.current = row
        self.canvas.update()
        self._load_item()

    def _canvas_picked(self, row):
        self.list.blockSignals(True)
        if row < 0:
            self.list.clearSelection()
        self.list.setCurrentRow(row)
        if row < 0:
            self.list.clearSelection()
        self.list.blockSignals(False)
        self._load_item()

    def _canvas_changed(self):
        item = self._current()
        if item is None:
            return
        self._syncing = True
        for key, top in (("x", self.iw), ("y", self.ih), ("w", self.iw), ("h", self.ih)):
            self.fields[key].setValue(int(round(item[key] * top)))
        self._syncing = False

    def _field_changed(self, _value=None):
        item = self._current()
        if item is None or self._syncing:
            return
        x, y = self.fields["x"].value(), self.fields["y"].value()
        w = min(self.fields["w"].value(), self.iw - x)
        h = min(self.fields["h"].value(), self.ih - y)
        item.update(x=x / self.iw, y=y / self.ih, w=max(2, w) / self.iw, h=max(2, h) / self.ih)
        self.canvas.hold_for(200)
        self.canvas.update()

    def _type_changed(self, kind):
        if self._syncing:
            return
        item = self._current()
        if item is not None:
            item["type"] = kind
            self.stack.setCurrentIndex(TYPES.index(kind))
            self.canvas.hold_for(50)
            self.canvas.update()

    def _side_changed(self, axis, value):
        item = self._current()
        if item is None or self._syncing:
            return
        item[axis] = value
        self.canvas.hold_for(120)
        self.canvas.update()

    def _param_changed(self, *_):
        item = self._current()
        if item is None or self._syncing:
            return
        item["alpha"] = 1.0 - self.alpha.value() / 100.0
        item["mix"] = self.mix.value() / 100.0
        item["xy_blur"] = self.xy_blur.isChecked()
        item["block"] = self.block.value()
        sender = self.sender()
        if sender is self.xy_int:
            item["blur"] = float(self.xy_int.value())
        elif sender is self.blur:
            item["blur"] = float(self.blur.value())
        self.canvas.hold_for(200)
        self.canvas.update()

    def _pick_color(self):
        item = self._current()
        if item is None:
            return
        color = pick_color(QColor(item["color"]), self, tr("COLOR_PICK_TITLE"))
        if color.isValid():
            item["color"] = color.name()
            self.color_btn.setStyleSheet("background:%s;min-height:20px;" % item["color"])
            self.canvas.update()

    def add_item(self):
        kind = next(k for k, r in self.radios.items() if r.isChecked())
        n = len(self.items)
        # Slightly shifted so that new regions do not hide each other.
        # Небольшой сдвиг, чтобы новые области не перекрывали друг друга.
        offset = (n % 6) * 0.03
        self.items.append(default_remover(kind, 0.4 + offset - 0.075, 0.4 + offset - 0.075, 0.2, 0.2))
        self.canvas.current = len(self.items) - 1
        self._refresh_list()
        self._load_item()
        self.canvas.update()

    def delete_item(self, row=None):
        row = self.canvas.current if not isinstance(row, int) else row
        if 0 <= row < len(self.items):
            current = self.canvas.current
            del self.items[row]
            self.canvas._cache.clear()
            if current == row:
                self.canvas.current = min(row, len(self.items) - 1)
            elif current > row:
                self.canvas.current = current - 1
            self._refresh_list()
            self._load_item()
            self.canvas.update()

    def nudge(self, dx, dy, big=False):
        """Move the selected region by whole source pixels. / Сдвинуть выбранную область на целые пиксели источника."""
        item = self._current()
        if item is None:
            return False
        step = 10 if big else 1
        item["x"] = max(0.0, min(1.0 - item["w"], item["x"] + dx * step / float(self.iw)))
        item["y"] = max(0.0, min(1.0 - item["h"], item["y"] + dy * step / float(self.ih)))
        self._canvas_changed()
        self.canvas.hold_for(220)
        self.canvas.update()
        return True

    ARROWS = {Qt.Key_Left: (-1, 0), Qt.Key_Right: (1, 0), Qt.Key_Up: (0, -1), Qt.Key_Down: (0, 1)}

    def showEvent(self, event):
        super().showEvent(event)
        QApplication.instance().installEventFilter(self)

    def hideEvent(self, event):
        QApplication.instance().removeEventFilter(self)
        super().hideEvent(event)

    def eventFilter(self, obj, event):
        # While this window is active the arrow keys move the selected region (except inside
        # number fields), whatever widget has focus; with no selection they do nothing.
        # Пока окно активно, стрелки двигают выбранную область (кроме полей ввода чисел),
        # какой бы виджет ни имел фокус; без выбора они ничего не делают.
        if event.type() == QEvent.KeyPress and self.isActiveWindow():
            focus = QApplication.focusWidget()
            typing = isinstance(focus, (QAbstractSpinBox, QLineEdit))
            if event.key() in self.ARROWS and not typing:
                # Without a selected region the arrow keys do nothing at all.
                # Без выбранной области стрелки не делают ничего.
                if self._current() is None:
                    return True
                dx, dy = self.ARROWS[event.key()]
                return self.nudge(dx, dy, bool(event.modifiers() & Qt.ShiftModifier))
            if (event.key() == Qt.Key_Delete and not typing and self._current() is not None
                    and obj is self.list):
                self.delete_item()
                return True
        return super().eventFilter(obj, event)

    def keyPressEvent(self, event):
        if event.key() in self.ARROWS and self.nudge(
                *self.ARROWS[event.key()], big=bool(event.modifiers() & Qt.ShiftModifier)):
            event.accept()
            return
        super().keyPressEvent(event)

    def _list_menu(self, pos):
        row = self.list.row(self.list.itemAt(pos)) if self.list.itemAt(pos) else -1
        if row < 0:
            return
        menu = QMenu(self)
        remove = menu.addAction(tr("DELETE"))
        if menu.exec(self.list.mapToGlobal(pos)) is remove:
            self.delete_item(row)


def _blank():
    image = QImage(640, 360, QImage.Format_RGB32)
    image.fill(QColor("#303840"))
    return image
