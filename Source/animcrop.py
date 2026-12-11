"""Crop window for the animation export. / Окно обрезки для экспорта анимации.

The frame of the project is shown; a selection frame marks the area that is exported.
Показывается кадр проекта; рамка выделения отмечает экспортируемую область.
"""
from PySide6.QtCore import Qt, QRectF, QPointF, Signal
from PySide6.QtGui import QColor, QPainter, QPen, QBrush, QImage
from PySide6.QtWidgets import (QDialog, QVBoxLayout, QHBoxLayout, QFormLayout, QSpinBox,
                               QPushButton, QWidget, QGroupBox, QSizePolicy, QLabel)

from i18n import tr

HANDLE = 8
MIN_SIZE = 16


class _CropCanvas(QWidget):
    changed = Signal()

    def __init__(self, image, project_size, rect, parent=None):
        super().__init__(parent)
        self.image = image
        self.pw, self.ph = project_size
        self.rect_px = list(rect)          # x, y, w, h in project pixels / в пикселях проекта
        self._drag = None
        self.setMinimumSize(480, 300)
        self.setMouseTracking(True)
        self.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Expanding)

    def frame_rect(self):
        area = QRectF(self.rect()).adjusted(8, 8, -8, -8)
        if area.width() <= 0 or area.height() <= 0:
            return QRectF()
        scale = min(area.width() / self.pw, area.height() / self.ph)
        w, h = self.pw * scale, self.ph * scale
        return QRectF(area.center().x() - w / 2, area.center().y() - h / 2, w, h)

    def _sel(self):
        f = self.frame_rect()
        sx, sy = f.width() / self.pw, f.height() / self.ph
        x, y, w, h = self.rect_px
        return QRectF(f.x() + x * sx, f.y() + y * sy, w * sx, h * sy)

    def _handles(self, r):
        cx, cy = r.center().x(), r.center().y()
        return {"tl": QPointF(r.left(), r.top()), "t": QPointF(cx, r.top()),
                "tr": QPointF(r.right(), r.top()), "r": QPointF(r.right(), cy),
                "br": QPointF(r.right(), r.bottom()), "b": QPointF(cx, r.bottom()),
                "bl": QPointF(r.left(), r.bottom()), "l": QPointF(r.left(), cy)}

    def paintEvent(self, event):
        p = QPainter(self)
        p.fillRect(self.rect(), QColor("#1e2328"))
        f = self.frame_rect()
        if f.isEmpty():
            return
        if self.image is not None and not self.image.isNull():
            p.drawImage(f, self.image)
        else:
            p.fillRect(f, QColor("#303840"))
        sel = self._sel()
        # Darken everything outside the selection. / Затемняем всё вне выделения.
        shade = QColor(0, 0, 0, 150)
        p.fillRect(QRectF(f.left(), f.top(), f.width(), sel.top() - f.top()), shade)
        p.fillRect(QRectF(f.left(), sel.bottom(), f.width(), f.bottom() - sel.bottom()), shade)
        p.fillRect(QRectF(f.left(), sel.top(), sel.left() - f.left(), sel.height()), shade)
        p.fillRect(QRectF(sel.right(), sel.top(), f.right() - sel.right(), sel.height()), shade)
        p.setPen(QPen(QColor("#6e9bc8"), 2))
        p.setBrush(Qt.NoBrush)
        p.drawRect(sel)
        p.setBrush(QBrush(QColor("#ffffff")))
        p.setPen(QPen(QColor("#6e9bc8"), 1))
        for pt in self._handles(sel).values():
            p.drawRect(QRectF(pt.x() - HANDLE / 2, pt.y() - HANDLE / 2, HANDLE, HANDLE))

    def _hit(self, pos):
        sel = self._sel()
        for name, pt in self._handles(sel).items():
            if abs(pos.x() - pt.x()) <= HANDLE and abs(pos.y() - pt.y()) <= HANDLE:
                return name
        return "move" if sel.contains(pos) else None

    def mousePressEvent(self, event):
        if event.button() == Qt.LeftButton:
            mode = self._hit(event.position())
            if mode:
                self._drag = (mode, event.position(), list(self.rect_px))

    def mouseMoveEvent(self, event):
        pos = event.position()
        if self._drag is None:
            cursors = {"move": Qt.SizeAllCursor, "l": Qt.SizeHorCursor, "r": Qt.SizeHorCursor,
                       "t": Qt.SizeVerCursor, "b": Qt.SizeVerCursor, "tl": Qt.SizeFDiagCursor,
                       "br": Qt.SizeFDiagCursor, "tr": Qt.SizeBDiagCursor, "bl": Qt.SizeBDiagCursor}
            self.setCursor(cursors.get(self._hit(pos), Qt.ArrowCursor))
            return
        mode, start, orig = self._drag
        f = self.frame_rect()
        if f.isEmpty():
            return
        dx = (pos.x() - start.x()) * self.pw / f.width()
        dy = (pos.y() - start.y()) * self.ph / f.height()
        left, top = orig[0], orig[1]
        right, bottom = orig[0] + orig[2], orig[1] + orig[3]
        if mode == "move":
            left = max(0, min(self.pw - orig[2], left + dx))
            top = max(0, min(self.ph - orig[3], top + dy))
            right, bottom = left + orig[2], top + orig[3]
        else:
            if "l" in mode:
                left = max(0, min(right - MIN_SIZE, left + dx))
            if "r" in mode:
                right = min(self.pw, max(left + MIN_SIZE, right + dx))
            if "t" in mode:
                top = max(0, min(bottom - MIN_SIZE, top + dy))
            if "b" in mode:
                bottom = min(self.ph, max(top + MIN_SIZE, bottom + dy))
        self.rect_px = [int(round(left)), int(round(top)),
                        int(round(right - left)), int(round(bottom - top))]
        self.changed.emit()
        self.update()

    def mouseReleaseEvent(self, event):
        self._drag = None


