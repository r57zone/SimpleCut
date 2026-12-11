import time
from PySide6.QtCore import Qt, QRectF, Signal
from PySide6.QtGui import QColor, QPainter, QPen, QImage
from PySide6.QtWidgets import QFrame, QMenu
from effects import apply_source_crop

HOLD_SECONDS = 0.5
FULL_FRAME = (0.0, 0.0, 1.0, 1.0)
BACKGROUNDS = {"dark": ("#08090b", "#000000"), "light": ("#343c45", "#2d343c")}
NO_CROP = (0.0, 0.0, 0.0, 0.0)


def _clamp01(value):
    return max(0.0, min(1.0, float(value)))


class PreviewWidget(QFrame):
    text_edit_requested = Signal(str)
    background_changed = Signal(str)
    resolution_changed = Signal(float)
    RESOLUTIONS = (0.3, 0.5, 0.7, 1.0)

    def __init__(self):
        super().__init__()
        self.setStyleSheet("QFrame { background: #08090b; border: none; }")
        self.background = "dark"
        self.resolution = 1.0
        self.motion = {}
        self.frames = {}
        self.overlays = {}
        self.expected = {}
        self.marks = []              # object-remover squares (fractions of the frame) / квадраты удаления объектов (доли кадра)
        self._canvas = None
        self.track_order = []
        self.track_opacity = {}
        self.project_width = 1920
        self.project_height = 1080
        self.setMinimumSize(320, 180)
        self.setMouseTracking(True)

    def set_motion(self, clip_id, value):
        """value = (angle deg, dx, dy, scale) or None: rotation and "Wackeln/Welle". / value = (угол°, dx, dy, масштаб) или None — поворот и «Wackeln/Welle»."""
        if value is None:
            if self.motion.pop(clip_id, None) is not None:
                self.update()
        elif self.motion.get(clip_id) != value:
            self.motion[clip_id] = value
            self.update()

    def set_background(self, name):
        self.background = name if name in BACKGROUNDS else "dark"
        self.update()

    def contextMenuEvent(self, event):
        from i18n import tr
        menu = QMenu(self)
        actions = {}
        for key, label in (("light", "PREVIEW_BG_LIGHT"), ("dark", "PREVIEW_BG_DARK")):
            action = menu.addAction(tr(label))
            action.setCheckable(True)
            action.setChecked(self.background == key)
            actions[action] = key
        # Preview resolution: only the on-screen preview, never the exported video.
        # Разрешение предпросмотра: только картинка на экране, не экспортируемое видео.
        menu.addSeparator()
        sub = menu.addMenu(tr("PREVIEW_RESOLUTION"))
        scales = {}
        for value in self.RESOLUTIONS:
            action = sub.addAction("{}x".format(("%g" % value)))
            action.setCheckable(True)
            action.setChecked(abs(self.resolution - value) < 0.001)
            scales[action] = value
        chosen = menu.exec(event.globalPos())
        if chosen in actions:
            self.set_background(actions[chosen])
            self.background_changed.emit(actions[chosen])
        elif chosen in scales:
            self.resolution = scales[chosen]
            self.resolution_changed.emit(scales[chosen])

    def set_project_size(self, width, height):
        self.project_width = max(1, int(width))
        self.project_height = max(1, int(height))
        self.update()

    def set_track_order(self, track_ids):
        self.track_order = list(track_ids)
        self.update()

    def set_track_opacity(self, values):
        self.track_opacity = dict(values)
        self.update()

    def set_marks(self, marks):
        """White squares that mark object-remover regions in the preview. / Белые квадраты, отмечающие области удаления объектов в предпросмотре."""
        marks = [tuple(m) for m in marks]
        if marks != self.marks:
            self.marks = marks
            self.update()

    def set_overlay_layers(self, track_id, layers):
        self.overlays[track_id] = layers
        self.update()

    @staticmethod
    def _cropped(raw, crop):
        if not raw or raw.isNull():
            return raw
        cl, ct, cr, cb = crop
        if cl + ct + cr + cb <= 0.001:
            return raw
        w, h = raw.width(), raw.height()
        rect = QRectF(cl * w, ct * h, max(1.0, (1 - cl - cr) * w),
                      max(1.0, (1 - ct - cb) * h))
        return raw.copy(rect.toAlignedRect())

    def set_expected_clips(self, track_id, clip_ids, live_ids=None, hold=True):
        """Who is allowed to show a frame on this tick.
        Frames of departed clips are removed immediately instead of lingering as ghosts.
        Exception: the seam between cuts: while the currently playing clip has no frame
        of its own yet, the track's previous frame stays on screen (no longer than
        HOLD_SECONDS), so that a black screen does not flash instead.
        Кто имеет право показывать кадр в этом тике.
        Кадры ушедших клипов удаляются сразу, а не висят призраками.
        Исключение — стык нарезок: пока у играющего сейчас клипа ещё нет своего
        кадра, прошлый кадр дорожки держится на экране (не дольше HOLD_SECONDS),
        чтобы вместо него не мелькал чёрный экран."""
        allowed = set(clip_ids)
        self.expected[track_id] = allowed
        slots = self.frames.get(track_id)
        if slots:
            live = set(live_ids) if live_ids is not None else set()
            # hold=False (a click / jump of the playhead): never keep an old frame on screen.
            # hold=False (клик / скачок указателя): старый кадр на экране не удерживать.
            waiting = hold and bool(live) and not any(cid in slots for cid in live)
            now = time.monotonic()
            for clip_id in list(slots):
                if clip_id in allowed:
                    continue
                if waiting:
                    since = slots[clip_id].setdefault("held_since", now)
                    if now - since < HOLD_SECONDS:
                        continue
                slots.pop(clip_id, None)
            if not slots:
                self.frames.pop(track_id, None)
        self.update()

    def set_frame(self, track_id, image, clip_id, opacity=1.0, z=0.0,
                  rect=FULL_FRAME, crop=NO_CROP, background=None):
        if image is None or image.isNull() or clip_id is None:
            return
        if clip_id not in self.expected.get(track_id, ()):
            return
        self.frames.setdefault(track_id, {})[clip_id] = {
            "raw": image, "image": self._cropped(image, tuple(crop)),
            "opacity": _clamp01(opacity), "z": float(z), "clip_id": clip_id,
            "rect": tuple(rect), "crop": tuple(crop), "background": background}
        self.update()

    def set_frame_state(self, track_id, clip_id, opacity, z=None,
                        rect=None, crop=None, background=None):
        entry = (self.frames.get(track_id) or {}).get(clip_id)
        if not entry:
            return
        changed = abs(entry["opacity"] - _clamp01(opacity)) >= 0.002
        entry["opacity"] = _clamp01(opacity)
        if z is not None and abs(entry["z"] - float(z)) > 0.001:
            entry["z"] = float(z)
            changed = True
        if rect is not None and tuple(rect) != entry["rect"]:
            entry["rect"] = tuple(rect)
            changed = True
        if crop is not None and tuple(crop) != entry["crop"]:
            entry["crop"] = tuple(crop)
            entry["image"] = self._cropped(entry["raw"], entry["crop"])
            changed = True
        if background != entry.get("background"):
            entry["background"] = background
            changed = True
        if changed:
            self.update()

    def remove_frame(self, track_id, clip_id=None):
        if clip_id is None:
            self.frames.pop(track_id, None)
            self.overlays.pop(track_id, None)
            self.expected.pop(track_id, None)
        else:
            slots = self.frames.get(track_id)
            if slots is not None:
                slots.pop(clip_id, None)
                if not slots:
                    self.frames.pop(track_id, None)
        self.update()

    def clear_frames(self):
        self.frames.clear()
        self.overlays.clear()
        self.expected.clear()
        self.update()

    def target_rect(self):
        area = self.rect().adjusted(8, 8, -8, -8)
        if area.width() <= 0 or area.height() <= 0:
            return QRectF()
        ratio = self.project_width / float(self.project_height)
        width = area.width()
        height = int(width / ratio)
        if height > area.height():
            height = area.height()
            width = int(height * ratio)
        return QRectF(area.center().x() - width / 2,
                      area.center().y() - height / 2, width, height)

    def _layers(self, exclude=None):
        result = []
        for track_id in self.track_order:
            alpha = _clamp01(self.track_opacity.get(track_id, 1.0))
            if alpha <= 0.002:
                continue
            items = []
            for entry in (self.frames.get(track_id) or {}).values():
                if exclude is not None and entry.get("clip_id") == exclude:
                    continue
                items.append((entry["z"], entry.get("clip"), entry["image"],
                              alpha * entry["opacity"], entry["rect"],
                              entry.get("background"), self.motion.get(entry.get("clip_id"))))
            for layer in self.overlays.get(track_id, []):
                clip = layer.get("clip") or {}
                if exclude is not None and clip.get("id") == exclude:
                    continue
                items.append((layer["z"], layer.get("clip"), layer.get("image"),
                              alpha * layer["opacity"], layer.get("rect", FULL_FRAME),
                              layer.get("background"), self.motion.get(clip.get("id"))))
            items.sort(key=lambda item: item[0])
            result.extend(items)
        return result

    def snapshot(self, exclude=None, max_width=720):
        """Picture of the project frame as currently shown, without one clip (green screen preview).
        Кадр проекта в том виде, как он сейчас показан, без одного клипа (предпросмотр хромакея)."""
        target = self.target_rect()
        if target.isEmpty():
            return None
        width, height = max(2, int(target.width())), max(2, int(target.height()))
        image = QImage(width, height, QImage.Format_ARGB32)
        image.fill(QColor(BACKGROUNDS[self.background][1]))
        painter = QPainter(image)
        painter.setRenderHint(QPainter.SmoothPixmapTransform)
        local = QRectF(0, 0, width, height)
        for _, _, layer_image, alpha, rect, background, motion in self._layers(exclude):
            self._draw_layer(painter, local, layer_image, alpha, rect, background, motion)
        painter.end()
        if width > max_width:
            image = image.scaledToWidth(max_width, Qt.SmoothTransformation)
        return image

    def clip_layer(self, clip_id):
        """(image, rect) of a clip as currently shown, or None. / (картинка, прямоугольник) клипа, как он сейчас показан, или None."""
        for slots in self.frames.values():
            entry = slots.get(clip_id)
            if entry is not None:
                return entry["image"], tuple(entry["rect"])
        return None

    def _draw_layer(self, painter, target, image, alpha, rect, background=None, motion=None):
        if image is None or image.isNull() or alpha <= 0.002:
            return
        pixel = QRectF(target.left() + rect[0] * target.width(),
                       target.top() + rect[1] * target.height(),
                       rect[2] * target.width(), rect[3] * target.height())
        painter.save()
        painter.setClipRect(target)
        if background:
            w = max(1, int(target.width()))
            h = max(1, int(target.height()))
            if (self._canvas is None or self._canvas.width() != w
                    or self._canvas.height() != h):
                self._canvas = QImage(w, h, QImage.Format_ARGB32)
            canvas = self._canvas
            canvas.fill(QColor(background))
            cp = QPainter(canvas)
            cp.setRenderHint(QPainter.SmoothPixmapTransform)
            local = QRectF(rect[0] * w, rect[1] * h, rect[2] * w, rect[3] * h)
            cp.drawImage(local, image)
            cp.end()
            painter.setOpacity(alpha)
            painter.drawImage(target, canvas)
        else:
            painter.setOpacity(alpha)
            if motion is not None:
                angle, dx, dy, scale = motion
                painter.translate(pixel.center().x() + dx * target.width(),
                                  pixel.center().y() + dy * target.height())
                painter.rotate(angle)
                painter.scale(scale, scale)
                painter.drawImage(QRectF(-pixel.width() / 2.0, -pixel.height() / 2.0,
                                         pixel.width(), pixel.height()), image)
            else:
                painter.drawImage(pixel, image)
        painter.restore()

    def paintEvent(self, event):
        painter = QPainter(self)
        painter.setRenderHint(QPainter.Antialiasing)
        painter.setRenderHint(QPainter.SmoothPixmapTransform)
        outer, canvas = BACKGROUNDS[self.background]
        painter.fillRect(self.rect(), QColor(outer))
        target = self.target_rect()
        if target.isEmpty():
            return
        painter.fillRect(target, QColor(canvas))
        painter.save()
        painter.setClipRect(target)
        for _, _, image, alpha, rect, background, motion in self._layers():
            self._draw_layer(painter, target, image, alpha, rect, background, motion)
        # White squares, 75 % transparent (25 % opacity), over the removed objects. / Белые квадраты с прозрачностью 75 % (непрозрачность 25 %) поверх удаляемых объектов.
        for x, y, w, h in self.marks:
            painter.fillRect(QRectF(target.left() + x * target.width(),
                                    target.top() + y * target.height(),
                                    w * target.width(), h * target.height()),
                             QColor(255, 255, 255, 64))
        painter.restore()

    def mouseDoubleClickEvent(self, event):
        target = self.target_rect()
        if target.isEmpty():
            return
        pos = event.position()
        for _, clip, image, alpha, rect, _, _m in reversed(self._layers()):
            if clip is None or alpha <= 0.02 or image is None:
                continue
            pixel = QRectF(target.left() + rect[0] * target.width(),
                           target.top() + rect[1] * target.height(),
                           rect[2] * target.width(), rect[3] * target.height())
            if pixel.contains(pos):
                self.text_edit_requested.emit(clip.get("id"))
                return
