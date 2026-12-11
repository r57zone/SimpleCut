"""SimpleCut effects: text objects and crop/placement. / Эффекты SimpleCut: текстовые объекты и кадрирование-размещение."""
import math
import os
import sys

from PySide6.QtCore import Qt, QRectF, QPointF, Signal, QTimer
from PySide6.QtGui import (QIcon, QColor, QPainter, QFont, QImage, QPen, QLinearGradient, QFontMetrics,
                           QFontMetricsF, QTransform)
from PySide6.QtWidgets import (
    QDialog, QVBoxLayout, QHBoxLayout, QFormLayout, QPlainTextEdit, QFontComboBox,
    QSpinBox, QDoubleSpinBox, QCheckBox, QComboBox, QPushButton, QLabel,
    QSlider, QWidget, QFrame, QGroupBox, QRadioButton
)

from colorpick import pick_color
from core.media import app_dir
from core.model import (fill_place_to_canvas, fit_place_to_canvas, place_turn, turn_place, text_anim, text_anim_state, text_layout,
                        TEXT_ANIMS, TEXT_ANIM_LABELS, TEXT_ANIM_DEFAULT_DURATION)
from i18n import tr
TEXT_PLACEMENTS = {
    "subtitle": {"label": "TEXT_PLACE_SUBTITLE",
                 "x": 0.08, "y": 0.78, "w": 0.84, "h": 0.16, "align": "center"},
    "intro": {"label": "TEXT_PLACE_INTRO",
              "x": 0.10, "y": 0.40, "w": 0.80, "h": 0.20, "align": "center"},
    "title": {"label": "TEXT_PLACE_TITLE",
              "x": 0.06, "y": 0.06, "w": 0.88, "h": 0.18, "align": "center"},
    "custom": {"label": "TEXT_PLACE_CUSTOM"},
}
TEXT_PLACEMENT_ORDER = ("subtitle", "intro", "title", "custom")


def placement_label(key):
    return tr(TEXT_PLACEMENTS.get(key, TEXT_PLACEMENTS["custom"])["label"])


def apply_text_placement(clip, key):
    preset = TEXT_PLACEMENTS.get(key)
    if not preset or key == "custom":
        clip["placement"] = "custom"
        return
    clip.update({k: preset[k] for k in ("x", "y", "w", "h", "align")})
    clip["placement"] = key


def default_text():
    return {"text": tr("TEXT_WORD"),
            "font": "Segoe UI" if sys.platform.startswith("win") else "Arial", "size": 72,
            "bold": False, "italic": False, "color": "#ffffff",
            "outline": 0.0, "outline_color": "#000000",
            "background": False, "bg_color": "#000000", "bg_alpha": 0.5,
            "bg_round": True, "bg_radius": 30, "bg_pad_x": 24, "bg_pad_y": 24,
            "shadow": False, "shadow_color": "#000000", "shadow_alpha": 0.6,
            "shadow_dx": 4, "shadow_dy": 4, "shadow_size": 6,
            "align": "center", "placement": "subtitle",
            "snap_grid": True, "anim": "none", "anim_duration": TEXT_ANIM_DEFAULT_DURATION,
            "x": 0.08, "y": 0.78, "w": 0.84, "h": 0.16}


def _clamp(value, low=0.0, high=1.0):
    return max(low, min(high, float(value)))


def _fit_rect(area, aspect):
    if area.width() <= 0 or area.height() <= 0 or aspect <= 0:
        return QRectF()
    width = area.width()
    height = width / aspect
    if height > area.height():
        height = area.height()
        width = height * aspect
    return QRectF(area.center().x() - width / 2,
                  area.center().y() - height / 2, width, height)


def _draw_backdrop(painter, rect):
    gradient = QLinearGradient(rect.topLeft(), rect.bottomRight())
    gradient.setColorAt(0.0, QColor("#1b2430"))
    gradient.setColorAt(0.55, QColor("#243040"))
    gradient.setColorAt(1.0, QColor("#161d27"))
    painter.fillRect(rect, gradient)
    painter.setPen(QPen(QColor(255, 255, 255, 16), 1))
    step = max(18.0, rect.width() / 22.0)
    x = rect.left()
    while x < rect.right():
        painter.drawLine(QPointF(x, rect.top()), QPointF(x, rect.bottom()))
        x += step
    y = rect.top()
    while y < rect.bottom():
        painter.drawLine(QPointF(rect.left(), y), QPointF(rect.right(), y))
        y += step


# ---------------------------------------------------------------------------
# Source cropping
# Обрезка исходника
# ---------------------------------------------------------------------------

def norm_crop(place):
    crop = list((place or {}).get("crop") or [0, 0, 0, 0])
    while len(crop) < 4:
        crop.append(0.0)
    cl, ct = _clamp(crop[0]), _clamp(crop[1])
    cr, cb = _clamp(crop[2]), _clamp(crop[3])
    if cl + cr > 0.95:
        k = 0.95 / max(0.001, cl + cr)
        cl, cr = cl * k, cr * k
    if ct + cb > 0.95:
        k = 0.95 / max(0.001, ct + cb)
        ct, cb = ct * k, cb * k
    return [cl, ct, cr, cb]


def crop_active(place):
    """Cropping is applied if any margin is non-zero, regardless of the cut mode. / Обрезка применена, если заданы ненулевые поля — независимо от режима резки."""
    if not place:
        return False
    cl, ct, cr, cb = norm_crop(place)
    return (cl + ct + cr + cb) > 0.001


def source_crop_pixels(image, place):
    if image is None or image.isNull() or not crop_active(place):
        return QRectF()
    cl, ct, cr, cb = norm_crop(place)
    w, h = image.width(), image.height()
    return QRectF(cl * w, ct * h, max(1.0, (1 - cl - cr) * w),
                  max(1.0, (1 - ct - cb) * h))


def apply_source_crop(image, place):
    rect = source_crop_pixels(image, place)
    if rect.isEmpty():
        return image
    return image.copy(rect.toAlignedRect())


def _compensate_place(place, dcl, dct, dcr, dcb):
    """Changes the crop and compensates the frame so the picture is not stretched. / Меняет обрезку и компенсирует рамку, чтобы картинка не растягивалась."""
    cl, ct, cr, cb = norm_crop(place)
    old_kw, old_kh = max(0.05, 1 - cl - cr), max(0.05, 1 - ct - cb)
    ncl, nct = max(0.0, cl + dcl), max(0.0, ct + dct)
    ncr, ncb = max(0.0, cr + dcr), max(0.0, cb + dcb)
    if ncl + ncr > 0.95:
        ncr = max(0.0, 0.95 - ncl)
    if nct + ncb > 0.95:
        ncb = max(0.0, 0.95 - nct)
    new_kw, new_kh = 1 - ncl - ncr, 1 - nct - ncb
    if new_kw < 0.05 or new_kh < 0.05:
        return place
    fx, fy = place["w"] / old_kw, place["h"] / old_kh
    place["x"] = place["x"] + (ncl - cl) * fx
    place["y"] = place["y"] + (nct - ct) * fy
    place["w"] = max(0.01, place["w"] * new_kw / old_kw)
    place["h"] = max(0.01, place["h"] * new_kh / old_kh)
    place["crop"] = [ncl, nct, ncr, ncb]
    return place


# Snap / guide lines inside the project frame: 5 vertical and 5 horizontal (sixths, i.e. thirds and centre included).
# Линии прилипания внутри кадра: 5 вертикальных и 5 горизонтальных (шестые доли: трети и центр входят).
GUIDE_LINES = (1 / 6, 1 / 3, 0.5, 2 / 3, 5 / 6)