class AnimCropDialog(QDialog):
    """Select the part of the frame that is exported. / Выбор части кадра для экспорта."""

    def __init__(self, image, project_size, rect=None, parent=None):
        super().__init__(parent)
        self.setWindowTitle(tr("CROP_ANIM_TITLE"))
        self.setWindowFlags(self.windowFlags() | Qt.WindowMinimizeButtonHint
                            | Qt.WindowMaximizeButtonHint)
        self.resize(900, 600)
        self.pw, self.ph = int(project_size[0]), int(project_size[1])
        full = [0, 0, self.pw, self.ph]
        self._syncing = False
        root = QHBoxLayout(self)
        self.canvas = _CropCanvas(image, (self.pw, self.ph), rect or full)
        root.addWidget(self.canvas, 1)
        side = QVBoxLayout()
        root.addLayout(side)

        box = QGroupBox(tr("CROP_ANIM_AREA"))
        form = QFormLayout(box)
        self.spins = {}
        for key, label, top in (("x", "X", self.pw), ("y", "Y", self.ph),
                                ("w", tr("REMOVER_W"), self.pw), ("h", tr("REMOVER_H"), self.ph)):
            spin = QSpinBox()
            spin.setRange(0 if key in "xy" else MIN_SIZE, top)
            spin.setKeyboardTracking(False)
            spin.valueChanged.connect(self._spin_changed)
            self.spins[key] = spin
            form.addRow(label, spin)
        side.addWidget(box)
        self.info = QLabel("")
        self.info.setWordWrap(True)
        self.info.setMaximumWidth(260)
        side.addWidget(self.info)
        reset = QPushButton(tr("CROP_ANIM_RESET"))
        reset.clicked.connect(self._reset)
        side.addWidget(reset)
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
        self.canvas.changed.connect(self._canvas_changed)
        self._canvas_changed()

    def _canvas_changed(self):
        self._syncing = True
        for key, value in zip("xywh", self.canvas.rect_px):
            self.spins[key].setValue(value)
        self._syncing = False
        self._info()

    def _spin_changed(self, _value=None):
        if self._syncing:
            return
        x, y = self.spins["x"].value(), self.spins["y"].value()
        w = max(MIN_SIZE, min(self.spins["w"].value(), self.pw - x))
        h = max(MIN_SIZE, min(self.spins["h"].value(), self.ph - y))
        self.canvas.rect_px = [x, y, w, h]
        self.canvas.update()
        self._info()

    def _info(self):
        x, y, w, h = self.canvas.rect_px
        self.info.setText(tr("CROP_ANIM_INFO").format(w, h))

    def _reset(self):
        self.canvas.rect_px = [0, 0, self.pw, self.ph]
        self.canvas.update()
        self._canvas_changed()

    def result_rect(self):
        """x, y, width, height in project pixels, even numbers. / x, y, ширина, высота в пикселях проекта, чётные."""
        x, y, w, h = self.canvas.rect_px
        x, y = x // 2 * 2, y // 2 * 2
        w = max(MIN_SIZE, min(w, self.pw - x) // 2 * 2)
        h = max(MIN_SIZE, min(h, self.ph - y) // 2 * 2)
        return (x, y, w, h)