class _PlacementCanvas(QWidget):
    changed = Signal()

    def __init__(self, image, place, project_ratio, context=None):
        super().__init__()
        self.original = image if image is not None else QImage()
        self.context = context if context is not None else QImage()
        self.show_context = True
        self.place = dict(place)
        self.project_ratio = float(project_ratio)
        self.setMinimumSize(440, 340)
        self.setMouseTracking(True)
        self._handle = None
        self._press = QPointF()
        self._origin = dict(place)
        self.rotate = float(place.get("rotate", 0.0) or 0.0)
        self.rotating = False
        self._rot_origin = 0.0
        self._rot_start = 0.0
        self._guides = set()      # snap lines to show: ("v" | "h", 0 | 1/6 | 1/3 | 0.5 | 2/3 | 5/6 | 1) / линии прилипания

    def mode(self):
        """rotate = rotation, crop = cutter, free = free-form frame, place = move. / rotate — вращение, crop — резак, free — произвольная рамка, place — перемещение."""
        if self.rotating:
            return "rotate"
        if self.place.get("crop_on"):
            return "crop"
        if self.place.get("free"):
            return "free"
        return "place"

    def frame_rect(self):
        area = QRectF(self.rect())
        pad = min(area.width(), area.height()) * 0.10
        return _fit_rect(area.adjusted(pad, pad, -pad, -pad), self.project_ratio)

    def place_pixel_rect(self):
        frame = self.frame_rect()
        p = self.place
        return QRectF(frame.left() + p["x"] * frame.width(),
                      frame.top() + p["y"] * frame.height(),
                      p["w"] * frame.width(), p["h"] * frame.height())

    def _snap_radius(self):
        return 8.0 / max(1.0, self.frame_rect().width())

    def _visual_bounds(self, rect):
        """Half extents (in project fractions) of the box around the picture as it is seen, i.e. turned by the free angle.
        Половинные размеры (в долях проекта) рамки вокруг картинки такой, как её видно, т.е. с учётом свободного угла."""
        frame = self.frame_rect()
        fw, fh = max(1.0, frame.width()), max(1.0, frame.height())
        a = math.radians(self.rotate)
        hw, hh = rect["w"] * fw / 2.0, rect["h"] * fh / 2.0
        return ((abs(hw * math.cos(a)) + abs(hh * math.sin(a))) / fw,
                (abs(hw * math.sin(a)) + abs(hh * math.cos(a))) / fh)

    def _snap_move(self, rect, guides):
        """Moving: the VISIBLE edges / centre of the picture snap to the edges / centre of the project frame.
        Перемещение: ВИДИМЫЕ края / центр картинки прилипают к краям / центру кадра проекта."""
        radius = self._snap_radius()
        half = self._visual_bounds(rect)
        for axis, size_key in (("x", "w"), ("y", "h")):
            center = rect[axis] + rect[size_key] / 2.0
            ext = half[0] if axis == "x" else half[1]
            best_shift, best, target = 0.0, radius, None
            candidates = [(-(center - ext), 0.0), (1.0 - (center + ext), 1.0)]
            # centre of the picture on the centre line and on the quarter lines / центр картинки на осевой и четвертных линиях
            candidates += [(line - center, line) for line in GUIDE_LINES]
            for shift, line in candidates:
                if abs(shift) <= best:
                    best_shift, best, target = shift, abs(shift), line
            rect[axis] += best_shift
            if target is not None:
                guides.add(("v" if axis == "x" else "h", target))
        return rect

    def _snap_edge_delta(self, handle, origin, dx, dy, guides):
        """Resizing / cropping: only the dragged edge snaps to the project frame edges / centre lines
        (the other edges stay where they are). Without a free angle only.
        Изменение размера / обрезка: прилипает только тянущийся край к краям / осевым кадра проекта
        (остальные края остаются на месте). Только без свободного угла."""
        radius = self._snap_radius()
        if handle in ("w", "nw", "sw", "e", "ne", "se"):
            base = origin["x"] if handle in ("w", "nw", "sw") else origin["x"] + origin["w"]
            best = radius
            for line in (0.0,) + GUIDE_LINES + (1.0,):
                if abs(base + dx - line) <= best:
                    best, dx = abs(base + dx - line), line - base
                    guides.add(("v", line))
        if handle in ("n", "nw", "ne", "s", "sw", "se"):
            base = origin["y"] if handle in ("n", "nw", "ne") else origin["y"] + origin["h"]
            best = radius
            for line in (0.0,) + GUIDE_LINES + (1.0,):
                if abs(base + dy - line) <= best:
                    best, dy = abs(base + dy - line), line - base
                    guides.add(("h", line))
        return dx, dy

    def _keep_anchor(self, handle, old, new):
        """With a free angle the frame turns around its centre; so that the opposite corner / edge stays where
        it is on the screen while resizing, the new frame is shifted accordingly.
        При свободном угле рамка вращается вокруг центра; чтобы противоположный угол / край при изменении размера
        оставался на месте на экране, новая рамка сдвигается."""
        frame = self.frame_rect()
        fw, fh = max(1.0, frame.width()), max(1.0, frame.height())
        opposite = {"nw": "se", "n": "s", "ne": "sw", "e": "w",
                    "se": "nw", "s": "n", "sw": "ne", "w": "e"}.get(handle)
        if opposite is None:
            return new
        a = math.radians(self.rotate)

        def anchor(r):
            box = QRectF(r["x"] * fw, r["y"] * fh, r["w"] * fw, r["h"] * fh)
            point = self._handle_points(box)[opposite]
            c = box.center()
            dx, dy = point.x() - c.x(), point.y() - c.y()
            return (c.x() + dx * math.cos(a) - dy * math.sin(a),
                    c.y() + dx * math.sin(a) + dy * math.cos(a))

        ox, oy = anchor(old)
        nx, ny = anchor(new)
        new["x"] += (ox - nx) / fw
        new["y"] += (oy - ny) / fh
        return new

    def _handle_points(self, rect):
        c = rect.center()
        return {"nw": rect.topLeft(), "n": QPointF(c.x(), rect.top()),
                "ne": rect.topRight(), "e": QPointF(rect.right(), c.y()),
                "se": rect.bottomRight(), "s": QPointF(c.x(), rect.bottom()),
                "sw": rect.bottomLeft(), "w": QPointF(rect.left(), c.y())}

    def _to_local(self, pos):
        """Mouse point in the coordinate system of the unrotated frame. / Точка мыши в системе координат нерповёрнутой рамки."""
        if abs(self.rotate) < 0.01:
            return pos
        c = self.place_pixel_rect().center()
        a = math.radians(-self.rotate)
        dx, dy = pos.x() - c.x(), pos.y() - c.y()
        return QPointF(c.x() + dx * math.cos(a) - dy * math.sin(a),
                       c.y() + dx * math.sin(a) + dy * math.cos(a))

    def _handle_cursor_angle(self, name):
        """Resize-cursor direction (0 horizontal, 45 diagonal \\, 90 vertical, 135 diagonal /) of a handle as it is seen on the
        screen, i.e. including the free rotation angle. / Направление курсора ручки на экране с учётом поворота."""
        base = {"e": 0, "se": 45, "s": 90, "sw": 135, "w": 180, "nw": 225, "n": 270, "ne": 315}[name]
        return int(round(((base + self.rotate) % 180.0) / 45.0)) % 4 * 45

    def _local_delta(self, dx, dy):
        a = math.radians(-self.rotate)
        return (dx * math.cos(a) - dy * math.sin(a),
                dx * math.sin(a) + dy * math.cos(a))

    def _handle_at(self, pos):
        pos = self._to_local(pos)
        for name, point in self._handle_points(self.place_pixel_rect()).items():
            if abs(pos.x() - point.x()) + abs(pos.y() - point.y()) < 12:
                return name
        return None

    def _cropped(self):
        return apply_source_crop(self.original, self.place)

    def paintEvent(self, event):
        painter = QPainter(self)
        painter.setRenderHint(QPainter.Antialiasing)
        painter.setRenderHint(QPainter.SmoothPixmapTransform)
        painter.fillRect(self.rect(), QColor("#3f444c"))
        frame = self.frame_rect()
        if frame.isEmpty():
            return
        painter.setPen(Qt.NoPen)
        painter.setBrush(QColor("#000000"))
        painter.drawRect(frame)
        if self.show_context and not self.context.isNull():
            painter.drawImage(frame, self.context)
        cropped = self._cropped()
        rect = self.place_pixel_rect()
        painter.save()
        painter.setClipRect(frame)
        if abs(self.rotate) >= 0.01:
            c = rect.center()
            painter.translate(c.x(), c.y())
            painter.rotate(self.rotate)
            painter.translate(-c.x(), -c.y())
        if not cropped.isNull():
            painter.drawImage(rect, cropped)
        elif not self.original.isNull():
            painter.drawImage(rect, self.original)
        else:
            painter.setPen(QColor("#8b95a3"))
            painter.drawText(frame, Qt.AlignCenter, tr("FRAME_UNAVAILABLE"))
        painter.restore()
        mode = self.mode()
        color = (QColor("#ffd58a") if mode == "crop" else
                 QColor("#ffb066") if mode == "free" else
                 QColor("#b6f09c") if mode == "rotate" else QColor("#7fd4ff"))
        painter.save()
        if abs(self.rotate) >= 0.01:
            c = rect.center()
            painter.translate(c.x(), c.y())
            painter.rotate(self.rotate)
            painter.translate(-c.x(), -c.y())
        painter.setBrush(Qt.NoBrush)
        painter.setPen(QPen(color, 2))
        painter.drawRect(rect)
        painter.setBrush(color)
        painter.setPen(Qt.NoPen)
        for point in self._handle_points(rect).values():
            painter.drawRect(QRectF(point.x() - 4, point.y() - 4, 8, 8))
        if mode == "rotate":
            c = rect.center()
            painter.setPen(QPen(color, 1))
            painter.drawLine(QPointF(c.x() - 8, c.y()), QPointF(c.x() + 8, c.y()))
            painter.drawLine(QPointF(c.x(), c.y() - 8), QPointF(c.x(), c.y() + 8))
        painter.restore()
        if self._guides and self._handle is not None:
            painter.setPen(QPen(QColor("#ff5d8f"), 1, Qt.DashLine))
            for kind, line in self._guides:
                if kind == "v":
                    x = frame.left() + line * frame.width()
                    painter.drawLine(QPointF(x, frame.top()), QPointF(x, frame.bottom()))
                else:
                    y = frame.top() + line * frame.height()
                    painter.drawLine(QPointF(frame.left(), y), QPointF(frame.right(), y))
        painter.setBrush(Qt.NoBrush)
        painter.setPen(QPen(QColor("#e8eef6"), 2))
        painter.drawRect(frame)
        painter.setPen(QColor("#e8eef6"))
        painter.setFont(QFont("Segoe UI", 8, QFont.Bold))
        caption = (tr("CANVAS_CAPTION_ROTATE").format(self.rotate) if mode == "rotate" else
                   tr("CANVAS_CAPTION_CROP") if mode == "crop" else
                   tr("CANVAS_CAPTION_FREE") if mode == "free" else
                   tr("CANVAS_CAPTION"))
        painter.drawText(QRectF(frame.left(), frame.top() - 18, frame.width(), 16),
                         Qt.AlignLeft | Qt.AlignVCenter, caption)

    def mousePressEvent(self, event):
        pos = event.position()
        self._press = pos
        self._origin = dict(self.place)
        if self.rotating:
            c = self.place_pixel_rect().center()
            self._rot_origin = self.rotate
            self._rot_start = math.degrees(math.atan2(pos.y() - c.y(), pos.x() - c.x()))
            self._handle = "rotate"
            return
        handle = self._handle_at(pos)
        if handle:
            self._handle = handle
        elif self.mode() in ("place", "free") and self.place_pixel_rect().contains(self._to_local(pos)):
            self._handle = "move"
        else:
            self._handle = None

    def mouseMoveEvent(self, event):
        pos = event.position()
        frame = self.frame_rect()
        if frame.isEmpty():
            return
        if self.rotating:
            self.setCursor(Qt.CrossCursor)
            if self._handle == "rotate":
                c = self.place_pixel_rect().center()
                now = math.degrees(math.atan2(pos.y() - c.y(), pos.x() - c.x()))
                value = self._rot_origin + now - self._rot_start
                value = (value + 180.0) % 360.0 - 180.0
                for target in (-180.0, -135.0, -90.0, -45.0, 0.0, 45.0, 90.0, 135.0, 180.0):
                    if abs(value - target) < 2.0:
                        value = target
                self.rotate = round(value, 1)
                self.changed.emit()
                self.update()
            return
        if self._handle is None:
            handle = self._handle_at(pos)
            cursors = {0: Qt.SizeHorCursor, 45: Qt.SizeFDiagCursor,
                       90: Qt.SizeVerCursor, 135: Qt.SizeBDiagCursor}
            cursors = {name: cursors[self._handle_cursor_angle(name)]
                       for name in ("nw", "n", "ne", "e", "se", "s", "sw", "w")}
            inside = self.place_pixel_rect().contains(self._to_local(pos))
            self.setCursor(cursors.get(handle,
                       Qt.OpenHandCursor if (inside and self.mode() in ("place", "free"))
                       else Qt.ArrowCursor))
            return
        sdx, sdy = pos.x() - self._press.x(), pos.y() - self._press.y()
        dx = sdx / frame.width()
        dy = sdy / frame.height()
        if self._handle != "move":
            ldx, ldy = self._local_delta(sdx, sdy)
            dx, dy = ldx / frame.width(), ldy / frame.height()
        rect = dict(self._origin)
        guides = set()
        if self._handle != "move" and abs(self.rotate) < 0.01:
            dx, dy = self._snap_edge_delta(self._handle, self._origin, dx, dy, guides)
        if self._handle == "move":
            rect["x"] += dx
            rect["y"] += dy
            rect = self._snap_move(rect, guides)
        elif self.mode() == "crop":
            blue = QRectF(rect["x"], rect["y"], rect["w"], rect["h"])
            dxb = dx / max(0.02, blue.width())
            dyb = dy / max(0.02, blue.height())
            cl, ct, cr, cb = norm_crop(rect)
            kw, kh = max(0.05, 1 - cl - cr), max(0.05, 1 - ct - cb)
            dcl = dct = dcr = dcb = 0.0
            h = self._handle
            if h in ("w", "nw", "sw"):
                dcl = dxb * kw
            if h in ("e", "ne", "se"):
                dcr = -dxb * kw
            if h in ("n", "nw", "ne"):
                dct = dyb * kh
            if h in ("s", "sw", "se"):
                dcb = -dyb * kh
            rect = _compensate_place(rect, dcl, dct, dcr, dcb)
        else:
            rect = self._resize(self._handle, rect, dx, dy)
        if self._handle != "move" and abs(self.rotate) >= 0.01:
            rect = self._keep_anchor(self._handle, self._origin, rect)
        self._guides = guides
        self.place = rect
        self.changed.emit()
        self.update()

    def _resize(self, handle, o, dx, dy):
        ox, oy, ow, oh = o["x"], o["y"], o["w"], o["h"]
        horiz = handle in ("e", "w", "ne", "nw", "se", "sw")
        vert = handle in ("n", "s", "ne", "nw", "se", "sw")
        free = bool(o.get("free"))
        rx = ry = 1.0
        if horiz:
            fx, mx = (ox + ow, ox) if handle in ("w", "nw", "sw") else (ox, ox + ow)
            rx = (mx + dx - fx) / (mx - fx) if abs(mx - fx) > 1e-6 else 1.0
        if vert:
            fy, my = (oy + oh, oy) if handle in ("n", "nw", "ne") else (oy, oy + oh)
            ry = (my + dy - fy) / (my - fy) if abs(my - fy) > 1e-6 else 1.0
        if not free:
            applicable = [r for used, r in ((horiz, rx), (vert, ry)) if used]
            rx = ry = max(0.02, min(40.0, max(applicable))) if applicable else 1.0
        else:
            rx = max(0.02, min(40.0, rx)) if horiz else 1.0
            ry = max(0.02, min(40.0, ry)) if vert else 1.0
        rect = dict(o)
        if horiz:
            if handle in ("w", "nw", "sw"):
                new_m = (ox + ow) - ow * rx
                rect["x"], rect["w"] = new_m, (ox + ow) - new_m
            else:
                rect["x"], rect["w"] = ox, ow * rx
        if vert:
            if handle in ("n", "nw", "ne"):
                new_m = (oy + oh) - oh * ry
                rect["y"], rect["h"] = new_m, (oy + oh) - new_m
            else:
                rect["y"], rect["h"] = oy, oh * ry
        if not free:
            if horiz and not vert:
                mid = oy + oh / 2
                rect["y"], rect["h"] = mid + (oy - mid) * rx, oh * rx
            if vert and not horiz:
                mid = ox + ow / 2
                rect["x"], rect["w"] = mid + (ox - mid) * ry, ow * ry
        return rect

    def mouseReleaseEvent(self, event):
        self._handle = None
        self._guides = set()
        self.unsetCursor()
        self.update()

    def wheelEvent(self, event):
        frame = self.frame_rect()
        if frame.isEmpty():
            return
        cx = (event.position().x() - frame.left()) / frame.width()
        cy = (event.position().y() - frame.top()) / frame.height()
        step = 1.1 if event.angleDelta().y() > 0 else 1 / 1.1
        rect = dict(self.place)
        rect["x"] = cx - (cx - rect["x"]) * step
        rect["y"] = cy - (cy - rect["y"]) * step
        rect["w"] = max(0.02, rect["w"] * step)
        rect["h"] = max(0.02, rect["h"] * step)
        self.place = rect
        self.changed.emit()
        self.update()


class PlacementDialog(QDialog):
    def __init__(self, image, place, project_ratio, parent=None,
                 title=None, context=None, default=None, project_size=None):
        super().__init__(parent)
        self.setWindowTitle(title or tr("CROP_TITLE"))
        self.setWindowFlags(self.windowFlags() | Qt.WindowMinimizeButtonHint
                            | Qt.WindowMaximizeButtonHint)
        self.setMinimumWidth(660)
        self.resize(740, 640)
        self.place = dict(place)
        self.default = dict(default or place)
        # The dialog gets the picture as it comes from the file; the orientation turn (0/90/180/270) is applied here,
        # so frame, handles, crop and size fields all work with the turned picture.
        # Диалог получает картинку как в файле; поворот ориентации (0/90/180/270) применяется здесь,
        # поэтому рамка, маркеры, обрезка и поля размера работают с повёрнутой картинкой.
        self._raw = image if image is not None else QImage()
        self.turn = place_turn(self.place)
        self.place["turn"] = self.turn
        self.image = self._turned_image(self.turn)
        self._src = (self.image.width() or 1920, self.image.height() or 1080)
        if project_size and int(project_size[0]) > 0 and int(project_size[1]) > 0:
            self._proj = (int(project_size[0]), int(project_size[1]))
        else:
            self._proj = (max(1, int(round(1080 * float(project_ratio)))), 1080)
        self._syncing = False
        self._fields_mode = None

        # Mode state is kept in invisible flags; the user picks the mode
        # with the switches on the right.
        # Состояние режимов хранят невидимые флажки; пользователь выбирает режим
        # переключателями справа.
        self.crop_on = QCheckBox()
        self.crop_on.setChecked(bool(self.place.get("crop_on", False)))
        self.free = QCheckBox()
        self.free.setChecked(bool(self.place.get("free", False)))

        outer = QHBoxLayout(self)
        self.canvas = _PlacementCanvas(self.image, self.place, project_ratio, context)
        outer.addWidget(self.canvas, 1)
        side = QVBoxLayout()
        side.setSpacing(8)
        outer.addLayout(side)

        mode_box = QGroupBox(tr("CROP_GROUP_MODE"))
        mode_layout = QVBoxLayout(mode_box)
        self.mode_move = QRadioButton(tr("CROP_MODE_MOVE"))
        self.mode_rotate = QRadioButton(tr("CROP_MODE_ROTATE"))
        self.mode_crop = QRadioButton(tr("CROP_MODE_CROP"))
        self.mode_free = QRadioButton(tr("CROP_MODE_FREE"))
        for radio in (self.mode_move, self.mode_rotate, self.mode_crop, self.mode_free):
            mode_layout.addWidget(radio)
        (self.mode_crop if self.crop_on.isChecked() else
         self.mode_free if self.free.isChecked() else self.mode_move).setChecked(True)
        self.show_preview = QCheckBox(tr("CROP_SHOW_PREVIEW"))
        self.show_preview.setChecked(True)
        self.show_preview.setEnabled(context is not None and not context.isNull())
        mode_layout.addWidget(self.show_preview)
        side.addWidget(mode_box)

        # One group of fields for all modes: in "Crop" mode these are the crop margins
        # (← ↑ → ↓), otherwise X, Y, width and height of the frame in project pixels.
        # Одна группа полей на все режимы: в режиме «Обрезка» это поля обрезки
        # (← ↑ → ↓), иначе — X, Y, ширина и высота рамки в пикселях проекта.
        fields_box = QGroupBox(tr("CROP_GROUP_VALUES"))
        fields_layout = QVBoxLayout(fields_box)
        self.crop_label = QLabel("")
        fields_layout.addWidget(self.crop_label)
        self.crop_left = QSpinBox()
        self.crop_top = QSpinBox()
        self.crop_right = QSpinBox()
        self.crop_bottom = QSpinBox()
        self._fields = (self.crop_left, self.crop_top, self.crop_right, self.crop_bottom)
        for spin in self._fields:
            spin.setMinimumWidth(150)
            spin.setKeyboardTracking(False)
            fields_layout.addWidget(spin)
        side.addWidget(fields_box)

        rotate_box = QGroupBox(tr("ROTATION"))
        rotate_layout = QVBoxLayout(rotate_box)
        self.rotate_spin = QDoubleSpinBox()
        self.rotate_spin.setRange(-360.0, 360.0)
        self.rotate_spin.setDecimals(1)
        self.rotate_spin.setSingleStep(1.0)
        self.rotate_spin.setSuffix(" °")
        self.rotate_spin.setValue(float(self.place.get("rotate", 0.0) or 0.0))
        self.rotate_spin.setToolTip(tr("ROTATION_TIP"))
        rotate_layout.addWidget(self.rotate_spin)
        quick_row = QHBoxLayout()
        for label, step in (("−90°", -90.0), ("0°", None), ("+90°", 90.0)):
            quick = QPushButton(label)
            quick.clicked.connect(lambda _=False, d=step: self._turn(d))
            quick_row.addWidget(quick)
        rotate_layout.addLayout(quick_row)
        side.addWidget(rotate_box)
        side.addStretch()

        reset = QPushButton(tr("RESET"))
        cancel = QPushButton(tr("CANCEL"))
        ok = QPushButton(tr("APPLY"))
        fit = QPushButton(tr("CROP_FIT"))
        fit.setToolTip(tr("CROP_FIT_TIP"))
        fit.clicked.connect(self._fit_to_frame)
        fill = QPushButton(tr("CROP_FILL"))
        fill.setToolTip(tr("CROP_FILL_TIP"))
        fill.clicked.connect(self._fill_frame)
        # "Fit" and "Fill" side by side. / «Вписать» и «Заполнить» рядом.
        fit_row = QHBoxLayout()
        fit_row.addWidget(fit)
        fit_row.addWidget(fill)
        side.addLayout(fit_row)
        side.addWidget(reset)
        buttons = QHBoxLayout()
        buttons.addWidget(ok)
        buttons.addWidget(cancel)
        side.addLayout(buttons)

        self.canvas.rotate = self.rotate_spin.value()
        self.canvas.rotating = False
        reset.clicked.connect(self._reset)
        for radio in (self.mode_move, self.mode_rotate, self.mode_crop, self.mode_free):
            radio.toggled.connect(self._mode_changed)
        self.show_preview.toggled.connect(self._preview_toggled)
        self.rotate_spin.valueChanged.connect(self._rotate_changed)
        for spin in self._fields:
            spin.valueChanged.connect(self._fields_edited)
        cancel.clicked.connect(self.reject)
        ok.clicked.connect(self.accept)
        self.canvas.changed.connect(self._sync)
        self._sync()

    def _mode_changed(self, *_):
        crop = self.mode_crop.isChecked()
        free = self.mode_free.isChecked()
        self.crop_on.setChecked(crop)
        self.free.setChecked(free)
        self.canvas.rotating = self.mode_rotate.isChecked()
        self.place["crop_on"] = crop
        self.place["free"] = free
        self.canvas.place["crop_on"] = crop
        self.canvas.place["free"] = free
        self._sync()

    def _turned_image(self, turn):
        if not turn or self._raw.isNull():
            return self._raw
        return self._raw.transformed(QTransform().rotate(turn))

    def _turn(self, step):
        """±90° turns the picture itself (orientation); the frame turns with it and crop / handles / size fields
        then refer to the turned picture. None resets the orientation and the free angle.
        ±90° поворачивает саму картинку (ориентация); рамка поворачивается вместе с ней, а обрезка / маркеры /
        поля размера относятся к повёрнутой картинке. None сбрасывает ориентацию и свободный угол."""
        if step is None:
            self.rotate_spin.setValue(0.0)
            step = -self.turn
        self._apply_turn(step)

    def _apply_turn(self, delta):
        pw, ph = self._proj
        current = dict(self.place)
        current.update(self.canvas.place)
        current["turn"] = self.turn
        new = turn_place(current, delta, pw, ph)
        self._set_orientation(new["turn"])
        self.place = dict(new)
        self.canvas.place = dict(new)
        self._sync()

    def _fit_to_frame(self):
        """If the picture is smaller than the video frame, scale it (aspect ratio kept) until it fits the frame completely.
        Если картинка меньше кадра видео, масштабирует её (пропорции сохраняются), пока она целиком не впишется в кадр."""
        current = dict(self.place)
        current.update(self.canvas.place)
        w, h = float(current["w"]), float(current["h"])
        if w >= 1.0 - 1e-4 and h >= 1.0 - 1e-4 or w <= 0 or h <= 0:
            return
        if w >= 1.0 - 1e-4 or h >= 1.0 - 1e-4:
            # One side already touches the frame: nothing to enlarge (aspect ratio is kept).
            # Одна сторона уже касается кадра: увеличивать нечего (пропорции сохраняются).
            return
        new = fit_place_to_canvas(current)
        self.place = dict(new)
        self.canvas.place = dict(new)
        self._sync()

    def _fill_frame(self):
        """Scales the picture (aspect ratio kept, centred) until it covers the whole video frame; the overhang is cut off.
        Масштабирует картинку (пропорции сохраняются, по центру), пока она не покроет весь кадр видео; выступающее обрезается."""
        current = dict(self.place)
        current.update(self.canvas.place)
        new = fill_place_to_canvas(current)
        if new is None:
            return
        self.place = dict(new)
        self.canvas.place = dict(new)
        self._sync()

    def _set_orientation(self, turn):
        """Switch the picture to another orientation (also the size of the fields). / Переключить картинку на другую ориентацию (и размер для полей)."""
        self.turn = turn
        self.image = self._turned_image(turn)
        self._src = (self.image.width() or 1920, self.image.height() or 1080)
        self.canvas.original = self.image
        self.place["turn"] = turn
        self.canvas.place["turn"] = turn

    def _rotate_changed(self, value):
        if self._syncing:
            return
        self.canvas.rotate = float(value)
        self.canvas.update()

    def _crop_pixels(self):
        cl, ct, cr, cb = norm_crop(self.place)
        sw, sh = self._src
        return int(cl * sw), int(ct * sh), int(cr * sw), int(cb * sh)

    def _place_pixels(self):
        pw, ph = self._proj
        p = self.place
        return (int(round(p["x"] * pw)), int(round(p["y"] * ph)),
                max(1, int(round(p["w"] * pw))), max(1, int(round(p["h"] * ph))))

    def _configure_fields(self, mode):
        if mode == self._fields_mode:
            return
        self._fields_mode = mode
        if mode == "crop":
            self.crop_label.setText(tr("CROP_PX"))
            prefixes = ("← ", "↑ ", "→ ", "↓ ")
            ranges = ((0, 8000),) * 4
        else:
            self.crop_label.setText(tr("CROP_POS_PX"))
            prefixes = (tr("CROP_FIELD_X"), tr("CROP_FIELD_Y"),
                        tr("CROP_FIELD_W"), tr("CROP_FIELD_H"))
            ranges = ((-100000, 100000), (-100000, 100000),
                      (1, 200000), (1, 200000))
        for spin, prefix, (low, high) in zip(self._fields, prefixes, ranges):
            spin.setPrefix(prefix)
            spin.setRange(low, high)

    def _fill_fields(self):
        mode = "crop" if self.crop_on.isChecked() else "place"
        self._syncing = True
        self._configure_fields(mode)
        values = self._crop_pixels() if mode == "crop" else self._place_pixels()
        for spin, value in zip(self._fields, values):
            spin.setValue(int(value))
        self._syncing = False

    def _sync(self):
        self.place.update(self.canvas.place)
        self._fill_fields()
        if abs(self.rotate_spin.value() - self.canvas.rotate) > 0.04:
            self._syncing = True
            self.rotate_spin.setValue(self.canvas.rotate)
            self._syncing = False
        self.canvas.update()

    def _crop_toggled(self, value):
        self.place["crop_on"] = bool(value)
        self.canvas.place["crop_on"] = bool(value)
        self._sync()

    def _fields_edited(self, *_):
        if self._syncing:
            return
        if self.crop_on.isChecked():
            self._crop_fields_edited()
        else:
            self._place_fields_edited()

    def _place_fields_edited(self):
        pw, ph = self._proj
        x, y, w, h = (spin.value() for spin in self._fields)
        old = self.place
        sender = self.sender()
        new = dict(old)
        new["x"], new["y"] = x / float(pw), y / float(ph)
        if sender in (self.crop_right, self.crop_bottom):
            if not self.free.isChecked():
                # Without "Free-form frame" the picture keeps its proportions.
                # Без «Произвольной рамки» пропорции картинки сохраняются.
                ratio = (old["w"] * pw) / max(1e-9, old["h"] * ph)
                if sender is self.crop_right:
                    h = max(1, int(round(w / max(1e-9, ratio))))
                else:
                    w = max(1, int(round(h * ratio)))
            new["w"], new["h"] = max(0.01, w / float(pw)), max(0.01, h / float(ph))
        self.place = new
        self.canvas.place = dict(new)
        self.canvas.update()
        self._fill_fields()

    def _crop_fields_edited(self):
        sw, sh = self._src
        cl, ct, cr, cb = norm_crop(self.place)
        dcl = self.crop_left.value() / float(sw) - cl
        dct = self.crop_top.value() / float(sh) - ct
        dcr = self.crop_right.value() / float(sw) - cr
        dcb = self.crop_bottom.value() / float(sh) - cb
        self.place = _compensate_place(self.place, dcl, dct, dcr, dcb)
        self.place["crop_on"] = True
        self.canvas.place = dict(self.place)
        self.canvas.update()

    def _free_toggled(self, value):
        self.canvas.place["free"] = bool(value)
        self.place["free"] = bool(value)

    def _preview_toggled(self, value):
        self.canvas.show_context = bool(value)
        self.canvas.update()

    def _reset(self):
        fresh = dict(self.default)
        fresh["crop"] = [0, 0, 0, 0]
        fresh["crop_on"] = False
        fresh["turn"] = 0
        self._set_orientation(0)
        self.canvas.place = fresh
        self.crop_on.setChecked(False)
        self.free.setChecked(False)
        self.mode_move.setChecked(True)
        self.canvas.rotate = 0.0
        self.rotate_spin.setValue(0.0)
        self._sync()

    def result_place(self):
        self.place.update(self.canvas.place)
        self.place["free"] = bool(self.free.isChecked())
        self.place["crop_on"] = bool(self.crop_on.isChecked())
        self.place["rotate"] = float(self.rotate_spin.value())
        self.place["turn"] = self.turn
        return dict(self.place)


def text_box(clip, rect):
    return QRectF(rect.left() + float(clip.get("x", 0.08)) * rect.width(),
                  rect.top() + float(clip.get("y", 0.78)) * rect.height(),
                  max(0.02, float(clip.get("w", 0.84))) * rect.width(),
                  max(0.02, float(clip.get("h", 0.16))) * rect.height())


def draw_text(painter, clip, rect, scale=1.0, t=None):
    """Draws the text. t = seconds since the start of the clip (for animations); None = finished state.
    Рисует текст. t — секунды от начала клипа (для анимаций); None — конечное состояние."""
    font = QFont(clip.get("font", "Segoe UI"))
    font.setPixelSize(max(1, int(round(float(clip.get("size", 72)) * scale))))
    font.setBold(bool(clip.get("bold", False)))
    font.setItalic(bool(clip.get("italic", False)))
    painter.setFont(font)
    box = text_box(clip, rect)
    align = {"left": Qt.AlignLeft, "center": Qt.AlignHCenter,
             "right": Qt.AlignRight}.get(clip.get("align", "center"), Qt.AlignHCenter)
    flags = int(align | Qt.AlignVCenter | Qt.TextWordWrap)
    content = str(clip.get("text", ""))
    outline = float(clip.get("outline", 0.0)) * scale
    outline_color = QColor(clip.get("outline_color", "#000000"))

    kind, anim_len = text_anim(clip)
    now = anim_len if t is None else float(t)
    units = None
    if kind:
        # Animated text is laid out letter by letter (or word by word); the same layout is used
        # after the animation, so nothing jumps at its end.
        # Анимированный текст раскладывается по буквам (или словам); та же раскладка и после
        # анимации, поэтому в конце ничего не «прыгает».
        fm = QFontMetricsF(font)
        line_height = fm.lineSpacing()
        units, total = text_layout(content, kind, box.width(), fm.horizontalAdvance,
                                   line_height, clip.get("align", "center"))
        top = box.top() + (box.height() - total) / 2.0

    def unit_pass(target, offset_x, offset_y):
        count = len(units)
        for index, (piece, ux, line) in enumerate(units):
            opacity, shift, grow = text_anim_state(kind, index, count, now, anim_len)
            if opacity <= 0.003 or grow <= 0.003:
                continue
            width_px = fm.horizontalAdvance(piece)
            half = fm.ascent() / 2.0
            target.save()
            target.setOpacity(target.opacity() * opacity)
            target.translate(box.left() + ux + width_px / 2.0 + offset_x,
                             top + line * line_height + half + offset_y + shift * line_height)
            target.scale(grow, grow)
            target.drawText(QPointF(-width_px / 2.0, half), piece)
            target.restore()

    def silhouette(target, offset_x, offset_y, text_color, ring_color):
        if outline > 0.2:
            target.setPen(ring_color)
            for index in range(12):
                angle = 2 * math.pi * index / 12
                dx = offset_x + math.cos(angle) * outline
                dy = offset_y + math.sin(angle) * outline
                if units is not None:
                    unit_pass(target, dx, dy)
                else:
                    target.drawText(box.translated(dx, dy), flags, content)
        target.setPen(text_color)
        if units is not None:
            unit_pass(target, offset_x, offset_y)
        else:
            target.drawText(box.translated(offset_x, offset_y), flags, content)

    if clip.get("background"):
        metrics = QFontMetrics(font)
        text_rect = metrics.boundingRect(box.toRect(), flags, content)
        pad_x = float(clip.get("bg_pad_x", clip.get("bg_pad", 24))) * scale
        pad_y = float(clip.get("bg_pad_y", clip.get("bg_pad", 24))) * scale
        color = QColor(clip.get("bg_color", "#000000"))
        fade = 1.0 if not kind else _clamp(now / min(0.3, anim_len))
        color.setAlphaF(_clamp(clip.get("bg_alpha", 0.5)) * fade)
        painter.setPen(Qt.NoPen)
        painter.setBrush(color)
        area = QRectF(text_rect).adjusted(-pad_x, -pad_y, pad_x, pad_y)
        if clip.get("bg_round", True):
            radius = min(area.width(), area.height()) / 2.0
            if "bg_radius" in clip:
                radius = min(radius, max(0.0, float(clip["bg_radius"])) * scale)
            else:
                radius = min(radius, 18 * scale + min(pad_x, pad_y) * 0.5)
            painter.drawRoundedRect(area, radius, radius)
        else:
            painter.drawRect(area)
    if clip.get("shadow"):
        # The shadow is drawn on a separate layer so the outline does not overlap itself.
        # Тень рисуется на отдельном слое, чтобы контур не накладывался сам на себя.
        width, height = int(math.ceil(rect.width())) + 1, int(math.ceil(rect.height())) + 1
        layer = QImage(width, height, QImage.Format_ARGB32_Premultiplied)
        layer.fill(Qt.transparent)
        lp = QPainter(layer)
        lp.setRenderHint(QPainter.Antialiasing)
        lp.setRenderHint(QPainter.TextAntialiasing)
        lp.setFont(font)
        lp.translate(-rect.left(), -rect.top())
        shadow_color = QColor(clip.get("shadow_color", "#000000"))
        silhouette(lp, float(clip.get("shadow_dx", 4)) * scale,
                   float(clip.get("shadow_dy", 4)) * scale, shadow_color, shadow_color)
        lp.end()
        soft = float(clip.get("shadow_size", 0)) * scale
        if soft > 0.5:
            # Soft shadow: shrinking and enlarging the layer blurs the edges.
            # Мягкая тень: уменьшение и увеличение слоя размывает края.
            factor = 1.0 / (1.0 + soft / 2.0)
            small = layer.scaled(max(1, int(width * factor)), max(1, int(height * factor)),
                                 Qt.IgnoreAspectRatio, Qt.SmoothTransformation)
            layer = small.scaled(width, height, Qt.IgnoreAspectRatio, Qt.SmoothTransformation)
        painter.setOpacity(_clamp(clip.get("shadow_alpha", 0.6)))
        painter.drawImage(QPointF(rect.left(), rect.top()), layer)
        painter.setOpacity(1.0)
    silhouette(painter, 0.0, 0.0, QColor(clip.get("color", "#ffffff")), outline_color)


def text_image(clip, width, height, t=None):
    image = QImage(int(width), int(height), QImage.Format_RGBA8888)
    image.fill(Qt.transparent)
    painter = QPainter(image)
    painter.setRenderHint(QPainter.Antialiasing)
    painter.setRenderHint(QPainter.TextAntialiasing)
    draw_text(painter, clip, QRectF(0, 0, width, height), 1.0, t)
    painter.end()
    return image


class _TextPreview(QWidget):
    """Text preview; with "Custom position" the frame can be dragged with the mouse,
    with light snapping to an invisible 10 x 10 grid.
    Предпросмотр текста; при «Своём положении» рамку можно двигать мышью
    с лёгким притягиванием к невидимой сетке 10 × 10."""
    GRID = 10
    SNAP_PX = 7.0

    def __init__(self, getter, project_size, context=None, editable=None, setter=None, snap=None):
        super().__init__()
        self.getter = getter
        self.snap_enabled = snap or (lambda: True)
        self.anim_time = None
        self.editable = editable or (lambda: False)
        self.setter = setter
        self.project_width = max(1, int(project_size[0]))
        self.project_height = max(1, int(project_size[1]))
        self.context = context if context is not None else QImage()
        self.setMinimumSize(300, 220)
        self.setMouseTracking(True)
        self._drag = None
        self._origin = None
        self._press = QPointF()
        self._guides = ([], [])

    def _target(self):
        return _fit_rect(QRectF(self.rect()).adjusted(12, 26, -12, -12),
                         self.project_width / float(self.project_height))

    def _box(self):
        data = self.getter()
        return [float(data.get("x", 0.08)), float(data.get("y", 0.78)),
                max(0.02, float(data.get("w", 0.84))), max(0.02, float(data.get("h", 0.16)))]

    def _box_pixels(self, box=None):
        target = self._target()
        x, y, w, h = box or self._box()
        return QRectF(target.left() + x * target.width(), target.top() + y * target.height(),
                      w * target.width(), h * target.height())

    def _handles(self, rect):
        c = rect.center()
        return {"nw": rect.topLeft(), "n": QPointF(c.x(), rect.top()),
                "ne": rect.topRight(), "e": QPointF(rect.right(), c.y()),
                "se": rect.bottomRight(), "s": QPointF(c.x(), rect.bottom()),
                "sw": rect.bottomLeft(), "w": QPointF(rect.left(), c.y())}

    def _handle_at(self, pos):
        for name, point in self._handles(self._box_pixels()).items():
            if abs(pos.x() - point.x()) + abs(pos.y() - point.y()) < 14:
                return name
        return None

    def _snap(self, values, span):
        """values = anchor point coordinates (fractions of the frame); return the offset and guide lines. / values — координаты опорных точек (доли кадра); вернуть сдвиг и линии."""
        if not self.snap_enabled():
            # "Snap to grid" is off: free positioning, no magnetic snapping.
            # «Привязка к сетке» выключена: свободное позиционирование без притягивания.
            return 0.0, []
        radius = self.SNAP_PX / max(1.0, span)
        best, shift, lines = radius, 0.0, []
        for value in values:
            nearest = round(value * self.GRID) / float(self.GRID)
            gap = nearest - value
            if abs(gap) <= best:
                if abs(gap) < best - 1e-9:
                    lines = []
                best, shift = abs(gap), gap
                lines.append(nearest)
        return shift, lines

    def paintEvent(self, event):
        painter = QPainter(self)
        painter.setRenderHint(QPainter.Antialiasing)
        painter.setRenderHint(QPainter.TextAntialiasing)
        painter.fillRect(self.rect(), QColor("#0d1015"))
        target = self._target()
        if target.isEmpty():
            return
        painter.setPen(Qt.NoPen)
        painter.setBrush(QColor("#000000"))
        painter.drawRect(target)
        if not self.context.isNull():
            painter.drawImage(target, self.context)
        else:
            _draw_backdrop(painter, target)
        draw_text(painter, self.getter(), target,
                  target.height() / float(self.project_height), self.anim_time)
        if self.editable():
            rect = self._box_pixels()
            painter.setBrush(Qt.NoBrush)
            painter.setPen(QPen(QColor("#7fd4ff"), 1, Qt.DashLine))
            painter.drawRect(rect)
            painter.setBrush(QColor("#7fd4ff"))
            painter.setPen(Qt.NoPen)
            for point in self._handles(rect).values():
                painter.drawRect(QRectF(point.x() - 3.5, point.y() - 3.5, 7, 7))
            painter.setPen(QPen(QColor("#ffd58a"), 1))
            for gx in self._guides[0]:
                x = target.left() + gx * target.width()
                painter.drawLine(QPointF(x, target.top()), QPointF(x, target.bottom()))
            for gy in self._guides[1]:
                y = target.top() + gy * target.height()
                painter.drawLine(QPointF(target.left(), y), QPointF(target.right(), y))
        painter.setBrush(Qt.NoBrush)
        painter.setPen(QPen(QColor("#3d4552"), 1))
        painter.drawRect(target)
        painter.setPen(QColor("#8b95a3"))
        painter.setFont(QFont("Segoe UI", 8, QFont.Bold))
        painter.drawText(QRectF(target.left(), 4, target.width(), 18),
                         Qt.AlignLeft | Qt.AlignVCenter,
                         tr("TEXT_PREVIEW_CAPTION").format(
                             self.project_width, self.project_height))

    def mousePressEvent(self, event):
        if not self.editable() or event.button() != Qt.LeftButton:
            return
        pos = event.position()
        handle = self._handle_at(pos)
        if handle:
            self._drag = handle
        elif self._box_pixels().contains(pos):
            self._drag = "move"
        else:
            self._drag = None
            return
        self._press = pos
        self._origin = self._box()

    def mouseMoveEvent(self, event):
        pos = event.position()
        target = self._target()
        if target.isEmpty() or not self.editable():
            return
        if self._drag is None:
            handle = self._handle_at(pos)
            cursors = {0: Qt.SizeHorCursor, 45: Qt.SizeFDiagCursor,
                       90: Qt.SizeVerCursor, 135: Qt.SizeBDiagCursor}
            cursors = {name: cursors[self._handle_cursor_angle(name)]
                       for name in ("nw", "n", "ne", "e", "se", "s", "sw", "w")}
            self.setCursor(cursors.get(handle, Qt.OpenHandCursor
                           if self._box_pixels().contains(pos) else Qt.ArrowCursor))
            return
        dx = (pos.x() - self._press.x()) / target.width()
        dy = (pos.y() - self._press.y()) / target.height()
        x, y, w, h = self._origin
        gx, gy = [], []
        if self._drag == "move":
            x, y = x + dx, y + dy
            sx, gx = self._snap((x, x + w / 2.0, x + w), target.width())
            sy, gy = self._snap((y, y + h / 2.0, y + h), target.height())
            x, y = x + sx, y + sy
        else:
            left, top, right, bottom = x, y, x + w, y + h
            d = self._drag
            if "w" in d:
                left += dx
                sx, gx = self._snap((left,), target.width()); left += sx
            if "e" in d:
                right += dx
                sx, gx = self._snap((right,), target.width()); right += sx
            if "n" in d:
                top += dy
                sy, gy = self._snap((top,), target.height()); top += sy
            if "s" in d:
                bottom += dy
                sy, gy = self._snap((bottom,), target.height()); bottom += sy
            if right - left < 0.03:
                if "w" in d: left = right - 0.03
                else: right = left + 0.03
            if bottom - top < 0.03:
                if "n" in d: top = bottom - 0.03
                else: bottom = top + 0.03
            x, y, w, h = left, top, right - left, bottom - top
        self._guides = (gx, gy)
        if self.setter:
            self.setter(x, y, w, h)
        self.update()

    def mouseReleaseEvent(self, event):
        self._drag = None
        self._guides = ([], [])
        self.update()


class TextDialog(QDialog):
    def __init__(self, clip, parent=None, context=None, project_size=(1920, 1080)):
        super().__init__(parent)
        self.setWindowTitle(tr("TEXT_WORD"))
        self.setWindowFlags(self.windowFlags() | Qt.WindowMinimizeButtonHint
                            | Qt.WindowMaximizeButtonHint)
        self.setMinimumWidth(680)
        self.resize(920, 700)
        self.clip = dict(clip)
        outer = QHBoxLayout(self)
        outer.setSpacing(12)
        left, right = QVBoxLayout(), QVBoxLayout()
        left.setSpacing(8); right.setSpacing(8)
        # The settings column is narrow (the edit fields are about 3/5 of their former width); the preview takes the rest.
        # Колонка настроек узкая (поля примерно 3/5 прежней ширины); остальное занимает предпросмотр.
        right.setContentsMargins(0, 0, 0, 0)
        right_panel = QWidget()
        right_panel.setLayout(right)
        right_panel.setFixedWidth(410)
        outer.addLayout(left, 1)
        outer.addWidget(right_panel, 0)
        self.preview = _TextPreview(self._current, project_size, context,
                                    editable=lambda: self.placement_key() == "custom",
                                    setter=self._set_box,
                                    snap=lambda: self.snap_grid.isChecked())
        left.addWidget(self.preview, 1)
        preview_hint = QLabel(tr("TEXT_PREVIEW_HINT"))
        preview_hint.setWordWrap(True)
        preview_hint.setStyleSheet("color:#9aa3af; font-size:8pt;")
        left.addWidget(preview_hint)

        form = QFormLayout()
        form.setSpacing(4)
        form.setVerticalSpacing(4)
        form.setLabelAlignment(Qt.AlignRight | Qt.AlignVCenter)
        form.setFieldGrowthPolicy(QFormLayout.AllNonFixedFieldsGrow)
        self.placement = QComboBox()
        for key in TEXT_PLACEMENT_ORDER:
            self.placement.addItem(tr(TEXT_PLACEMENTS[key]["label"]), key)
        index = self.placement.findData(str(clip.get("placement", "subtitle")))
        self.placement.setCurrentIndex(index if index >= 0 else 0)
        self.snap_grid = QCheckBox(tr("TEXT_SNAP_GRID"))
        self.snap_grid.setChecked(bool(clip.get("snap_grid", True)))
        place_row = QHBoxLayout()
        place_row.addWidget(self.placement, 1)
        place_row.addWidget(self.snap_grid)
        self._row(form, tr("TEXT_PLACEMENT"), place_row, True)
        self.content = QPlainTextEdit(str(clip.get("text", "")))
        self.content.setFixedHeight(64)
        self._row(form, tr("TEXT_CONTENT"), self.content)
        self.font = QFontComboBox()
        self.font.setCurrentFont(QFont(clip.get("font", "Segoe UI")))
        self.size = QSpinBox(); self.size.setRange(8, 400)
        self.size.setSuffix(" px")
        self.size.setToolTip(tr("TEXT_SIZE"))
        self.size.setValue(int(clip.get("size", 72)))
        font_row = QHBoxLayout()
        font_row.addWidget(self.font, 1)
        font_row.addWidget(self.size)
        self._row(form, tr("TEXT_FONT"), font_row)
        style_row = QHBoxLayout()
        self.bold = QCheckBox(tr("TEXT_BOLD")); self.bold.setChecked(bool(clip.get("bold")))
        self.italic = QCheckBox(tr("TEXT_ITALIC")); self.italic.setChecked(bool(clip.get("italic")))
        style_row.addWidget(self.bold); style_row.addWidget(self.italic)
        self.align = QComboBox()
        self.align.setToolTip(tr("TEXT_ALIGN").rstrip(":： "))
        style_row.addWidget(self.align, 1)
        self._row(form, tr("TEXT_STYLE"), style_row, True)
        for label, key in ((tr("TEXT_ALIGN_LEFT"), "left"), (tr("TEXT_ALIGN_CENTER"), "center"), (tr("TEXT_ALIGN_RIGHT"), "right")):
            self.align.addItem(label, key)
        self.align.setCurrentIndex(max(0, self.align.findData(clip.get("align", "center"))))
        self.color_value = QColor(clip.get("color", "#ffffff"))
        self.color = QPushButton(); self.color.clicked.connect(lambda: self._pick("color_value"))
        self._row(form, tr("TEXT_COLOR"), self.color)
        outline_row = QHBoxLayout()
        self.outline = QDoubleSpinBox(); self.outline.setRange(0, 20); self.outline.setSingleStep(0.5)
        self.outline.setValue(float(clip.get("outline", 0.0)))
        self.outline_color_value = QColor(clip.get("outline_color", "#000000"))
        self.outline_color = QPushButton()
        self.outline_color.clicked.connect(lambda: self._pick("outline_color_value"))
        outline_row.addWidget(self.outline, 1); outline_row.addWidget(self.outline_color, 1)
        self._row(form, tr("TEXT_OUTLINE"), outline_row)
        bg_row = QHBoxLayout()
        self.background = QCheckBox(tr("TEXT_BG"))
        self.background.setChecked(bool(clip.get("background")))
        self.bg_color_value = QColor(clip.get("bg_color", "#000000"))
        self.bg_color = QPushButton()
        self.bg_color.clicked.connect(lambda: self._pick("bg_color_value"))
        self.bg_round = QCheckBox(tr("TEXT_BG_ROUND"))
        self.bg_round.setChecked(bool(clip.get("bg_round", True)))
        bg_row.addWidget(self.background); bg_row.addWidget(self.bg_color, 1)
        self._row(form, tr("TEXT_BG_ROW"), bg_row, True)
        # Corner radius in pixels on its own row. / Радиус скругления в пикселях в отдельной строке.
        radius_row = QHBoxLayout()
        self.bg_radius = QSpinBox(); self.bg_radius.setRange(0, 300)
        self.bg_radius.setSuffix(" px")
        legacy = 18 + 0.5 * min(int(clip.get("bg_pad_x", clip.get("bg_pad", 24))),
                                int(clip.get("bg_pad_y", clip.get("bg_pad", 24))))
        self.bg_radius.setValue(int(round(float(clip.get("bg_radius", legacy)))))
        radius_row.addWidget(self.bg_round)
        radius_row.addWidget(self.bg_radius, 1)
        self._row(form, tr("TEXT_BG_RADIUS"), radius_row)
        self.bg_alpha = QSlider(Qt.Horizontal); self.bg_alpha.setRange(0, 100)
        self.bg_alpha.setValue(int(float(clip.get("bg_alpha", 0.5)) * 100))
        self._row(form, tr("TEXT_BG_ALPHA"), self.bg_alpha)
        old_pad = int(clip.get("bg_pad", 24))
        self.bg_pad_x = QSpinBox(); self.bg_pad_x.setRange(0, 300)
        self.bg_pad_x.setSuffix(" px")
        self.bg_pad_x.setValue(int(clip.get("bg_pad_x", old_pad)))
        self.bg_pad_y = QSpinBox(); self.bg_pad_y.setRange(0, 300)
        self.bg_pad_y.setSuffix(" px")
        self.bg_pad_y.setValue(int(clip.get("bg_pad_y", old_pad)))
        self._row(form, tr("TEXT_BG_PAD_X"), self.bg_pad_x)
        self._row(form, tr("TEXT_BG_PAD_Y"), self.bg_pad_y)
        shadow_row = QHBoxLayout()
        self.shadow = QCheckBox(tr("TEXT_SHADOW"))
        self.shadow.setChecked(bool(clip.get("shadow")))
        self.shadow_color_value = QColor(clip.get("shadow_color", "#000000"))
        self.shadow_color = QPushButton()
        self.shadow_color.clicked.connect(lambda: self._pick("shadow_color_value"))
        shadow_row.addWidget(self.shadow); shadow_row.addWidget(self.shadow_color, 1)
        self._row(form, tr("TEXT_SHADOW_ROW"), shadow_row, True)
        self.shadow_alpha = QSlider(Qt.Horizontal); self.shadow_alpha.setRange(0, 100)
        self.shadow_alpha.setValue(int(float(clip.get("shadow_alpha", 0.6)) * 100))
        self._row(form, tr("TEXT_SHADOW_ALPHA"), self.shadow_alpha)
        offset_row = QHBoxLayout()
        self.shadow_dx = QSpinBox(); self.shadow_dx.setRange(-100, 100)
        self.shadow_dx.setPrefix("X: "); self.shadow_dx.setValue(int(clip.get("shadow_dx", 4)))
        self.shadow_dy = QSpinBox(); self.shadow_dy.setRange(-100, 100)
        self.shadow_dy.setPrefix("Y: "); self.shadow_dy.setValue(int(clip.get("shadow_dy", 4)))
        offset_row.addWidget(self.shadow_dx); offset_row.addWidget(self.shadow_dy)
        self._row(form, tr("TEXT_SHADOW_OFFSET"), offset_row)
        self.shadow_size = QSpinBox(); self.shadow_size.setRange(0, 100)
        self.shadow_size.setSuffix(" px")
        self.shadow_size.setValue(int(clip.get("shadow_size", 6)))
        self._row(form, tr("TEXT_SHADOW_SIZE"), self.shadow_size)
        # Animation (plays once at the start of the clip). / Анимация (один раз в начале клипа).
        anim_row = QHBoxLayout()
        self.anim = QComboBox()
        for key in TEXT_ANIMS:
            self.anim.addItem(tr(TEXT_ANIM_LABELS[key]), key)
        self.anim.setCurrentIndex(max(0, self.anim.findData(clip.get("anim", "none"))))
        self.anim_duration = QDoubleSpinBox()
        self.anim_duration.setRange(0.2, 10.0)
        self.anim_duration.setSingleStep(0.1)
        self.anim_duration.setSuffix(" s")
        self.anim_duration.setValue(float(clip.get("anim_duration", TEXT_ANIM_DEFAULT_DURATION)))
        # Play symbol like the transport buttons of the main window; text fallback without the icon file.
        # Символ воспроизведения, как у кнопок плеера главного окна; без файла значка — текст.
        self.anim_play = QPushButton("")
        icon_path = os.path.join(app_dir(), "icons", "play.png")
        icon = QIcon(icon_path) if os.path.isfile(icon_path) else QIcon()
        if icon.isNull():
            self.anim_play.setText("\u25B6")
        else:
            self.anim_play.setIcon(icon)
        self.anim_play.setFixedWidth(36)
        self.anim_play.setToolTip(tr("TEXT_ANIM_PLAY"))
        anim_row.addWidget(self.anim, 1)
        anim_row.addWidget(self.anim_duration)
        anim_row.addWidget(self.anim_play)
        self._row(form, tr("TEXT_ANIM"), anim_row, True)
        right.addLayout(form)
        separator = QFrame(); separator.setFrameShape(QFrame.HLine)
        separator.setStyleSheet("color:#3d4552;")
        right.addWidget(separator)
        self.status = QLabel(); self.status.setWordWrap(True)
        self.status.setStyleSheet("color:#9aa3af; font-size:8pt;")
        right.addWidget(self.status)
        right.addStretch()
        buttons = QHBoxLayout()
        ok = QPushButton(tr("APPLY")); cancel = QPushButton(tr("CANCEL"))
        ok.clicked.connect(self.accept); cancel.clicked.connect(self.reject)
        buttons.addWidget(ok); buttons.addStretch(); buttons.addWidget(cancel)
        right.addLayout(buttons)

        self.placement.currentIndexChanged.connect(self._placement_changed)
        self._anim_timer = QTimer(self)
        self._anim_timer.timeout.connect(self._anim_tick)
        self.anim_play.clicked.connect(self._anim_start)
        self.anim.currentIndexChanged.connect(self._anim_start)
        self.anim_duration.valueChanged.connect(self._anim_start)
        self.snap_grid.toggled.connect(self.preview.update)
        self.content.textChanged.connect(self.preview.update)
        self.font.currentFontChanged.connect(self.preview.update)
        self.size.valueChanged.connect(self.preview.update)
        self.bold.toggled.connect(self.preview.update)
        self.italic.toggled.connect(self.preview.update)
        self.align.currentIndexChanged.connect(self.preview.update)
        self.outline.valueChanged.connect(self.preview.update)
        self.background.toggled.connect(self._bg_toggled)
        self.bg_alpha.valueChanged.connect(self._bg_toggled)
        self.bg_round.toggled.connect(self._bg_toggled)
        self.bg_radius.valueChanged.connect(self.preview.update)
        self.bg_pad_x.valueChanged.connect(self.preview.update)
        self.bg_pad_y.valueChanged.connect(self.preview.update)
        self.shadow_size.valueChanged.connect(self.preview.update)
        self.shadow.toggled.connect(self._bg_toggled)
        self.shadow_alpha.valueChanged.connect(self.preview.update)
        self.shadow_dx.valueChanged.connect(self.preview.update)
        self.shadow_dy.valueChanged.connect(self.preview.update)
        self._prev_key = self.placement_key()
        self._anim_clock = 0.0
        self.snap_grid.setEnabled(self.placement_key() == "custom")
        self._refresh_buttons()
        self.anim_duration.setEnabled(self.anim.currentData() != "none")
        self.anim_play.setEnabled(self.anim.currentData() != "none")
        self._refresh_status()

    def _row(self, form, label, field, wide=False):
        """Adds a settings row; all fields fill the column, so there is no gap after the label.
        Добавляет строку настроек; все поля заполняют колонку, поэтому после подписи нет пустого места."""
        form.addRow(label, field)

    def _anim_start(self, *_):
        """Plays the animation in the preview once. / Один раз проигрывает анимацию в предпросмотре."""
        kind = self.anim.currentData()
        self.anim_duration.setEnabled(kind != "none")
        self.anim_play.setEnabled(kind != "none")
        if kind == "none":
            self._anim_timer.stop()
            self.preview.anim_time = None
        else:
            self._anim_clock = 0.0
            self.preview.anim_time = 0.0
            self._anim_timer.start(33)
        self.preview.update()

    def _anim_tick(self):
        self._anim_clock += 0.033
        if self._anim_clock >= self.anim_duration.value() + 0.1:
            self._anim_timer.stop()
            self.preview.anim_time = None
        else:
            self.preview.anim_time = self._anim_clock
        self.preview.update()

    def done(self, code):
        self._anim_timer.stop()
        super().done(code)

    def placement_key(self):
        return self.placement.currentData() or "custom"

    def _current(self):
        data = dict(self.clip)
        data.update(self.result_text())
        return data

    def _placement_changed(self, *_):
        key = self.placement_key()
        preset = TEXT_PLACEMENTS.get(key)
        previous = TEXT_PLACEMENTS.get(getattr(self, "_prev_key", None))
        if key == "custom" and previous and "x" in previous:
            self.clip.update({k: previous[k] for k in ("x", "y", "w", "h")})
        self._prev_key = key
        if preset and key != "custom":
            self.align.setCurrentIndex(max(0, self.align.findData(preset["align"])))
        self.snap_grid.setEnabled(key == "custom")
        self._refresh_status()
        self.preview.update()

    def _refresh_status(self):
        key = self.placement_key()
        if key == "custom":
            self.status.setText(tr("TEXT_STATUS_CUSTOM"))
        else:
            preset = TEXT_PLACEMENTS[key]
            self.status.setText(tr("TEXT_STATUS_ZONE").format(
                preset["y"] * 100, (preset["y"] + preset["h"]) * 100, preset["w"] * 100))

    def _bg_toggled(self, *_):
        enabled = self.background.isChecked()
        self.bg_color.setEnabled(enabled)
        self.bg_alpha.setEnabled(enabled)
        self.bg_round.setEnabled(enabled)
        self.bg_radius.setEnabled(enabled and self.bg_round.isChecked())
        self.bg_pad_x.setEnabled(enabled)
        self.bg_pad_y.setEnabled(enabled)
        shadow = self.shadow.isChecked()
        for widget in (self.shadow_color, self.shadow_alpha, self.shadow_dx, self.shadow_dy,
                       self.shadow_size):
            widget.setEnabled(shadow)
        self.preview.update()

    def _set_box(self, x, y, w, h):
        self.clip.update({"x": x, "y": y, "w": w, "h": h})
        self.preview.update()

    def _pick(self, attribute):
        color = pick_color(getattr(self, attribute), self, tr("COLOR_PICK_TITLE"))
        if color.isValid():
            setattr(self, attribute, color)
            self._refresh_buttons()

    def _refresh_buttons(self):
        for attribute, button in (("color_value", self.color),
                                  ("outline_color_value", self.outline_color),
                                  ("bg_color_value", self.bg_color),
                                  ("shadow_color_value", self.shadow_color)):
            color = getattr(self, attribute)
            text_color = "#000000" if color.lightness() > 128 else "#ffffff"
            button.setText(color.name())
            button.setStyleSheet("QPushButton { background: %s; color: %s; }"
                                 % (color.name(), text_color))
        self._bg_toggled()

    def result_text(self):
        key = self.placement_key()
        data = {"text": self.content.toPlainText(),
                "font": self.font.currentFont().family(),
                "size": self.size.value(),
                "bold": self.bold.isChecked(),
                "italic": self.italic.isChecked(),
                "align": self.align.currentData(),
                "color": self.color_value.name(),
                "outline": self.outline.value(),
                "outline_color": self.outline_color_value.name(),
                "background": self.background.isChecked(),
                "bg_color": self.bg_color_value.name(),
                "bg_alpha": self.bg_alpha.value() / 100.0,
                "bg_round": self.bg_round.isChecked(),
                "bg_radius": self.bg_radius.value(),
                "bg_pad_x": self.bg_pad_x.value(),
                "bg_pad_y": self.bg_pad_y.value(),
                "shadow_size": self.shadow_size.value(),
                "shadow": self.shadow.isChecked(),
                "shadow_color": self.shadow_color_value.name(),
                "shadow_alpha": self.shadow_alpha.value() / 100.0,
                "shadow_dx": self.shadow_dx.value(),
                "shadow_dy": self.shadow_dy.value(),
                "placement": key,
                "snap_grid": self.snap_grid.isChecked(),
                "anim": self.anim.currentData() or "none",
                "anim_duration": round(self.anim_duration.value(), 2)}
        preset = TEXT_PLACEMENTS.get(key)
        if preset and key != "custom":
            data.update({k: preset[k] for k in ("x", "y", "w", "h")})
        else:
            data.update({k: self.clip.get(k, default_text()[k]) for k in ("x", "y", "w", "h")})
        return data