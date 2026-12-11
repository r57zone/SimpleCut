import os
import json
import uuid
import threading
import time

from PySide6.QtCore import (Qt, QRectF, QPointF, Signal, QObject, QRunnable,
                            QThreadPool, QTimer)
from PySide6.QtGui import (QColor, QPainter, QPen, QFont, QKeySequence,
                           QPolygonF, QCursor, QPixmap, QFontMetrics)
from PySide6.QtWidgets import QWidget, QMenu, QInputDialog, QToolTip, QDialog, QMessageBox

from core.media import (app_dir, media_type, get_duration, has_audio_stream, compute_waveform,
                        WAVE_PEAKS_PER_SECOND)
from core.model import (TEXT_STYLE_KEYS, clip_blur, clip_motion, TRANSITIONS, TRANSITION_LABEL_KEYS, clip_transition_kind,
                        SPEED_MIN, SPEED_MAX, SPEED_PRESETS,
                        clip_speed, format_speed, clip_order_key, clip_geometry, clip_level, clip_missing,
                        clip_source_limit, clip_loop_length, loop_local_time, is_still, clip_transition_durations, distribute_evenly,
                        split_fades, link_group, new_track, default_place, format_timecode,
                        format_duration,
                        DEFAULT_IMAGE_DURATION, IMAGE_DURATION, sort_dropped_paths)
from ui.style import ACCENT
from i18n import tr

SELECT_COLOR = "#d0d4db"
RANGE_COLOR = "#7fd4ff"


class _WaveSignals(QObject):
    ready = Signal(str, object)


class _WaveTask(QRunnable):
    """Computes the sound waveform in the background so the window does not freeze. / Считает волну звука в фоне, чтобы окно не подвисало."""

    def __init__(self, path, signals, stop_event):
        super().__init__()
        self.path = path
        self.signals = signals
        self.stop_event = stop_event

    def run(self):
        try:
            peaks = compute_waveform(self.path, self.stop_event)
        except Exception:
            peaks = b""
        if self.stop_event.is_set():
            return
        try:
            self.signals.ready.emit(self.path, peaks)
        except RuntimeError:
            pass


# Filters stored in the clip dict: key -> name key (sharpen, noise reduction, stabilisation).
# Фильтры, хранящиеся в словаре клипа: ключ -> ключ названия (резкость, шумоподавление, стабилизация).
FILTER_EFFECTS = (("sharpen", "SHARPEN"), ("denoise", "DENOISE"), ("stabilize", "STABILIZE"),
                  ("oldfilm", "OLDFILM"))


class TimelineWidget(QWidget):
    playhead_changed = Signal(float)
    content_changed = Signal()
    track_rename_requested = Signal(int)
    status_message = Signal(str)
    history_changed = Signal()
    render_range_requested = Signal()
    range_changed = Signal()
    files_dropped = Signal(list)

    RULER_HEIGHT = 30
    TRACK_HEIGHT = 58
    TRACK_LABEL_WIDTH = 180
    LEFT_MARGIN = 0
    BOTTOM_BAR = 0
    ADD_BUTTON = 26

    def __init__(self):
        super().__init__()
        self.setMinimumHeight(200)
        self.setFocusPolicy(Qt.StrongFocus)
        self.setAcceptDrops(True)
        self.setMouseTracking(True)
        self.tracks = [new_track("video", 1), new_track("audio", 1)]
        self.active_track = 0
        self.pixels_per_second = 35.0
        self.horizontal_offset = 0
        self.vertical_offset = 0
        self.horizontal_scrollbar = None
        self.vertical_scrollbar = None
        self.playhead = 0.0
        self.selected = None
        self.selected_ids = set()
        self.clip_clipboard = None
        self.place_clipboard = None
        self.effects_clipboard = None
        self.drag_mode = None
        self.drag_clip = None
        self.drag_original = None
        self.drag_group = []
        self.drag_mouse_x = 0
        self.drag_offset0 = 0
        self._last_move = None
        self._autoscroll = QTimer(self)
        self._autoscroll.setInterval(30)
        self._autoscroll.timeout.connect(self._autoscroll_tick)
        self.drag_mouse_y = 0
        self.drag_start_y = 0
        self.track_level_drag = None
        self.track_drag_index = None
        self.track_drop_index = None
        self.track_drag_start_y = 0
        self.drop_track_hint = None
        self.playhead_drag = False
        self.range_drag = False
        self.range_anchor = None
        self.range_start = None
        self.range_end = None
        self.hover_clip_id = None
        self.hover_handle = None
        self.marquee = None
        self.drag_moved = False
        self._collapse_to = None
        self.wave_cache = {}
        self._wave_pending = set()
        self._wave_stop = threading.Event()
        self._wave_signals = _WaveSignals()
        self._wave_signals.ready.connect(self._on_wave_ready)
        self._wave_pool = QThreadPool(self)
        self._wave_pool.setMaxThreadCount(1)
        self._wave_hold_until = 0.0
        self._wave_retry = False
        self.snap_distance = 9
        self.snap_ms = 333
        # Default fade durations (seconds) from Settings > Duration; the last entered value is kept.
        # Длительности затухания по умолчанию (сек) из Настройки > Длительность; последнее введённое значение сохраняется.
        self.fade_default = {"in": 0.333, "out": 0.333}
        self.image_duration = IMAGE_DURATION     # seconds for a dropped / added picture
        self.text_duration = 3.0                 # seconds for a new text
        self.drop_mode = "asis"                  # order of dropped files
        self.fps_provider = None
        self.snap_quantum = 0.01
        self.snap_enabled = True        # «Snap −»: clip edges / cursor / «Магнит −»: края клипов / курсор
        self.snap_overlap = True        # «Snap +»: overlap for a transition / «Магнит +»: нахлёст под переход
        self.transition_overlap = 1.0
        self.project_width = 1920
        self.project_height = 1080
        self.history = []
        self.history_index = -1
        self._restoring = False
        self._action_depth = 0
        self.reset_history()

    def quantize(self, seconds):
        """Time on the project frame grid: cuts and joins always land on a frame boundary,
        not rounded to 0.01 s, which used to shift a cut by a frame.
        Время на сетке кадров проекта: разрезы и стыки всегда на границе кадра,
        а не на округлении до 0,01 с, которое сдвигало разрез на кадр."""
        fps = self.current_fps()
        return max(0.0, round(round(float(seconds) * fps) / fps, 6))

    def current_fps(self):
        try:
            return max(1.0, float(self.fps_provider())) if self.fps_provider else 30.0
        except (TypeError, ValueError):
            return 30.0

    @property
    def content_left(self):
        return self.TRACK_LABEL_WIDTH + self.LEFT_MARGIN

    def timeline_x(self, seconds):
        return self.content_left + seconds * self.pixels_per_second - self.horizontal_offset

    def x_to_time(self, x):
        return max(0.0, (x - self.content_left + self.horizontal_offset)
                   / self.pixels_per_second)

    def tracks_bottom(self):
        return min(self.height() - self.BOTTOM_BAR,
                   self.RULER_HEIGHT + len(self.tracks) * self.TRACK_HEIGHT
                   - self.vertical_offset)

    def sync_scrollbar(self):
        if self.horizontal_scrollbar is not None:
            max_end = 0.0
            for track in self.tracks:
                for clip in track.get("clips", []):
                    max_end = max(max_end, float(clip.get("start", 0))
                                  + float(clip.get("duration", 0)))
            # After the last clip a third of the visible timeline stays free (at least 60 px).
            # После последнего клипа остаётся свободной треть видимой шкалы (не менее 60 px).
            free = max(60, int((self.width() - self.content_left) / 3))
            content_width = int(self.content_left + max_end * self.pixels_per_second + free)
            bar = self.horizontal_scrollbar
            bar.blockSignals(True)
            bar.setPageStep(max(1, self.width()))
            bar.setSingleStep(max(10, int(self.pixels_per_second)))
            bar.setRange(0, max(0, content_width - self.width()))
            bar.setValue(min(self.horizontal_offset, bar.maximum()))
            self.horizontal_offset = bar.value()
            bar.blockSignals(False)
        if self.vertical_scrollbar is not None:
            viewport = max(1, self.height() - self.RULER_HEIGHT - self.BOTTOM_BAR)
            total = len(self.tracks) * self.TRACK_HEIGHT
            bar = self.vertical_scrollbar
            bar.blockSignals(True)
            bar.setPageStep(viewport)
            bar.setSingleStep(20)
            bar.setRange(0, max(0, total - viewport))
            bar.setValue(min(self.vertical_offset, bar.maximum()))
            self.vertical_offset = bar.value()
            bar.blockSignals(False)
        self.update()

    def set_horizontal_offset(self, value):
        self.horizontal_offset = max(0, int(value))
        self.update()

    def set_vertical_offset(self, value):
        self.vertical_offset = max(0, int(value))
        self.update()

    def resizeEvent(self, event):
        super().resizeEvent(event)
        self.sync_scrollbar()

    def track_at_y(self, y):
        if y < self.RULER_HEIGHT or y >= self.tracks_bottom():
            return None
        index = int((y - self.RULER_HEIGHT + self.vertical_offset) / self.TRACK_HEIGHT)
        return index if 0 <= index < len(self.tracks) else None

    def clip_rect(self, track_index, clip):
        return QRectF(self.timeline_x(clip["start"]),
                      self.RULER_HEIGHT + track_index * self.TRACK_HEIGHT + 5
                      - self.vertical_offset,
                      max(8, clip["duration"] * self.pixels_per_second),
                      self.TRACK_HEIGHT - 10)

    def track_up_rect(self, index):
        y = self.RULER_HEIGHT + index * self.TRACK_HEIGHT - self.vertical_offset
        return QRectF(self.TRACK_LABEL_WIDTH - 35, y + 3, 16, 13)

    def track_down_rect(self, index):
        y = self.RULER_HEIGHT + index * self.TRACK_HEIGHT - self.vertical_offset
        return QRectF(self.TRACK_LABEL_WIDTH - 17, y + 3, 16, 13)

    def track_flag_rect(self, index):
        y = self.RULER_HEIGHT + index * self.TRACK_HEIGHT - self.vertical_offset
        return QRectF(8, y + 22, 28, 20)

    def track_slider_rect(self, index):
        y = self.RULER_HEIGHT + index * self.TRACK_HEIGHT - self.vertical_offset
        return QRectF(42, y + 24, self.TRACK_LABEL_WIDTH - 50, 16)

    def video_add_rect(self):

            return QRectF(-1000, -1000, 0, 0)

    def audio_add_rect(self):

            return QRectF(-1000, -1000, 0, 0)

    # --- audio waveform ------------------------------------------------------
    # --- волна звука ------------------------------------------------------

    def waveform_for(self, path):
        """Peaks of the file's audio, or None while they are still being computed. / Пики звука файла или None, пока они ещё считаются."""
        if not path:
            return None
        key = os.path.abspath(path)
        if key in self.wave_cache:
            return self.wave_cache[key]
        remaining = self._wave_hold_until - time.monotonic()
        if remaining > 0:
            # Right after opening a project the GUI has priority: waveforms start a little later.
            # Сразу после открытия проекта приоритет у интерфейса: волны начинаются чуть позже.
            if not self._wave_retry:
                self._wave_retry = True
                QTimer.singleShot(int(remaining * 1000) + 50, self._wave_release)
            return None
        if key not in self._wave_pending and os.path.isfile(key):
            self._wave_pending.add(key)
            self._wave_pool.start(_WaveTask(key, self._wave_signals, self._wave_stop))
        return None

    def hold_background(self, seconds=2.0):
        self._wave_hold_until = time.monotonic() + seconds

    def _wave_release(self):
        self._wave_retry = False
        self.update()

    def _on_wave_ready(self, key, peaks):
        self._wave_pending.discard(key)
        self.wave_cache[key] = peaks or b""
        self.update()

    def shutdown_workers(self):
        self._wave_stop.set()
        self._wave_pool.clear()
        self._wave_pool.waitForDone(3000)

    def _draw_waveform(self, painter, clip, rect):
        peaks = self.waveform_for(clip.get("path", ""))
        if not peaks:
            return
        top, bottom = rect.top() + 15, rect.bottom() - 4
        half = (bottom - top) / 2.0
        if half < 3:
            return
        mid = (top + bottom) / 2.0
        pps = max(1.0, self.pixels_per_second)
        source_in = float(clip.get("source_in", 0.0))
        left = max(rect.left() + 4, float(self.content_left))
        right = min(rect.right() - 4, float(self.width()))
        step = 2.0
        x = left - ((left - rect.left()) % step)
        painter.setPen(QPen(QColor(255, 255, 255, 80), 1.4))
        total = len(peaks)
        while x < right:
            speed = clip_speed(clip)
            t0 = source_in + loop_local_time(clip, (x - rect.left()) / pps)
            first = int(t0 * WAVE_PEAKS_PER_SECOND)
            last = max(first + 1, int((t0 + step / pps * speed) * WAVE_PEAKS_PER_SECOND))
            if first >= total:
                x += step
                continue
            if first >= 0:
                level = max(peaks[first:last]) / 255.0
                h = max(0.6, level * half)
                painter.drawLine(QPointF(x, mid - h), QPointF(x, mid + h))
            x += step

    # --- range selection (Shift+drag) ---------------------------------
    # --- выделение диапазона (Shift+тяга) ---------------------------------

    def get_range(self):
        if self.range_start is None or self.range_end is None:
            return None
        a, b = sorted((float(self.range_start), float(self.range_end)))
        if b - a < 0.05:
            return None
        return (round(a, 3), round(b, 3))

    def clear_range(self):
        if self.range_start is not None or self.range_end is not None:
            self.range_start = None
            self.range_end = None
            self.range_changed.emit()
            self.update()

    # --- history ----------------------------------------------------------
    # --- история ----------------------------------------------------------

    def _snapshot(self):
        return json.dumps({"tracks": self.tracks, "playhead": self.playhead},
                          ensure_ascii=False, sort_keys=True)

    def begin_action(self):
        self._action_depth += 1

    def end_action(self):
        self._action_depth = max(0, self._action_depth - 1)
        self.commit_action()

    def commit_action(self):
        if self._restoring or self._action_depth:
            return
        state = self._snapshot()
        if 0 <= self.history_index < len(self.history) \
                and self.history[self.history_index] == state:
            return
        del self.history[self.history_index + 1:]
        self.history.append(state)
        if len(self.history) > 120:
            del self.history[0]
        self.history_index = len(self.history) - 1
        self.history_changed.emit()

    def reset_history(self):
        self.history = []
        self.history_index = -1
        self.commit_action()

    def can_undo(self):
        return self.history_index > 0

    def can_redo(self):
        return 0 <= self.history_index < len(self.history) - 1

    def _restore(self, state):
        data = json.loads(state)
        self._restoring = True
        self.tracks = data["tracks"]
        self.playhead = float(data.get("playhead", 0.0))
        self.selected = None
        self.selected_ids.clear()
        self.active_track = max(0, min(self.active_track, len(self.tracks) - 1))
        self.content_changed.emit()
        self.playhead_changed.emit(self.playhead)
        self.sync_scrollbar()
        self.update()
        self._restoring = False
        self.history_changed.emit()

    def undo(self):
        if self.can_undo():
            self.history_index -= 1
            self._restore(self.history[self.history_index])
            self.status_message.emit(tr("UNDONE"))

    def redo(self):
        if self.can_redo():
            self.history_index += 1
            self._restore(self.history[self.history_index])
            self.status_message.emit(tr("REDONE"))

    # --- cursor and joins -------------------------------------------------
    # --- курсор и склейки -------------------------------------------------

    def edit_points(self):
        points = {0.0}
        for track in self.tracks:
            for clip in track.get("clips", []):
                start, duration, end = clip_geometry(clip)
                points.add(round(start, 3))
                points.add(round(end, 3))
                auto_in, auto_out = clip_transition_durations(track, clip)
                fade_in = min(max(auto_in, float(clip.get("fade_in", 0.0))), duration)
                fade_out = min(max(auto_out, float(clip.get("fade_out", 0.0))), duration)
                if fade_in >= 0.01:
                    points.add(round(start + fade_in, 3))
                if fade_out >= 0.01:
                    points.add(round(end - fade_out, 3))
        return sorted(points)

    def snap_playhead(self, value):
        if not self.snap_enabled:
            return max(0.0, value)
        radius = self.snap_distance / self.pixels_per_second
        best, best_distance = value, radius
        for point in self.edit_points():
            distance = abs(point - value)
            if distance <= best_distance:
                best, best_distance = point, distance
        return max(0.0, best)

    def ensure_playhead_visible(self):
        x = self.timeline_x(self.playhead)
        if x < self.content_left + 16 or x > self.width() - 40:
            desired = (self.playhead * self.pixels_per_second
                       - (self.width() - self.content_left) * 0.35)
            self.horizontal_offset = max(0, int(desired))
            if self.horizontal_scrollbar is not None:
                self.horizontal_scrollbar.blockSignals(True)
                self.horizontal_scrollbar.setValue(self.horizontal_offset)
                self.horizontal_scrollbar.blockSignals(False)
            self.sync_scrollbar()

    def set_playhead(self, value, scroll=True, snap=False):
        value = self.snap_playhead(value) if snap else max(0.0, float(value))
        self.playhead = self.quantize(value)
        if scroll:
            self.ensure_playhead_visible()
        self.playhead_changed.emit(self.playhead)
        self.update()

    def goto_previous_cut(self):
        target = 0.0
        for point in self.edit_points():
            if point < self.playhead - 0.02:
                target = point
        self.set_playhead(target)
        self.status_message.emit(tr("PREV_CUT_AT").format(self.playhead))

    def goto_next_cut(self):
        for point in self.edit_points():
            if point > self.playhead + 0.02:
                self.set_playhead(point)
                self.status_message.emit(tr("NEXT_CUT_AT").format(self.playhead))
                return
        self.set_playhead(max(self.edit_points()))

    def goto_start(self):
        self.set_playhead(0.0)

    def goto_end(self):
        self.set_playhead(max(self.edit_points()))

    # --- tracks ----------------------------------------------------------
    # --- дорожки ----------------------------------------------------------

    def tracks_of_type(self, track_type):
        return [i for i, t in enumerate(self.tracks) if t["type"] == track_type]

    def _refresh_selection_index(self):
        if self.selected:
            ti, clip = self.find_clip(self.selected[1])
            self.selected = (ti, clip["id"]) if clip is not None else None

    def move_track(self, source, target):
        if not (0 <= source < len(self.tracks)):
            return False
        target = max(0, min(int(target), len(self.tracks) - 1))
        if target == source:
            return False
        track = self.tracks.pop(source)
        self.tracks.insert(target, track)
        self.active_track = target
        self._refresh_selection_index()
        self.content_changed.emit()
        self.commit_action()
        self.sync_scrollbar()
        self.update()
        self.status_message.emit(tr("TRACK_MOVED_MSG").format(track["name"], target + 1))
        return True

    def move_active_track(self, delta):
        return self.move_track(self.active_track, self.active_track + delta)

    def add_track(self, track_type):
        if track_type not in ("video", "audio"):
            return
        number = 1 + sum(1 for t in self.tracks if t["type"] == track_type)
        # A new video track goes to the very top (top layer), an audio track goes to the bottom.
        # Новая видеодорожка встаёт самой верхней (верхний слой), звуковая — внизу.
        insert_at = 0 if track_type == "video" else len(self.tracks)
        self.tracks.insert(insert_at, new_track(track_type, number))
        self.active_track = insert_at
        self._refresh_selection_index()
        if track_type == "video":
            self.vertical_offset = 0
        self.content_changed.emit()
        self.commit_action()
        self.sync_scrollbar()
        self.update()

    def remove_active_track(self):
        if not (0 <= self.active_track < len(self.tracks)):
            return False
        track = self.tracks[self.active_track]
        if sum(1 for t in self.tracks if t["type"] == track["type"]) <= 1:
            return False
        del self.tracks[self.active_track]
        self.selected = None
        self.selected_ids.clear()
        self.active_track = min(self.active_track, len(self.tracks) - 1)
        self.content_changed.emit()
        self.commit_action()
        self.sync_scrollbar()
        self.update()
        return True

    def rename_active_track(self, name):
        if 0 <= self.active_track < len(self.tracks) and name.strip():
            self.tracks[self.active_track]["name"] = name.strip()[:32]
            self.content_changed.emit()
            self.commit_action()
            self.update()

    def toggle_active_track_flag(self):
        if not (0 <= self.active_track < len(self.tracks)):
            return
        track = self.tracks[self.active_track]
        if track["type"] == "video":
            track["visible"] = not track.get("visible", True)
        else:
            track["muted"] = not track.get("muted", False)
        self.content_changed.emit()
        self.commit_action()
        self.update()

    def set_project_size(self, width, height):
        self.project_width = max(1, int(width))
        self.project_height = max(1, int(height))

    def resolve_track(self, expected, track_index=None):
        if (track_index is not None and 0 <= track_index < len(self.tracks)
                and self.tracks[track_index]["type"] == expected):
            return track_index
        if (track_index is None and 0 <= self.active_track < len(self.tracks)
                and self.tracks[self.active_track]["type"] == expected):
            return self.active_track
        candidates = self.tracks_of_type(expected)
        if candidates:
            return candidates[-1]
        self.add_track(expected)
        return self.active_track

    def nearest_audio_track(self, video_index, start, duration):
        """Audio track for the sound of a video dropped on `video_index`: as close as possible below it
        (adjacent when possible), preferring a track that is free for that time span.
        Звуковая дорожка для звука видео: как можно ближе под видеодорожкой (по возможности соседняя),
        свободная на этот отрезок времени предпочтительнее."""
        audio = self.tracks_of_type("audio")
        if not audio:
            return self.resolve_track("audio", None)
        audio.sort(key=lambda i: (abs(i - video_index), i))
        end = float(start) + float(duration)
        for index in audio:
            if all(c["start"] + c["duration"] <= start + 1e-6 or c["start"] >= end - 1e-6
                   for c in self.tracks[index].get("clips", [])):
                return index
        return audio[0]

    def add_media(self, path, track_index=None, start=None, make_pair=True):
        if not os.path.isfile(path):
            return
        self.begin_action()
        kind = media_type(path)
        if start is None:
            start = self.playhead
        target = self.resolve_track("audio" if kind == "audio" else "video", track_index)
        duration = self.image_duration if kind == "image" else get_duration(path)
        size = (0, 0)
        if kind in ("video", "image"):
            from core.media import get_display_size
            size = get_display_size(path)
        clip = {"id": str(uuid.uuid4()), "path": os.path.abspath(path),
                "name": os.path.basename(path), "start": float(start),
                "duration": duration, "source_in": 0.0,
                "source_duration": 86400.0 if kind == "image" else duration,
                "kind": kind, "link_id": str(uuid.uuid4()), "linked": True, "level": 1.0,
                "place": default_place(kind, size[0], size[1],
                                       self.project_width, self.project_height),
                "color_correction": {"brightness": 0.0, "contrast": 1.0,
                                     "saturation": 1.0}}
        self.tracks[target]["clips"].append(clip)
        if kind == "video" and make_pair and has_audio_stream(path):
            audio_track = self.nearest_audio_track(target, clip["start"], clip["duration"])
            partner = dict(clip)
            partner["id"] = str(uuid.uuid4())
            partner["kind"] = "audio"
            partner["name"] = clip["name"] + " ♪"
            self.tracks[audio_track]["clips"].append(partner)
        self.active_track = target
        self.selected = (target, clip["id"])
        self.selected_ids = {clip["id"]}
        self.content_changed.emit()
        self.sync_scrollbar()
        self.update()
        self.end_action()

    # --- selection and links ----------------------------------------------
    # --- выделение и связки ----------------------------------------------

    def find_clip(self, clip_id):
        for track_index, track in enumerate(self.tracks):
            for clip in track["clips"]:
                if clip["id"] == clip_id:
                    return track_index, clip
        return None, None

    def selected_clip(self):
        if not self.selected:
            return None, None
        return self.find_clip(self.selected[1])

    def track_of(self, clip):
        for i, track in enumerate(self.tracks):
            if clip in track["clips"]:
                return i
        return None

    def multi_selected(self, clip):
        """True when `clip` belongs to a selection of several independent objects (a group).
        There only moving is possible: no volume / opacity change.
        True, если клип входит в выделение из нескольких независимых объектов (группа): только перемещение."""
        chosen = {c.get("link_id", c["id"]) for _, c in self.selected_clips()}
        return len(chosen) > 1 and clip.get("link_id", clip["id"]) in chosen

    def selected_clips(self):
        ids = set(self.selected_ids)
        if self.selected:
            ids.add(self.selected[1])
        result, seen = [], set()
        for ti, track in enumerate(self.tracks):
            for clip in track.get("clips", []):
                if clip["id"] in ids and clip["id"] not in seen:
                    result.append((ti, clip))
                    seen.add(clip["id"])
        for ti, clip in list(result):
            for tj, other in link_group(self.tracks, clip, only_linked=True):
                if other["id"] not in seen:
                    result.append((tj, other))
                    seen.add(other["id"])
        return result

    @staticmethod
    def edge_zone(rect):
        """Width of the trim zone at each clip edge. Small clips (zoomed out) get none: they are only moved.
        Ширина зоны подрезки у края клипа. У маленьких клипов (при отдалении) её нет: они только двигаются."""
        width = rect.width()
        if width < 24:
            return -1.0
        return min(8.0, width / 4.0)

    def clip_at(self, x, y):
        """(track index, fragment) under the point, or (None, None). / (индекс дорожки, фрагмент) под точкой или (None, None)."""
        track_index = self.track_at_y(y)
        if track_index is None or x < self.content_left:
            return None, None
        for clip in reversed(self.tracks[track_index]["clips"]):
            if self.clip_rect(track_index, clip).contains(QPointF(x, y)):
                return track_index, clip
        return None, None

    def selection_id_set(self):
        """All selected fragments together with those linked by video/audio. / Все выделенные фрагменты вместе со связанными по видео/звуку."""
        return {c["id"] for _, c in self.selected_clips()}

    def apply_selection(self, ids, primary_id=None):
        self.selected_ids = set(ids)
        target = primary_id if primary_id in self.selected_ids else None
        if target is None and self.selected and self.selected[1] in self.selected_ids:
            target = self.selected[1]
        if target is None:
            for track in self.tracks:
                for c in track["clips"]:
                    if c["id"] in self.selected_ids:
                        target = c["id"]
                        break
                if target is not None:
                    break
        if target is None:
            self.selected = None
        else:
            ti, _ = self.find_clip(target)
            self.selected = (ti, target) if ti is not None else None

    def toggle_clip_selection(self, clip):
        current = self.selection_id_set()
        group_ids = {c["id"] for _, c in link_group(self.tracks, clip, only_linked=True)}
        if clip["id"] in current:
            new_ids = current - group_ids
            self.apply_selection(new_ids)
        else:
            self.apply_selection(current | group_ids, clip["id"])

    def select_all(self):
        ids = {c["id"] for track in self.tracks for c in track["clips"]}
        if not ids:
            return
        self.apply_selection(ids)
        self.status_message.emit(tr("SELECTED_N").format(len(ids)))
        self.update()

    def unlink_selected(self):
        group = self.selected_clips()
        if not group:
            return
        for _, clip in group:
            clip["linked"] = False
        self.content_changed.emit()
        self.commit_action()
        self.update()
        self.status_message.emit(tr("UNLINKED_MSG"))

    def distribute_candidates(self):
        """The selected pictures on one track, if the "Distribute evenly" action applies (two or more pictures, nothing else
        selected, none of them linked with other clips), otherwise an empty list.
        Выбранные картинки на одной дорожке, если применимо «Распределить равномерно» (две и больше картинок, ничего
        другого не выбрано, ни одна не связана с другими клипами), иначе пустой список."""
        ids = set(self.selected_ids)
        if self.selected:
            ids.add(self.selected[1])
        picked = [(ti, c) for ti, track in enumerate(self.tracks)
                  for c in track.get("clips", []) if c["id"] in ids]
        if len(picked) < 2 or any(c.get("kind") != "image" for _, c in picked):
            return []
        if len({ti for ti, _ in picked}) != 1:
            return []
        for _, clip in picked:
            if len(link_group(self.tracks, clip, only_linked=True)) > 1:
                return []
        return [c for _, c in picked]

    def distribute_selected(self):
        """Even durations for the selected pictures, optionally with the default transition between them.
        Равная длительность выбранных картинок, по желанию с переходом по умолчанию между ними."""
        clips = self.distribute_candidates()
        if len(clips) < 2:
            return
        box = QMessageBox(self)
        box.setIcon(QMessageBox.Question)
        box.setWindowTitle(tr("DISTRIBUTE_EVENLY"))
        box.setText(tr("DISTRIBUTE_TRANSITION_ASK"))
        yes_button = box.addButton(tr("YES"), QMessageBox.YesRole)
        box.addButton(tr("NO"), QMessageBox.NoRole)
        box.setDefaultButton(yes_button)
        box.exec()
        overlap = self.snap_ms / 1000.0 if box.clickedButton() is yes_button else 0.0
        distribute_evenly(clips, overlap)
        self.content_changed.emit()
        self.commit_action()
        self.update()
        self.status_message.emit(tr("DISTRIBUTED_MSG").format(len(clips)))

    def link_selected(self):
        ids = set(self.selected_ids)
        if self.selected:
            ids.add(self.selected[1])
        picked = [(ti, c) for ti, track in enumerate(self.tracks)
                  for c in track.get("clips", []) if c["id"] in ids]
        if len(picked) >= 2:
            lid = str(uuid.uuid4())
            for _, clip in picked:
                clip["link_id"] = lid
                clip["linked"] = True
        else:
            group = self.selected_clips()
            if not group:
                return
            lid = group[0][1].get("link_id") or str(uuid.uuid4())
            for _, clip in link_group(self.tracks, group[0][1]):
                clip["link_id"] = lid
                clip["linked"] = True
        self.content_changed.emit()
        self.commit_action()
        self.update()
        self.status_message.emit(tr("LINKED_MSG"))

    def relocate_group(self, grabbed, source_track, target_track):
        source_type = self.tracks[source_track]["type"]
        if self.tracks[target_track]["type"] != source_type:
            return
        type_list = self.tracks_of_type(source_type)
        shift = type_list.index(target_track) - type_list.index(source_track)
        group = self.drag_group or [(source_track, grabbed, {})]
        moves = []
        for ti, member, saved in group:
            if self.tracks[ti]["type"] != source_type:
                # The linked partner of the other kind (audio of a video and vice versa) keeps its
                # own track; only the time moves together. / Связанный клип другого вида (звук видео и
                # наоборот) остаётся на своей дорожке; вместе двигается только время.
                moves.append((ti, ti, member, saved))
                continue
            own_list = self.tracks_of_type(self.tracks[ti]["type"])
            if ti not in own_list:
                continue
            pos = max(0, min(own_list.index(ti) + shift, len(own_list) - 1))
            moves.append((ti, own_list[pos], member, saved))
        for ti, di, member, _ in moves:
            if ti != di and member in self.tracks[ti]["clips"]:
                self.tracks[ti]["clips"].remove(member)
        for ti, di, member, _ in moves:
            if ti != di:
                self.tracks[di]["clips"].append(member)
        self.drag_group = [(di, member, saved) for _, di, member, saved in moves]
        self.active_track = target_track
        self.selected = (target_track, grabbed["id"])
        self.status_message.emit(tr("MOVED_TO_TRACK_MSG").format(self.tracks[target_track]["name"]))

    # --- snap -----------------------------------------------------------
    # --- магнит -----------------------------------------------------------

    def snap_time(self, value, exclude_id=None, moving_clip=None, mode="move"):
        if not (self.snap_enabled or self.snap_overlap) or moving_clip is None:
            return self.quantize(value)
        group_ids = {c["id"] for _, c in link_group(self.tracks, moving_clip, True)}
        group_ids |= {member["id"] for _, member, _ in self.drag_group}
        if exclude_id:
            group_ids.add(exclude_id)
        track_index = self.track_of(moving_clip)
        if track_index is None:
            return max(0.0, value)
        duration = float(moving_clip.get("duration", 0.0))
        pps = max(1.0, self.pixels_per_second)
        if mode == "move" and len(self.drag_group) > 1 and self.drag_original:
            return self._snap_group(value, group_ids)
        # Snapping uses only the value chosen by the user (Settings -> Magnetic snapping):
        # the overlap target equals snap_ms, the capture zone is about a third of it
        # (never smaller than snap_distance pixels). The nearest candidate wins.
        # Магнит использует только выбранное пользователем значение: целевой нахлёст = snap_ms,
        # зона захвата — около трети от него (не меньше snap_distance пикселей).
        # Побеждает ближайший кандидат.
        target = max(self.snap_ms, 1) / 1000.0
        edge_radius = overlap_radius = max(self.snap_distance / pps, target * 0.3)
        edges, overlaps = [0.0], []
        for other in self.tracks[track_index].get("clips", []):
            if other["id"] in group_ids:
                continue
            o_start, o_duration, o_end = clip_geometry(other)
            ov = min(target, duration * 0.9, o_duration * 0.9)
            if mode == "move":
                edges += [o_end, o_start - duration]
                overlaps += [o_end - ov, o_start - duration + ov]
            elif mode == "trim_left":
                edges += [o_start, o_end]
                overlaps += [o_end - ov]
            else:
                edges += [o_start, o_end]
                overlaps += [o_start + ov]
        # Edges of fragments on other tracks: a clip easily "sticks" to them.
        # Края фрагментов на других дорожках: клип легко «прилипает» к ним.
        for other_index, other_track in enumerate(self.tracks):
            if other_index == track_index:
                continue
            for other in other_track.get("clips", []):
                if other["id"] in group_ids:
                    continue
                o_start, _, o_end = clip_geometry(other)
                if mode == "move":
                    edges += [o_start, o_end, o_start - duration, o_end - duration]
                else:
                    edges += [o_start, o_end]
        if not self.snap_enabled:
            edges = []
        if not self.snap_overlap:
            overlaps = []
        best, best_distance = None, None
        for candidates, radius in ((edges, edge_radius), (overlaps, overlap_radius)):
            for candidate in candidates:
                distance = abs(candidate - value)
                if distance <= radius and (best_distance is None or distance < best_distance):
                    best, best_distance = candidate, distance
        result = value if best is None else best
        return self.quantize(result)

    def _snap_group(self, value, group_ids):
        """Magnet for a selected group: the whole group counts as one object whose left/right edge snaps to the
        edges of the clips outside the group. `value` is the proposed start of the clip under the mouse.
        Магнит для выделенной группы: вся группа — один объект, чьи левый/правый край липнут к краям клипов вне группы."""
        base = float(self.drag_original["start"])
        left_off = min(s["start"] for _, _, s in self.drag_group) - base
        right_off = max(s["start"] + s["duration"] for _, _, s in self.drag_group) - base
        span = right_off - left_off
        pps = max(1.0, self.pixels_per_second)
        target = max(self.snap_ms, 1) / 1000.0
        radius = max(self.snap_distance / pps, target * 0.3)
        edges, overlaps = [-left_off], []     # group start at 0
        for track in self.tracks:
            for other in track.get("clips", []):
                if other["id"] in group_ids:
                    continue
                o_start, o_duration, o_end = clip_geometry(other)
                ov = min(target, span * 0.9, o_duration * 0.9)
                edges += [o_start - left_off, o_end - left_off,
                          o_start - right_off, o_end - right_off]
                overlaps += [o_end - ov - left_off, o_start + ov - right_off]
        if not self.snap_enabled:
            edges = []
        if not self.snap_overlap:
            overlaps = []
        best, best_distance = None, None
        for candidates in (edges, overlaps):
            for candidate in candidates:
                distance = abs(candidate - value)
                if distance <= radius and (best_distance is None or distance < best_distance):
                    best, best_distance = candidate, distance
        return self.quantize(value if best is None else best)

    # --- level and fade handles ----------------------------------------
    # --- уровень и ручки затуханий ----------------------------------------

    def clip_level_band(self, track_index, clip):
        return self.clip_rect(track_index, clip).adjusted(8, 17, -8, -7)

    def clip_level_y(self, track_index, clip):
        band = self.clip_level_band(track_index, clip)
        return band.bottom() - clip_level(clip) * band.height()

    def clip_level_label(self, clip):
        return "{}: {}%".format(
            tr("LEVEL_VOLUME") if clip.get("kind") == "audio" else tr("LEVEL_OPACITY"),
            int(round(clip_level(clip) * 100)))

    def fade_handles(self, track_index, clip):
        track = self.tracks[track_index]
        rect = self.clip_rect(track_index, clip)
        _, duration, _ = clip_geometry(clip)
        auto_in, auto_out = clip_transition_durations(track, clip)
        manual_in = float(clip.get("fade_in", 0.0))
        manual_out = float(clip.get("fade_out", 0.0))
        fade_in = min(max(auto_in, manual_in), duration)
        fade_out = min(max(auto_out, manual_out), duration)
        size = 10.0
        xin = max(rect.left(), min(rect.left() + fade_in * self.pixels_per_second,
                                   rect.right() - size))
        xout = max(rect.left() + size,
                   min(rect.right() - fade_out * self.pixels_per_second, rect.right()))
        # The triangles sit inside the top corners of the marker: the top edge
        # coincides with the clip top, the side edge with the duration-change point.
        # Треугольники стоят внутри верхних углов маркера: верхняя грань
        # совпадает с верхом клипа, боковая — с точкой изменения длительности.
        return {"in": QRectF(xin, rect.top(), size, size),
                "out": QRectF(xout - size, rect.top(), size, size),
                "in_auto": auto_in >= 0.01 and auto_in >= manual_in,
                "out_auto": auto_out >= 0.01 and auto_out >= manual_out,
                "in_value": fade_in, "out_value": fade_out}

    def remember_fade(self, kind, value):
        """Keeps the entered fade duration as the new default (saved in settings.ini).
        Сохраняет введённую длительность как новое значение по умолчанию (settings.ini)."""
        self.fade_default[kind] = float(value)
        if hasattr(self.window(), "set_fade_default"):
            self.window().set_fade_default(kind, float(value))

    def snap_fade_value(self, value, duration, kind="in"):
        value = max(0.0, min(float(value), float(duration)))
        pps = max(1.0, self.pixels_per_second)
        pixels = value * pps
        if pixels < 2.0:
            return 0.0
        limit = float(duration) * 0.8
        if 1.0 <= limit and abs(pixels - pps) <= 6.0:
            return 1.0
        # The magnet values from Settings > Duration come first: the default fade length and the magnet time.
        # Сначала значения магнита из Настройки > Длительность: длительность затухания по умолчанию и время магнита.
        for anchor in (self.fade_default.get(kind, 0.333), self.snap_ms / 1000.0):
            if 0.02 <= anchor <= float(duration) and abs(value - anchor) * pps <= 6.0:
                return anchor
        for anchor in (0.25, 0.5, 2.0, 5.0, 10.0):
            if anchor <= limit and abs(value - anchor) * pps <= 4.0:
                return anchor
        return round(value / 0.01) * 0.01

    def fade_text(self, value):
        return format_duration(value, self.current_fps())

    def ask_duration(self, title, seconds, low=0.05, high=60.0):
        """Duration is entered in project frames; returns seconds or None. / Длительность вводится в кадрах проекта; возвращает секунды или None."""
        fps = self.current_fps()
        frames, accepted = QInputDialog.getInt(
            self, title, tr("DURATION_FRAMES"),
            max(1, int(round(float(seconds) * fps))),
            max(1, int(round(low * fps))), int(high * fps), 1)
        return frames / fps if accepted else None

    def snap_level(self, value):
        value = max(0.0, min(1.0, float(value)))
        for anchor, radius in ((1.0, 0.03), (0.0, 0.03), (0.5, 0.02)):
            if abs(value - anchor) <= radius:
                return anchor
        return round(value, 2)

    def fade_zones(self, track_index, clip):
        track = self.tracks[track_index]
        auto_in, auto_out = clip_transition_durations(track, clip)
        _, duration, _ = clip_geometry(clip)
        rect = self.clip_rect(track_index, clip)
        zones = []
        for kind, auto, manual in (("in", auto_in, float(clip.get("fade_in", 0.0))),
                                   ("out", auto_out, float(clip.get("fade_out", 0.0)))):
            length = min(max(auto, manual), duration)
            if length < 0.01:
                continue
            width = min(max(4.0, length * self.pixels_per_second), rect.width())
            left = rect.left() if kind == "in" else rect.right() - width
            zones.append({"kind": kind,
                          "rect": QRectF(left, rect.top(), width, rect.height()),
                          "duration": length,
                          "auto": auto >= 0.01 and auto >= manual})
        return zones

    def fade_zone_at(self, x, y):
        track_index = self.track_at_y(y)
        if track_index is None or x < self.content_left:
            return None
        for clip in reversed(self.tracks[track_index].get("clips", [])):
            if not self.clip_rect(track_index, clip).contains(QPointF(x, y)):
                continue
            for zone in self.fade_zones(track_index, clip):
                if zone["rect"].contains(QPointF(x, y)):
                    return track_index, clip, zone
            return None
        return None

    def apply_transition(self, track_index, clip, kind, new_overlap):
        track = self.tracks[track_index]
        start, duration, end = clip_geometry(clip)
        partner, moved, delta = None, None, 0.0
        if kind == "in":
            for other in track["clips"]:
                if other["id"] == clip["id"]:
                    continue
                o_start, _, o_end = clip_geometry(other)
                if o_start < start < o_end:
                    if partner is None or o_end > clip_geometry(partner)[2]:
                        partner = other
            if partner is None:
                return
            limit = min(duration, clip_geometry(partner)[1]) * 0.9
            delta = (clip_geometry(partner)[2] - max(0.0, min(new_overlap, limit))) - start
            moved = clip
        else:
            for other in track["clips"]:
                if other["id"] == clip["id"]:
                    continue
                o_start, _, _ = clip_geometry(other)
                if start < o_start < end:
                    if partner is None or o_start < clip_geometry(partner)[0]:
                        partner = other
            if partner is None:
                return
            limit = min(duration, clip_geometry(partner)[1]) * 0.9
            delta = (end - max(0.0, min(new_overlap, limit))) - clip_geometry(partner)[0]
            moved = partner
        for _, member in link_group(self.tracks, moved, only_linked=True):
            member["start"] = max(0.0, float(member["start"]) + delta)
        self.content_changed.emit()
        self.update()

    def edit_fade_duration(self, track_index, clip, zone):
        value = self.ask_duration(
            tr("TRANSITION_ZONE") if zone["auto"] else
            (tr("FADE_IN") if zone["kind"] == "in" else tr("FADE_OUT")),
            float(zone["duration"]))
        if value is None:
            return
        if not zone["auto"]:
            self.remember_fade(zone["kind"], value)
        if zone["auto"]:
            self.apply_transition(track_index, clip, zone["kind"], value)
        else:
            key = "fade_in" if zone["kind"] == "in" else "fade_out"
            clip[key] = min(value, float(clip.get("duration", value)))
            self.content_changed.emit()
            self.update()
        self.commit_action()

    def incoming_clip(self, track_index, clip, zone):
        """The clip that stores the transition effect: the one sliding in on top. / Клип, у которого хранится эффект перехода: тот, что въезжает поверх."""
        if zone["kind"] == "in":
            return clip
        key = clip_order_key(clip)
        start, _, end = clip_geometry(clip)
        best = None
        for other in self.tracks[track_index].get("clips", []):
            if other is clip or other["id"] == clip["id"]:
                continue
            o_start, _, o_end = clip_geometry(other)
            if min(end, o_end) - max(start, o_start) >= 0.01 and clip_order_key(other) > key:
                if best is None or clip_order_key(other) < clip_order_key(best):
                    best = other
        return best

    def remove_fade(self, track_index, clip, zone):
        if zone["auto"]:
            self.apply_transition(track_index, clip, zone["kind"], 0.0)
        else:
            clip.pop("fade_in" if zone["kind"] == "in" else "fade_out", None)
            self.content_changed.emit()
            self.update()
        self.commit_action()

    # --- editing -----------------------------------------------------------
    # --- монтаж -----------------------------------------------------------

    def split_selected(self):
        at = self.quantize(self.playhead)
        frame = 1.0 / self.current_fps()

        def inside(c):
            return c["start"] + frame * 0.5 < at < c["start"] + c["duration"] - frame * 0.5

        group = [(ti, c) for ti, c in self.selected_clips() if inside(c)]
        if not group:
            # No selected clip under the cursor (e.g. after the previous cut the
            # cursor was moved with the arrows): cut the clip under the cursor on the active track.
            # Выделенного клипа под курсором нет (например, после прошлого разреза
            # курсор сдвинули стрелками): режем клип под курсором на активной дорожке.
            order = [self.active_track] + [i for i in range(len(self.tracks))
                                           if i != self.active_track]
            for ti in order:
                if ti is None or not (0 <= ti < len(self.tracks)):
                    continue
                hit = next((c for c in self.tracks[ti].get("clips", []) if inside(c)), None)
                if hit is not None:
                    group = [(i, c) for i, c in link_group(self.tracks, hit, True)
                             if inside(c)]
                    break
        if not group:
            return
        # Video with audio: each half stays a video+audio pair (the second one
        # with a new link). Single audio or image: the halves are not linked.
        # Видео со звуком: каждая половина остаётся парой видео+звук (вторая —
        # с новой связью). Одиночный звук или картинка: половины не связаны.
        paired = sum(1 for _, c in group if not is_still(c)) > 1
        new_link = str(uuid.uuid4()) if paired else None
        new_ids, last = set(), None
        for ti, member in group:
            first = at - member["start"]
            left_in, right_out = split_fades(member, first)
            if is_still(member):
                # Image/text after cutting are independent fragments.
                # Картинка/текст после нарезки — самостоятельные фрагменты.
                link_id, linked = str(uuid.uuid4()), False
            else:
                if paired:
                    link_id = new_link
                    linked = member.get("linked", True)
                else:
                    link_id, linked = str(uuid.uuid4()), False
            second = {"id": str(uuid.uuid4()), "path": member.get("path", ""),
                      "name": member["name"], "start": at,
                      "duration": member["duration"] - first,
                      "source_in": member["source_in"] + first * clip_speed(member),
                      "source_duration": member.get(
                          "source_duration", member["source_in"] + member["duration"]),
                      "kind": member["kind"],
                      "link_id": link_id, "linked": linked}
            for key, value in member.items():
                if key not in second and key not in ("fade_in", "fade_out"):
                    second[key] = dict(value) if isinstance(value, dict) else value
            member["duration"] = first
            if is_still(member) or not paired:
                member["linked"] = False
            member.pop("fade_out", None)
            if left_in >= 0.01:
                member["fade_in"] = left_in
            else:
                member.pop("fade_in", None)
            if right_out >= 0.01:
                second["fade_out"] = right_out
            self.tracks[ti]["clips"].append(second)
            new_ids.add(second["id"])
            last = (ti, second["id"])
        self.selected = last
        self.selected_ids = new_ids
        self.content_changed.emit()
        self.commit_action()
        self.update()

    def delete_selected(self):
        group = self.selected_clips()
        if not group:
            return
        ids = {c["id"] for _, c in group}
        for track in self.tracks:
            track["clips"] = [c for c in track["clips"] if c["id"] not in ids]
        self.selected = None
        self.selected_ids.clear()
        self.content_changed.emit()
        self.commit_action()
        self.sync_scrollbar()
        self.update()

    def copy_selected(self):
        group = self.selected_clips()
        if group:
            self.clip_clipboard = [json.loads(json.dumps(c)) for _, c in group]

    def paste_clip(self):
        if not self.clip_clipboard:
            return
        originals = self.clip_clipboard
        base = min(float(c.get("start", 0.0)) for c in originals)
        new_link = str(uuid.uuid4()) if len(originals) > 1 else None
        ids, last = set(), None
        for original in originals:
            clip = json.loads(json.dumps(original))
            clip["id"] = str(uuid.uuid4())
            clip["start"] = self.playhead + (float(original.get("start", 0.0)) - base)
            if is_still(clip):
                clip["link_id"] = str(uuid.uuid4())
                clip["linked"] = False
            elif new_link:
                clip["link_id"] = new_link
            ti = self.resolve_track("audio" if clip.get("kind") == "audio" else "video")
            self.tracks[ti]["clips"].append(clip)
            ids.add(clip["id"])
            last = (ti, clip["id"])
        self.selected = last
        self.selected_ids = ids
        self.content_changed.emit()
        self.commit_action()
        self.sync_scrollbar()
        self.update()

    # --- context menu -------------------------------------------------
    # --- контекстное меню -------------------------------------------------

    def contextMenuEvent(self, event):
        x, y = event.pos().x(), event.pos().y()
        zone_hit = self.fade_zone_at(x, y)
        if zone_hit is not None:
            ti, clip, zone = zone_hit
            self.active_track = ti
            self.selected = (ti, clip["id"])
            self.selected_ids = {clip["id"]}
            menu = QMenu(self)
            title = (tr("TRANSITION_ZONE") if zone["auto"] else
                     (tr("FADE_IN") if zone["kind"] == "in" else tr("FADE_OUT")))
            if zone["auto"]:
                shown = self.incoming_clip(ti, clip, zone)
                if shown is not None:
                    title = tr(TRANSITION_LABEL_KEYS[clip_transition_kind(shown)])
            header = menu.addAction("{} — {}".format(title, self.fade_text(zone["duration"])))
            header.setEnabled(False)
            menu.addSeparator()
            duration_action = menu.addAction(tr("DURATION"))
            effect_actions = {}
            incoming = self.incoming_clip(ti, clip, zone) if zone["auto"] else None
            if incoming is not None:
                effect_menu = menu.addMenu(tr("TRANSITION_EFFECT"))
                current = clip_transition_kind(incoming)
                for kind in TRANSITIONS:
                    action = effect_menu.addAction(tr(TRANSITION_LABEL_KEYS[kind]))
                    action.setCheckable(True)
                    action.setChecked(kind == current)
                    effect_actions[action] = kind
            chosen = menu.exec(event.globalPos())
            if chosen == duration_action:
                self.edit_fade_duration(ti, clip, zone)
            elif chosen in effect_actions:
                incoming["transition"] = effect_actions[chosen]
                self.content_changed.emit()
                self.commit_action()
            self.update()
            return

        track_index = self.track_at_y(y)
        # Two separate menus: track headers (left) and the lanes themselves (right).
        # Два отдельных меню: заголовки дорожек (слева) и сами дорожки (справа).
        in_header = x < self.TRACK_LABEL_WIDTH and y >= self.RULER_HEIGHT
        on_lane = track_index is not None and x >= self.content_left
        if not in_header and not on_lane and self.get_range() is None:
            return
        menu = QMenu(self)
        track_actions, clip_actions = {}, {}
        remove_actions = {}
        clip_hit = None
        transition_action = magnet_action = range_action = None

        if (track_index is not None and x >= self.content_left
                and y < self.height() - self.BOTTOM_BAR):
            for clip in reversed(self.tracks[track_index].get("clips", [])):
                if self.clip_rect(track_index, clip).contains(QPointF(x, y)):
                    clip_hit = clip
                    self.active_track = track_index
                    if clip["id"] not in self.selection_id_set():
                        self.selected_ids = {clip["id"]}
                    self.selected = (track_index, clip["id"])
                    break

        speed_action = shake_action = wave_action = None
        add_video = add_audio = add_text_action = None
        if clip_hit is None and on_lane:
            add_text_action = menu.addAction(tr("ADD_TEXT_HERE"))
            menu.addSeparator()
            transition_action = menu.addAction(tr("TRANSITION_DEFAULT"))
            magnet_action = menu.addAction(
                "{}: {}".format(tr("MAGNET"),
                                tr("ON") if (self.snap_enabled or self.snap_overlap)
                                else tr("OFF")))

        if self.get_range() is not None and not in_header:
            range_action = menu.addAction(tr("RENDER_RANGE"))
            menu.addSeparator()

        if in_header and track_index is not None:
            self.active_track = track_index
            track = self.tracks[track_index]
            track_actions[menu.addAction(tr("RENAME_TRACK"))] = "rename"
            up = menu.addAction(tr("TRACK_UP") + " ↑")
            up.setEnabled(track_index > 0)
            track_actions[up] = "up"
            down = menu.addAction(tr("TRACK_DOWN") + " ↓")
            down.setEnabled(track_index < len(self.tracks) - 1)
            track_actions[down] = "down"
            track_actions[menu.addAction(tr("REMOVE_TRACK"))] = "remove"
            if track["type"] == "video":
                track_actions[menu.addAction(tr("SHOW_HIDE_TRACK"))] = "flag"
                track_actions[menu.addAction(tr("TRACK_OPACITY"))] = "opacity"
            else:
                track_actions[menu.addAction(tr("TRACK_SOUND_TOGGLE"))] = "flag"
                track_actions[menu.addAction(tr("TRACK_VOLUME"))] = "volume"
        if in_header:
            # Adding tracks belongs to the header menu (also in the empty area below the tracks).
            # Добавление дорожек относится к меню заголовков (в т.ч. в пустой области под дорожками).
            if track_index is not None:
                menu.addSeparator()
            add_video = menu.addAction(tr("ADD_VIDEO_TRACK"))
            add_audio = menu.addAction(tr("ADD_AUDIO_TRACK"))

        fade_in_action = fade_out_action = None
        if clip_hit is not None:
            menu.addSeparator()
            clip_actions[menu.addAction(tr("SPLIT") + " (S)")] = "split"
            clip_actions[menu.addAction(tr("COPY"))] = "copy"
            clip_actions[menu.addAction(tr("PASTE"))] = "paste"
            clip_actions[menu.addAction(tr("DELETE"))] = "delete"
            menu.addSeparator()
            kind = clip_hit.get("kind")
            if kind == "text":
                text_menu = menu.addMenu(tr("TEXT_MENU"))
                clip_actions[text_menu.addAction(tr("TEXT_EDIT"))] = "edittext"
                clip_actions[text_menu.addAction(tr("TEXT_COPY_PROPS"))] = "text_copy"
                paste_text = text_menu.addAction(tr("TEXT_PASTE_PROPS"))
                paste_text.setEnabled(bool(getattr(self, "text_style_clipboard", None)))
                clip_actions[paste_text] = "text_paste"
            if kind in ("video", "image", "text"):
                crop_menu = menu.addMenu(tr("CROP_MENU"))
                clip_actions[crop_menu.addAction(tr("CROP_EDIT"))] = "pancrop"
                clip_actions[crop_menu.addAction(tr("CROP_COPY"))] = "crop_copy"
                paste_place = crop_menu.addAction(tr("CROP_PASTE"))
                paste_place.setEnabled(self.place_clipboard is not None)
                clip_actions[paste_place] = "crop_paste"
            if kind in ("video", "image"):
                filter_menu = menu.addMenu(tr("MENU_FILTER"))
                clip_actions[filter_menu.addAction(tr("COLOR_CC") + "  (Ctrl+B)")] = "colorcorrect"
                clip_actions[filter_menu.addAction(tr("REMOVER_EDIT") + "  (Ctrl+Shift+R)")] = "remover"
                # Green screen: pick the colour (dialog) or remove the effect.
                # Хромакей: выбрать цвет (диалог) или убрать эффект.
                green_menu = filter_menu.addMenu(tr("GREENSCREEN_MENU"))
                clip_actions[green_menu.addAction(tr("GREENSCREEN_SETTINGS"))] = "greenscreen"
                off = green_menu.addAction(tr("GREENSCREEN_REMOVE"))
                off.setEnabled(bool(clip_hit.get("chroma")))
                clip_actions[off] = "greenscreen_off"
                filter_menu.addSeparator()
                clip_actions[filter_menu.addAction(tr("SHARPEN_EDIT"))] = "sharpen"
                clip_actions[filter_menu.addAction(tr("DENOISE_EDIT"))] = "denoise"
                if kind == "video":
                    clip_actions[filter_menu.addAction(tr("STAB_EDIT"))] = "stabilize"
            path_here = clip_hit.get("path", "")
            library = getattr(self.window(), "media_files", [])
            if (kind != "text" and path_here and os.path.isfile(path_here)
                    and os.path.abspath(path_here) not in library):
                clip_actions[menu.addAction(tr("ADD_TO_LIBRARY"))] = "to_library"
            add_menu = menu.addMenu(tr("EFFECTS"))
            # Copy / paste effects first, then a separator, then the effects themselves.
            # Сначала копирование / вставка эффектов, затем разделитель, затем сами эффекты.
            copy_effects = add_menu.addAction(tr("COPY"))
            copy_effects.setEnabled(bool(self.applied_effects(clip_hit)))
            clip_actions[copy_effects] = "effects_copy"
            if self.effects_clipboard:
                clip_actions[add_menu.addAction(tr("PASTE"))] = "effects_paste"
            add_menu.addSeparator()
            fade_in_action = add_menu.addAction(tr("FADE_IN") + "...")
            fade_out_action = add_menu.addAction(tr("FADE_OUT") + "...")
            speed_action = None
            shake_action = wave_action = blur_action = None
            if kind in ("video", "image"):
                clip_actions[add_menu.addAction(tr("OLDFILM_EDIT"))] = "oldfilm"
            if kind in ("video", "audio"):
                speed_action = add_menu.addAction(tr("SPEED") + "...")
            if kind in ("video", "image", "text"):
                shake_action = add_menu.addAction(tr("MOTION_SHAKE") + "...")
                wave_action = add_menu.addAction(tr("MOTION_WAVE") + "...")
                blur_action = add_menu.addAction(tr("BLUR") + "...")
            applied = self.applied_effects(clip_hit)
            if applied:
                add_menu.addSeparator()
                remove_menu = add_menu.addMenu(tr("REMOVE_EFFECT"))
                for key, label in applied:
                    remove_actions[remove_menu.addAction(label)] = key
                if len(applied) > 1:
                    remove_menu.addSeparator()
                    remove_actions[remove_menu.addAction(tr("REMOVE_ALL_EFFECTS"))] = "all"
            menu.addSeparator()
            move_menu = menu.addMenu(tr("MOVE_TO_TRACK"))
            expected = "audio" if kind == "audio" else "video"
            for ti in self.tracks_of_type(expected):
                if ti != track_index:
                    clip_actions[move_menu.addAction(self.tracks[ti]["name"])] = ("move_to", ti)
            if not move_menu.actions():
                move_menu.setEnabled(False)
            clip_actions[menu.addAction(tr("LINK") + " (G)")] = "link"
            clip_actions[menu.addAction(tr("UNLINK") + " (U)")] = "unlink"
            if self.distribute_candidates():
                menu.addSeparator()
                clip_actions[menu.addAction(tr("DISTRIBUTE_EVENLY"))] = "distribute"
            menu.addSeparator()
            clip_actions[menu.addAction(tr("CLIP_PROPERTIES"))] = "props"
        chosen = menu.exec(event.globalPos())
        if range_action is not None and chosen == range_action:
            self.render_range_requested.emit()
            return
        if add_text_action is not None and chosen == add_text_action:
            self.window().add_text_at(self.track_at_y(y), self.x_to_time(x))
            return
        if add_video is not None and chosen == add_video:
            self.add_track("video")
        elif add_audio is not None and chosen == add_audio:
            self.add_track("audio")
        elif transition_action is not None and chosen == transition_action:
            value = self.ask_duration(tr("TRANSITION_ZONE"), self.snap_ms / 1000.0,
                                      0.03, 30.0)
            if value is not None:
                self.snap_ms = int(round(value * 1000))
                if hasattr(self.window(), "set_snap_ms"):
                    self.window().set_snap_ms(self.snap_ms)
                self.update()
        elif magnet_action is not None and chosen == magnet_action:
            on = not (self.snap_enabled or self.snap_overlap)
            self.snap_enabled = self.snap_overlap = on
            self.update()
        elif clip_hit is not None and speed_action is not None and chosen == speed_action:
            self.edit_speed(clip_hit)
        elif clip_hit is not None and chosen in remove_actions:
            self.remove_effect(clip_hit, remove_actions[chosen])
        elif clip_hit is not None and blur_action is not None and chosen == blur_action:
            self.edit_blur(clip_hit)
        elif clip_hit is not None and chosen is not None and chosen in (shake_action, wave_action):
            self.edit_motion(clip_hit, "shake" if chosen == shake_action else "wave")
        elif clip_hit is not None and chosen in (fade_in_action, fade_out_action):
            key = "fade_in" if chosen == fade_in_action else "fade_out"
            kind = "in" if key == "fade_in" else "out"
            value = self.ask_duration(
                tr("FADE_IN") if key == "fade_in" else tr("FADE_OUT"),
                float(clip_hit.get(key, 0.0)) or self.fade_default[kind], high=3600.0)
            if value is not None:
                self.remember_fade(kind, value)
                clip_hit[key] = min(value, float(clip_hit.get("duration", value)))
                self.content_changed.emit()
                self.commit_action()
        elif chosen in track_actions:
            action = track_actions[chosen]
            if action == "rename":
                self.track_rename_requested.emit(track_index)
            elif action == "remove":
                self.remove_active_track()
            elif action == "flag":
                self.toggle_active_track_flag()
            elif action == "up":
                self.move_track(track_index, track_index - 1)
            elif action == "down":
                self.move_track(track_index, track_index + 1)
            elif action in ("volume", "opacity"):
                track = self.tracks[track_index]
                key = "volume" if action == "volume" else "opacity"
                value, accepted = QInputDialog.getDouble(
                    self, tr("LEVEL"),
                    "{} (0–100 %):".format(tr("TRACK_VOLUME") if key == "volume"
                                           else tr("TRACK_OPACITY")),
                    float(track.get(key, 1.0)) * 100, 0, 100, 1)
                if accepted:
                    track[key] = value / 100.0
                    self.content_changed.emit()
                    self.commit_action()
        elif chosen in clip_actions:
            action = clip_actions[chosen]
            if isinstance(action, tuple):
                self.drag_group = [(ti, m, {}) for ti, m in
                                   link_group(self.tracks, clip_hit, True)]
                self.relocate_group(clip_hit, track_index, action[1])
                self.drag_group = []
                self.content_changed.emit()
                self.commit_action()
            elif action == "split":
                self.split_selected()
            elif action == "copy":
                self.copy_selected()
            elif action == "paste":
                self.paste_clip()
            elif action == "delete":
                self.delete_selected()
            elif action == "unlink":
                self.unlink_selected()
            elif action == "link":
                self.link_selected()
            elif action == "distribute":
                self.distribute_selected()
            elif action == "props":
                self.window().edit_clip_properties(clip_hit["id"])
            elif action == "pancrop":
                self.window().edit_pan_crop()
            elif action == "crop_copy":
                self.copy_clip_place(clip_hit)
            elif action == "crop_paste":
                self.paste_clip_place(clip_hit)
            elif action == "effects_copy":
                self.copy_effects(clip_hit)
            elif action == "effects_paste":
                self.paste_effects(clip_hit)
            elif action == "colorcorrect":
                self.window().edit_color_correction(clip_hit["id"])
            elif action == "remover":
                self.window().edit_object_remover(clip_hit["id"])
            elif action == "greenscreen":
                self.window().edit_green_screen(clip_hit["id"])
            elif action == "sharpen":
                self.window().edit_filter(clip_hit["id"], "sharpen")
            elif action == "denoise":
                self.window().edit_filter(clip_hit["id"], "denoise")
            elif action == "oldfilm":
                self.window().edit_filter(clip_hit["id"], "oldfilm")
            elif action == "stabilize":
                self.window().edit_stabilize(clip_hit["id"])
            elif action == "greenscreen_off":
                self.remove_effect(clip_hit, "chroma")
            elif action == "to_library":
                self.window().add_media_to_library(clip_hit.get("path", ""))
            elif action == "text_copy":
                self.copy_text_style(clip_hit)
            elif action == "text_paste":
                self.paste_text_style(clip_hit)
            elif action == "edittext":
                self.window().edit_text_clip(clip_hit["id"])
            elif action == "level":
                value, accepted = QInputDialog.getDouble(
                    self, tr("LEVEL"),
                    self.clip_level_label(clip_hit) + " (0–100 %):",
                    clip_level(clip_hit) * 100, 0, 100, 1)
                if accepted:
                    clip_hit["level"] = value / 100.0
                    self.content_changed.emit()
                    self.commit_action()
        self.update()

    # --- motion (Wackeln / Welle) ---------------------------------------
    # --- движение (Wackeln / Welle) ---------------------------------------

    def edit_motion(self, anchor, kind):
        from ui.dialogs import MotionDialog
        group = [(ti, c) for ti, c in self.selected_clips()
                 if c.get("kind") in ("video", "image", "text")]
        if not any(c["id"] == anchor["id"] for _, c in group):
            group.append((self.track_of(anchor), anchor))
        dialog = MotionDialog(kind, anchor.get("motion"), self)
        result = dialog.exec()
        if result not in (QDialog.Accepted, MotionDialog.REMOVE):
            return
        self.begin_action()
        for _, member in group:
            if result == MotionDialog.REMOVE:
                member.pop("motion", None)
            else:
                member["motion"] = dialog.result_motion()
        self.content_changed.emit()
        self.end_action()
        self.update()

    def edit_blur(self, anchor):
        from ui.dialogs import BlurDialog
        group = [(ti, c) for ti, c in self.selected_clips()
                 if c.get("kind") in ("video", "image", "text")]
        if not any(c["id"] == anchor["id"] for _, c in group):
            group.append((self.track_of(anchor), anchor))
        dialog = BlurDialog(anchor.get("blur", 0.0), self)
        result = dialog.exec()
        if result not in (QDialog.Accepted, BlurDialog.REMOVE):
            return
        self.begin_action()
        for _, member in group:
            if result == BlurDialog.REMOVE:
                member.pop("blur", None)
            else:
                member["blur"] = dialog.result_blur()
        self.content_changed.emit()
        self.end_action()
        self.update()

    # --- speed ---------------------------------------------------------
    # --- скорость ---------------------------------------------------------

    def edit_speed(self, anchor):
        """Speed choice for the selected clips (and their linked pairs).
        The clip duration on the timeline changes inversely proportionally.
        Выбор скорости для выделенных клипов (и их связанных пар).
        Длительность клипа на таймлайне меняется обратно пропорционально."""
        group = [(ti, c) for ti, c in self.selected_clips() if not is_still(c)]
        if not group and anchor is not None and not is_still(anchor):
            group = [(ti, c) for ti, c in link_group(self.tracks, anchor, True)]
        if not group:
            return
        current = clip_speed(group[0][1])
        labels = [format_speed(v) for v in SPEED_PRESETS]
        if format_speed(current) not in labels:
            labels.insert(0, format_speed(current))
        text, accepted = QInputDialog.getItem(
            self, tr("SPEED"), tr("SPEED_PROMPT").replace("\\n", "\n"), labels,
            labels.index(format_speed(current)), True)
        if not accepted:
            return
        try:
            value = float(text.strip().lower().rstrip("x×").replace(",", "."))
        except ValueError:
            self.status_message.emit(tr("SPEED_INVALID"))
            return
        value = max(SPEED_MIN, min(SPEED_MAX, value))
        self.begin_action()
        for _, member in group:
            old = clip_speed(member)
            new_duration = float(member["duration"]) * old / value
            member["speed"] = value
            limit = clip_source_limit(member)
            if limit is not None:
                new_duration = min(new_duration, limit)
            member["duration"] = max(0.1, new_duration)
            for key in ("fade_in", "fade_out"):
                if float(member.get(key, 0)) > member["duration"]:
                    member[key] = member["duration"]
        self.content_changed.emit()
        self.end_action()
        self.update()

    # --- mouse -------------------------------------------------------------
    # --- мышь -------------------------------------------------------------

    def _set_track_level_from_x(self, track_index, x):
        if not (0 <= track_index < len(self.tracks)):
            return
        track = self.tracks[track_index]
        key = "volume" if track.get("type") == "audio" else "opacity"
        left, right = 46, self.TRACK_LABEL_WIDTH - 10
        track[key] = max(0.0, min(1.0, (x - left) / float(right - left)))
        self.content_changed.emit()
        self.update()

    def _insertion_index(self, y):
        y = max(self.RULER_HEIGHT, min(float(y), self.tracks_bottom()))
        rel = y - self.RULER_HEIGHT + self.vertical_offset
        index = int((rel + self.TRACK_HEIGHT * 0.5) // self.TRACK_HEIGHT)
        return max(0, min(index, len(self.tracks)))

    def _update_hover(self, x, y, global_pos):
        point = QPointF(x, y)
        cursor = Qt.ArrowCursor
        hover_id = hover_kind = None
        tip = ""
        track_index = self.track_at_y(y)
        if y < self.RULER_HEIGHT and x >= self.content_left:
            cursor = Qt.SplitHCursor
        elif y >= self.height() - self.BOTTOM_BAR:
            if self.video_add_rect().contains(point):
                cursor, tip = Qt.PointingHandCursor, tr("ADD_VIDEO_TRACK")
            elif self.audio_add_rect().contains(point):
                cursor, tip = Qt.PointingHandCursor, tr("ADD_AUDIO_TRACK")
        elif track_index is not None:
            if x < self.TRACK_LABEL_WIDTH:
                if (self.track_up_rect(track_index).contains(point)
                        or self.track_down_rect(track_index).contains(point)
                        or self.track_flag_rect(track_index).contains(point)):
                    cursor = Qt.PointingHandCursor
                elif self.track_slider_rect(track_index).contains(point):
                    cursor = Qt.SizeHorCursor
                else:
                    cursor = Qt.SizeVerCursor
            elif x >= self.content_left:
                for clip in reversed(self.tracks[track_index]["clips"]):
                    rect = self.clip_rect(track_index, clip)
                    if not rect.contains(point):
                        continue
                    handles = self.fade_handles(track_index, clip)
                    wide = rect.width() >= 32
                    if wide and handles["in"].adjusted(-3, -3, 3, 3).contains(point):
                        cursor, hover_id, hover_kind = Qt.SizeHorCursor, clip["id"], "in"
                        tip = tr("FADE_IN") + ": " + self.fade_text(handles["in_value"])
                    elif wide and handles["out"].adjusted(-3, -3, 3, 3).contains(point):
                        cursor, hover_id, hover_kind = Qt.SizeHorCursor, clip["id"], "out"
                        tip = tr("FADE_OUT") + ": " + self.fade_text(handles["out_value"])
                    elif (abs(y - self.clip_level_y(track_index, clip)) <= 7
                          and rect.left() + 14 <= x <= rect.right() - 14
                          and not self.multi_selected(clip)):
                        cursor, hover_id, hover_kind = Qt.SizeVerCursor, clip["id"], "level"
                    elif (abs(x - rect.left()) <= self.edge_zone(rect)
                          or abs(x - rect.right()) <= self.edge_zone(rect)):
                        cursor = Qt.SizeHorCursor
                    else:
                        cursor = Qt.SizeAllCursor
                    break
        self.setCursor(cursor)
        if (hover_id, hover_kind) != (self.hover_clip_id, self.hover_handle):
            self.hover_clip_id, self.hover_handle = hover_id, hover_kind
            self.update()
        if tip:
            QToolTip.showText(global_pos, tip, self)
        else:
            QToolTip.hideText()

    def mousePressEvent(self, event):
        self.setFocus()
        x, y = event.position().x(), event.position().y()
        if event.button() != Qt.LeftButton:
            return
        if y >= self.height() - self.BOTTOM_BAR:
            if self.video_add_rect().contains(QPointF(x, y)):
                self.add_track("video")
            elif self.audio_add_rect().contains(QPointF(x, y)):
                self.add_track("audio")
            return
        if (event.modifiers() & Qt.ShiftModifier and x >= self.content_left
                and y < self.height() - self.BOTTOM_BAR):
            t = self.x_to_time(x)
            self.range_anchor = t
            self.range_press_x = x
            self.range_start = t
            self.range_end = t
            self.range_drag = True
            self.update()
            return
        if (event.modifiers() & Qt.ControlModifier and x >= self.content_left
                and self.RULER_HEIGHT <= y < self.tracks_bottom()):
            # Ctrl+click adds/removes a fragment to/from the selection,
            # Ctrl+drag on empty space draws a selection box.
            # Ctrl+клик — добавить/убрать фрагмент из выделения,
            # Ctrl+тяга по пустому месту — рамка выделения.
            hit_track, hit = self.clip_at(x, y)
            if hit is not None:
                self.active_track = hit_track
                self.toggle_clip_selection(hit)
            else:
                self.marquee = {"origin_t": self.x_to_time(x), "origin_y": y,
                                "current": QPointF(x, y), "base": self.selection_id_set()}
            self.update()
            return
        self.clear_range()
        if x >= self.content_left:
            self.set_playhead(self.x_to_time(x), scroll=False, snap=True)
            if y < self.RULER_HEIGHT:
                self.playhead_drag = True
                self.setCursor(Qt.SplitHCursor)
                return
        if y < self.RULER_HEIGHT:
            return
        track_index = self.track_at_y(y)
        if track_index is None:
            return
        if x < self.TRACK_LABEL_WIDTH:
            self.active_track = track_index
            point = QPointF(x, y)
            if self.track_up_rect(track_index).contains(point):
                self.move_track(track_index, track_index - 1)
                return
            if self.track_down_rect(track_index).contains(point):
                self.move_track(track_index, track_index + 1)
                return
            self.selected = None
            self.selected_ids.clear()
            if self.track_flag_rect(track_index).contains(point):
                self.toggle_active_track_flag()
                return
            if self.track_slider_rect(track_index).contains(point):
                self.track_level_drag = track_index
                self._set_track_level_from_x(track_index, x)
                return
            self.track_drag_index = track_index
            self.track_drop_index = track_index
            self.track_drag_start_y = y
            self.setCursor(Qt.ClosedHandCursor)
            self.update()
            return

        self.active_track = track_index
        for clip in reversed(self.tracks[track_index]["clips"]):
            rect = self.clip_rect(track_index, clip)
            if not rect.contains(QPointF(x, y)):
                continue
            # Clicking a fragment of a multi-fragment selection does not reset it:
            # otherwise the group could not be dragged. Reset happens on a click without movement.
            # Клик по фрагменту из многофрагментного выделения не сбрасывает его:
            # иначе группу нельзя было бы тащить. Сброс — при клике без сдвига.
            was_selected = clip["id"] in self.selection_id_set()
            if not was_selected:
                self.selected_ids = {clip["id"]}
            self.selected = (track_index, clip["id"])
            self._collapse_to = None
            self.drag_moved = False
            self.drag_clip = clip
            self.drag_original = {"start": clip["start"], "duration": clip["duration"],
                                  "source_in": clip["source_in"], "track": track_index}
            self.drag_mouse_x, self.drag_mouse_y = x, y
            self.drag_offset0 = self.horizontal_offset
            self.drag_start_y = y
            self.drag_mode = None
            point = QPointF(x, y)
            handles = self.fade_handles(track_index, clip)
            if rect.width() >= 32:
                if handles["in"].adjusted(-3, -3, 3, 3).contains(point):
                    self.drag_mode = "trans_in" if handles["in_auto"] else "fade_in"
                    self.update()
                    return
                if handles["out"].adjusted(-3, -3, 3, 3).contains(point):
                    self.drag_mode = "trans_out" if handles["out_auto"] else "fade_out"
                    self.update()
                    return
            if (abs(y - self.clip_level_y(track_index, clip)) <= 7
                    and rect.left() + 14 <= x <= rect.right() - 14
                    and not self.multi_selected(clip)):
                self.drag_mode = "level"
                self.hover_clip_id, self.hover_handle = clip["id"], "level"
                self.update()
                return
            zone = self.edge_zone(rect)
            if abs(x - rect.left()) <= zone:
                self.drag_mode = "trim_left"
            elif abs(x - rect.right()) <= zone:
                self.drag_mode = "trim_right"
            else:
                self.drag_mode = "move"
            if self.drag_mode == "move":
                members = self.selected_clips()
                if was_selected:
                    self._collapse_to = clip["id"]
            else:
                members = link_group(self.tracks, clip, only_linked=True)
            self.drag_group = [
                (ti, m, {"start": float(m["start"]), "duration": float(m["duration"]),
                         "source_in": float(m.get("source_in", 0.0))})
                for ti, m in members]
            self.update()
            return
        self.selected = None
        self.selected_ids.clear()
        self.playhead_drag = True
        self.update()

    def mouseDoubleClickEvent(self, event):
        x, y = event.position().x(), event.position().y()
        if event.button() == Qt.LeftButton:
            if x < self.TRACK_LABEL_WIDTH:
                track_index = self.track_at_y(y)
                if track_index is not None:
                    self.active_track = track_index
                    self.update()
                    self.track_rename_requested.emit(track_index)
                    return
            track_index = self.track_at_y(y)
            if track_index is not None:
                for clip in reversed(self.tracks[track_index]["clips"]):
                    if self.clip_rect(track_index, clip).contains(QPointF(x, y)):
                        self.selected = (track_index, clip["id"])
                        self.selected_ids = {clip["id"]}
                        self.window().edit_selected_clip()
                        return
        super().mouseDoubleClickEvent(event)

    def mouseMoveEvent(self, event):
        self._on_move(event.position().x(), event.position().y(), event.globalPosition().toPoint())

    def marquee_box(self):
        """Selection box; its start is kept in timeline time, so it stays put while the timeline scrolls.
        Рамка выделения; её начало хранится во времени шкалы и не смещается при прокрутке."""
        origin = QPointF(self.timeline_x(self.marquee["origin_t"]), self.marquee["origin_y"])
        return QRectF(origin, self.marquee["current"]).normalized()

    def _autoscroll_wanted(self):
        """Drags that scroll the timeline at its edge: moving / trimming clips, selection box (Ctrl), range (Shift), playhead.
        Тяги, прокручивающие шкалу у края: перемещение / подрезка клипов, рамка выделения (Ctrl), диапазон (Shift), курсор."""
        if self.marquee is not None or self.range_drag or self.playhead_drag:
            return True
        return self.drag_mode in ("move", "trim_left", "trim_right") and self.drag_clip is not None

    def _autoscroll_tick(self):
        """While a clip is dragged near the left/right edge the timeline scrolls slowly in that direction.
        Пока клип тянут у левого/правого края, шкала медленно прокручивается в эту сторону."""
        if (not self._autoscroll_wanted() or self._last_move is None
                or self.horizontal_scrollbar is None):
            self._autoscroll.stop()
            return
        x, y, global_pos = self._last_move
        zone = 60.0
        left = float(self.content_left)
        right = float(self.width())
        speed = 0.0
        if x < left + zone:
            speed = -min(1.0, (left + zone - x) / zone) * 16.0
        elif x > right - zone:
            speed = min(1.0, (x - (right - zone)) / zone) * 16.0
        if speed == 0.0:
            return
        bar = self.horizontal_scrollbar
        before = bar.value()
        if speed > 0 and before >= bar.maximum():
            # Moving to the right extends the timeline: make room first; the range is recomputed
            # from the clips right after the move.
            # Движение вправо удлиняет шкалу: сначала освободить место; диапазон пересчитывается по клипам.
            bar.setMaximum(bar.maximum() + int(speed))
        bar.setValue(int(before + speed))
        if bar.value() != before:
            self._on_move(x, y, global_pos)

    def _on_move(self, x, y, global_pos):
        self._last_move = (x, y, global_pos)
        if self._autoscroll_wanted():
            if (x < self.content_left + 60 or x > self.width() - 60) and not self._autoscroll.isActive():
                self._autoscroll.start()
        if self.range_drag:
            self.range_end = self.x_to_time(x)
            self.update()
            return
        if self.marquee is not None:
            self.marquee["current"] = QPointF(x, y)
            box = self.marquee_box()
            hits = set()
            for ti, track in enumerate(self.tracks):
                for c in track["clips"]:
                    if self.clip_rect(ti, c).intersects(box):
                        hits.add(c["id"])
            self.apply_selection(self.marquee["base"] | hits)
            self.update()
            return
        if self.playhead_drag:
            self.set_playhead(self.x_to_time(x), scroll=False, snap=True)
            return
        if self.track_level_drag is not None:
            self._set_track_level_from_x(self.track_level_drag, x)
            return
        if self.track_drag_index is not None:
            self.track_drop_index = self._insertion_index(y)
            self.update()
            return
        if not self.drag_mode or not self.drag_clip:
            self._update_hover(x, y, global_pos)
            return
        clip, original = self.drag_clip, self.drag_original
        track_index = self.track_of(clip)
        if track_index is None:
            return
        if self.drag_mode in ("fade_in", "fade_out", "trans_in", "trans_out"):
            _, duration, _ = clip_geometry(clip)
            time_at = self.x_to_time(x)
            if self.drag_mode in ("fade_in", "trans_in"):
                value = time_at - float(clip["start"])
            else:
                value = float(clip["start"]) + duration - time_at
            value = self.snap_fade_value(value, duration,
                                         "in" if self.drag_mode in ("fade_in", "trans_in") else "out")
            if self.drag_mode in ("trans_in", "trans_out"):
                self.apply_transition(track_index, clip,
                                      "in" if self.drag_mode == "trans_in" else "out", value)
            else:
                key = "fade_in" if self.drag_mode == "fade_in" else "fade_out"
                if value < 0.005:
                    clip.pop(key, None)
                else:
                    clip[key] = value
                self.content_changed.emit()
                self.update()
            QToolTip.showText(global_pos, self.fade_text(value), self)
            return
        if self.drag_mode == "level":
            band = self.clip_level_band(track_index, clip)
            clip["level"] = self.snap_level((band.bottom() - y) / max(1.0, band.height()))
            self.hover_clip_id, self.hover_handle = clip["id"], "level"
            self.content_changed.emit()
            self.update()
            return

        if abs(x - self.drag_mouse_x) > 2 or abs(y - self.drag_start_y) > 2:
            self.drag_moved = True
        delta = ((x + self.horizontal_offset) - (self.drag_mouse_x + self.drag_offset0)) / self.pixels_per_second
        group = self.drag_group or [(original["track"], clip, dict(original))]
        if self.drag_mode == "move":
            new_start = self.snap_time(original["start"] + delta, clip["id"], clip, "move")
            offset = max(new_start - original["start"],
                         -min(s["start"] for _, _, s in group))
            for ti, member, saved in group:
                member["start"] = max(0.0, saved["start"] + offset)
            target_track = self.track_at_y(y)
            current_track = self.track_of(clip)
            self.drop_track_hint = None
            if (target_track is not None and current_track is not None
                    and abs(y - self.drag_start_y) > 0.2 * self.TRACK_HEIGHT
                    and self.tracks[target_track]["type"] == self.tracks[current_track]["type"]):
                self.drop_track_hint = target_track
                if target_track != current_track:
                    self.relocate_group(clip, current_track, target_track)
        elif self.drag_mode == "trim_left":
            new_start = self.snap_time(original["start"] + delta, clip["id"], clip, "trim_left")
            min_change = -min(s["start"] for _, _, s in group)
            if not is_still(clip):
                min_change = max(min_change, -min(s["source_in"] / clip_speed(s)
                                                  for _, _, s in group))
            max_change = min(s["duration"] for _, _, s in group) - 0.1
            change = max(min_change, min(new_start - original["start"], max_change))
            for ti, member, saved in group:
                member["start"] = saved["start"] + change
                member["duration"] = saved["duration"] - change
                if not is_still(member):
                    member["source_in"] = saved["source_in"] + change * clip_speed(saved)
                for key in ("fade_in", "fade_out"):
                    if float(member.get(key, 0)) > member["duration"]:
                        member[key] = member["duration"]
        elif self.drag_mode == "trim_right":
            new_end = self.snap_time(original["start"] + original["duration"] + delta,
                                     clip["id"], clip, "trim_right")
            limits = []
            for _, member, saved in group:
                limit = clip_source_limit(member)
                # Video / audio at normal speed can be extended past the end of the file: it then plays again (loop).
                # Видео / аудио с обычной скоростью можно тянуть за конец файла: оно играет снова (цикл).
                if clip_loop_length(member) is not None:
                    limit = None
                limits.append(86400.0 if limit is None else limit)
            new_duration = max(0.1, min(new_end - original["start"], min(limits)))
            for ti, member, saved in group:
                member["duration"] = new_duration
                for key in ("fade_in", "fade_out"):
                    if float(member.get(key, 0)) > new_duration:
                        member[key] = new_duration
        if self.drag_mode in ("trim_left", "trim_right"):
            # Tooltip with the new length of the clip while its edge is dragged.
            # Подсказка с новой длительностью клипа, пока тянут его край.
            shown = clip.get("duration", 0.0)
            QToolTip.showText(global_pos,
                              "{}: {} ({:.2f} s)".format(tr("DURATION_TIP"), format_timecode(shown, self.current_fps()), shown),
                              self)
        self.content_changed.emit()
        self.update()

    def mouseReleaseEvent(self, event):
        self._autoscroll.stop()
        self._last_move = None
        if self.range_drag:
            self.range_drag = False
            # Shift+plain click (no drag): range from the playback cursor
            # to the click position. Shift+drag is the usual range box.
            # Shift+простой клик (без тяги): диапазон от курсора воспроизведения
            # до места клика. Shift+тяга — обычная рамка диапазона.
            press_x = getattr(self, "range_press_x", None)
            if press_x is not None and abs(event.position().x() - press_x) < 4:
                self.range_start = self.playhead
                self.range_end = self.quantize(self.x_to_time(event.position().x()))
            self.range_press_x = None
            rng = self.get_range()
            if rng is None:
                self.range_start = None
                self.range_end = None
            else:
                self.status_message.emit(
                    "{}: {:.2f} – {:.2f} с ({:.2f} с)".format(
                        tr("RENDER_RANGE"), rng[0], rng[1], rng[1] - rng[0]))
            self.range_changed.emit()
            self.update()
            return
        if self.marquee is not None:
            self.marquee = None
            count = len(self.selection_id_set())
            if count > 1:
                self.status_message.emit(tr("SELECTED_N").format(count))
            self.update()
            return
        QToolTip.hideText()
        committed = bool(self.drag_mode) or self.track_level_drag is not None
        self.track_level_drag = None
        self.playhead_drag = False
        if self.track_drag_index is not None:
            source = self.track_drag_index
            insert = self.track_drop_index
            if insert is None:
                insert = self._insertion_index(event.position().y())
            target = insert - 1 if insert > source else insert
            self.track_drag_index = None
            self.track_drop_index = None
            self.move_track(source, target)
        if self.drag_clip:
            for i, track in enumerate(self.tracks):
                if self.drag_clip in track["clips"]:
                    self.selected = (i, self.drag_clip["id"])
                    break
        if self._collapse_to and not self.drag_moved:
            self.apply_selection({self._collapse_to}, self._collapse_to)
        self._collapse_to = None
        self._autoscroll.stop()
        self._last_move = None
        self.drag_mode = None
        self.drag_clip = None
        self.drag_original = None
        self.drag_group = []
        self.drop_track_hint = None
        if committed:
            self.commit_action()
        QToolTip.hideText()
        self.unsetCursor()
        self.sync_scrollbar()
        self.update()

    def leaveEvent(self, event):
        if self.drag_mode is None and self.track_drag_index is None:
            self.hover_clip_id = None
            self.hover_handle = None
            QToolTip.hideText()
            self.unsetCursor()
            self.update()
        super().leaveEvent(event)

    def wheelEvent(self, event):
        delta_y = event.angleDelta().y()
        delta_x = event.angleDelta().x()
        x = event.position().x()
        if event.modifiers() & Qt.ShiftModifier:
            if self.horizontal_scrollbar is not None:
                amount = delta_y if delta_y else delta_x
                self.horizontal_scrollbar.setValue(self.horizontal_scrollbar.value() - amount)
            event.accept()
            return
        # Over the track headers the wheel scrolls vertically; everywhere else (also over the empty
        # area without tracks) it zooms. / Над заголовками колесо прокручивает по вертикали;
        # везде остальное (и над пустой областью без дорожек) — масштаб.
        if x < self.TRACK_LABEL_WIDTH:
            if self.vertical_scrollbar is not None and delta_y:
                self.vertical_scrollbar.setValue(self.vertical_scrollbar.value() - delta_y)
            event.accept()
            return
        if delta_y:
            mouse_x = event.position().x()
            anchor_time = self.x_to_time(mouse_x)
            factor = 1.15 if delta_y > 0 else 1.0 / 1.15
            self.pixels_per_second = max(0.5, min(1500.0, self.pixels_per_second * factor))
            desired = anchor_time * self.pixels_per_second - (mouse_x - self.content_left)
            self.sync_scrollbar()
            if self.horizontal_scrollbar is not None:
                self.horizontal_scrollbar.setValue(max(0, int(desired)))
            else:
                self.horizontal_offset = max(0, int(desired))
            self.update()
            event.accept()
            return
        super().wheelEvent(event)

    def keyPressEvent(self, event):
        ctrl = bool(event.modifiers() & Qt.ControlModifier)
        if event.key() == Qt.Key_Escape:
            self.clear_range()
        elif event.key() == Qt.Key_S:
            self.split_selected()
        elif event.key() == Qt.Key_Delete:
            self.delete_selected()
        elif event.key() in (Qt.Key_Return, Qt.Key_Enter):
            self.window().edit_selected_clip()
        elif event.matches(QKeySequence.Copy):
            self.copy_selected()
        elif event.matches(QKeySequence.Paste):
            self.paste_clip()
        elif event.key() == Qt.Key_U:
            self.unlink_selected()
        elif event.key() == Qt.Key_G:
            self.link_selected()
        elif event.key() == Qt.Key_N:
            on = not (self.snap_enabled or self.snap_overlap)
            self.snap_enabled = self.snap_overlap = on
            self.status_message.emit("{}: {}".format(
                tr("MAGNET"), tr("ON") if on else tr("OFF")))
            self.update()
        elif event.key() in (Qt.Key_Left, Qt.Key_Right) and not ctrl:
            step = 1.0 if event.modifiers() & Qt.ShiftModifier else 1.0 / self.current_fps()
            direction = -1.0 if event.key() == Qt.Key_Left else 1.0
            self.set_playhead(self.playhead + direction * step)
        else:
            super().keyPressEvent(event)

    def dragEnterEvent(self, event):
        if event.mimeData().hasUrls() or event.mimeData().hasText():
            event.setDropAction(Qt.CopyAction)
            event.accept()
        else:
            event.ignore()

    def dragMoveEvent(self, event):
        self.dragEnterEvent(event)

    def dropEvent(self, event):
        mime = event.mimeData()
        paths = [u.toLocalFile() for u in mime.urls() if u.isLocalFile()] \
            if mime.hasUrls() else []
        if not paths and mime.hasText():
            paths = [line.strip() for line in mime.text().splitlines()
                     if os.path.isfile(line.strip())]
        paths = [p for p in paths if os.path.isfile(p)]
        if not paths:
            event.ignore()
            return
        paths = sort_dropped_paths(paths, self.drop_mode)
        event.setDropAction(Qt.CopyAction)
        event.accept()
        track_index = self.track_at_y(event.position().y())
        current_time = self.x_to_time(event.position().x())
        added = []
        try:
            for path in paths:
                self.add_media(path, track_index, current_time)
                added.append(path)
                current_time += (self.image_duration if media_type(path) == "image"
                                 else get_duration(path))
        except Exception as error:
            self.status_message.emit("{}: {}".format(tr("DROP_FAILED"), error))
        if added:
            self.files_dropped.emit(added)

    # --- rendering --------------------------------------------------------
    # --- отрисовка --------------------------------------------------------

    def _draw_track_flag(self, painter, rect, track):
        root_dir = app_dir()
        if track.get("type") == "video":
            on = bool(track.get("visible", True))
            icon_name = "eye.png" if on else "eye-off.png"
        else:
            on = not track.get("muted", False)
            icon_name = "sound.png" if on else "sound_off.png"
        pixmap = QPixmap(os.path.join(root_dir, "icons", icon_name))
        if pixmap.isNull():
            return
        scaled = pixmap.scaled(18, 18, Qt.KeepAspectRatio, Qt.SmoothTransformation)
        painter.drawPixmap(int(rect.center().x() - scaled.width() / 2),
                           int(rect.center().y() - scaled.height() / 2), scaled)

    def paintEvent(self, event):
        painter = QPainter(self)
        painter.setRenderHint(QPainter.Antialiasing)
        painter.fillRect(self.rect(), QColor("#191c21"))
        width, height = self.width(), self.height()
        bottom = self.tracks_bottom()
        start_x = self.timeline_x(0.0)

        painter.fillRect(0, 0, width, self.RULER_HEIGHT, QColor("#252a31"))
        painter.setPen(QPen(QColor("#dce3ec"), 1))
        painter.setFont(QFont("Segoe UI", 11, QFont.Bold))
        painter.drawText(8, 0, self.TRACK_LABEL_WIDTH - 16, self.RULER_HEIGHT - 1,
                         Qt.AlignVCenter | Qt.AlignRight,
                         format_timecode(self.playhead, self.current_fps()))
        painter.setFont(QFont("Segoe UI", 8))
        visible_start = max(0.0, self.x_to_time(self.content_left))
        visible_end = self.x_to_time(width) + 2
        # Smallest "round" step whose labels do not overlap. / Наименьший «круглый» шаг, при котором подписи не налезают.
        step = 3600
        for candidate in (1, 2, 5, 10, 15, 30, 60, 120, 300, 600, 900, 1800, 3600):
            if candidate * self.pixels_per_second >= (50 if self.pixels_per_second >= 12 else 56):
                step = candidate
                break
        for second in range(int(visible_start // step) * step, int(visible_end) + step, step):
            x = self.timeline_x(second)
            if x < self.content_left - 1:
                continue
            painter.setPen(QPen(QColor("#4a525e"), 1))
            painter.drawLine(int(x), self.RULER_HEIGHT, int(x), bottom)
            painter.setPen(QPen(QColor("#8b95a3"), 1))
            marker = ("{:02d}:{:02d}:{:02d}".format(second // 3600, (second // 60) % 60,
                                                    second % 60) if second >= 3600
                      else "{:02d}:{:02d}".format(second // 60, second % 60))
            painter.drawText(int(x + 4), 22, marker)

        selected_all = self.selection_id_set()
        level_clip_id = (self.drag_clip["id"]
                         if self.drag_mode == "level" and self.drag_clip else None)
        fade_clip_id = (self.drag_clip["id"]
                        if self.drag_mode in ("fade_in", "fade_out") and self.drag_clip else None)

        for index, track in enumerate(self.tracks):
            y = self.RULER_HEIGHT + index * self.TRACK_HEIGHT - self.vertical_offset
            if y + self.TRACK_HEIGHT < self.RULER_HEIGHT or y > bottom:
                continue
            # ruler-pinned-tracks: tracks are not drawn over the ruler
            # ruler-pinned-tracks: дорожки не рисуются поверх линейки
            painter.save()
            painter.setClipRect(QRectF(0, self.RULER_HEIGHT, width, max(0, bottom - self.RULER_HEIGHT)))
            painter.fillRect(0, y, width, self.TRACK_HEIGHT,
                             QColor("#22272e" if index % 2 == 0 else "#1e2329"))
            painter.save()
            painter.setClipRect(QRectF(self.content_left, max(y, self.RULER_HEIGHT),
                                       max(0, width - self.content_left),
                                       min(self.TRACK_HEIGHT, bottom - y)))
            for clip in track["clips"]:
                rect = self.clip_rect(index, clip)
                if rect.right() < self.content_left or rect.left() > width:
                    continue
                absent = clip_missing(clip)
                base = (QColor("#7a3a3a") if absent else
                        QColor("#287c76") if clip["kind"] == "audio" else
                        QColor("#a8763c") if clip["kind"] == "text" else
                        QColor("#8066a9") if clip["kind"] == "image" else QColor("#3c70a8"))
                painter.setPen(Qt.NoPen)
                painter.setBrush(base)
                painter.drawRoundedRect(rect, 4, 4)
                if absent:
                    painter.setPen(QPen(QColor(255, 140, 140, 90), 1))
                    step_x = int(rect.left()) - int(rect.height())
                    while step_x < rect.right():
                        painter.drawLine(QPointF(max(rect.left(), step_x), rect.bottom()),
                                         QPointF(min(rect.right(), step_x + rect.height()),
                                                 rect.top()))
                        step_x += 8
                if clip["kind"] == "audio" and not absent:
                    self._draw_waveform(painter, clip, rect)
                for zone in self.fade_zones(index, clip):
                    zr = zone["rect"]
                    if zr.width() < 2:
                        continue
                    fill, line = ((QColor(255, 205, 120, 70), QColor("#ffd58a"))
                                  if zone["auto"] else
                                  (QColor(120, 205, 255, 80), QColor("#bfe9ff")))
                    painter.setPen(Qt.NoPen)
                    painter.setBrush(fill)
                    painter.drawRect(zr)
                    # Transition diagonals (overlap of two clips) are drawn in a single
                    # pass below. For a plain fade-in/out
                    # we draw a visible band and the ramp line here.
                    # Диагонали перехода (нахлёст двух клипов) рисуются единым
                    # проходом ниже. Для обычного плавного появления/затухания
                    # рисуем здесь видимую полосу и линию нарастания.
                    if not zone["auto"]:
                        accent = QColor("#8ee1ff")
                        if zone["kind"] == "in":
                            shade = QPolygonF([QPointF(zr.left(), zr.top()),
                                               QPointF(zr.right(), zr.top()),
                                               QPointF(zr.left(), zr.bottom())])
                            ramp = (QPointF(zr.left(), zr.bottom()),
                                    QPointF(zr.right(), zr.top()))
                        else:
                            shade = QPolygonF([QPointF(zr.left(), zr.top()),
                                               QPointF(zr.right(), zr.top()),
                                               QPointF(zr.right(), zr.bottom())])
                            ramp = (QPointF(zr.left(), zr.top()),
                                    QPointF(zr.right(), zr.bottom()))
                        painter.setPen(Qt.NoPen)
                        painter.setBrush(QColor(8, 12, 18, 95))
                        painter.drawPolygon(shade)
                        painter.setPen(QPen(accent, 1.6))
                        painter.drawLine(ramp[0], ramp[1])
                        painter.setPen(Qt.NoPen)
                        painter.setBrush(accent)
                        painter.drawRect(QRectF(zr.left(), zr.top(), zr.width(), 4))
                painter.setPen(QColor("#f2f6fb"))
                painter.setFont(QFont("Segoe UI", 8))
                title = ("⚠ {} — {}".format(clip["name"], tr("FILE_NOT_FOUND")) if absent
                         else clip["name"])
                effects = self.effect_names(clip)
                if effects:
                    title += " – " + ", ".join(effects)
                if abs(clip_speed(clip) - 1.0) > 1e-6:
                    title += "  ⏩ " + format_speed(clip_speed(clip))
                painter.drawText(QRectF(rect.left() + 15, rect.top() + 1,
                                        max(0, rect.width() - 30), 13),
                                 Qt.AlignVCenter | Qt.AlignLeft, title)
                level_y = self.clip_level_y(index, clip)
                active = (level_clip_id == clip["id"]
                          or (self.hover_clip_id == clip["id"] and self.hover_handle == "level"))
                line_left, line_right = rect.left() + 5, rect.right() - 5
                painter.setPen(QPen(QColor(255, 255, 255, 210 if active else 90),
                                    2 if active else 1))
                painter.drawLine(QPointF(line_left, level_y), QPointF(line_right, level_y))
                if active:
                    painter.setPen(Qt.NoPen)
                    painter.setBrush(QColor(127, 212, 255, 45))
                    painter.drawRect(QRectF(line_left, level_y, max(0, line_right - line_left),
                                            max(0, rect.bottom() - 3 - level_y)))
                cx = rect.center().x()
                painter.setPen(QPen(QColor("#0f1216"), 1))
                painter.setBrush(QColor("#7fd4ff") if active else QColor("#cfdae6"))
                painter.drawRoundedRect(QRectF(cx - 13, level_y - 4, 26, 8), 3, 3)
                painter.setPen(QPen(QColor("#22303c"), 1))
                for offset in (-4, 0, 4):
                    painter.drawLine(QPointF(cx + offset, level_y - 2),
                                     QPointF(cx + offset, level_y + 2))
                chip_text = None
                if fade_clip_id == clip["id"]:
                    handles = self.fade_handles(index, clip)
                    key = "in_value" if self.drag_mode == "fade_in" else "out_value"
                    chip_text = self.fade_text(handles[key])
                elif active and rect.width() > 58:
                    chip_text = self.clip_level_label(clip)
                if chip_text:
                    above = level_y - 16 >= rect.top() + 13
                    painter.setFont(QFont("Segoe UI", 7, QFont.Bold))
                    tw = painter.fontMetrics().horizontalAdvance(chip_text) + 10
                    chip = QRectF(rect.center().x() - tw / 2,
                                  level_y - 16 if above else level_y + 3, tw, 13)
                    painter.setPen(Qt.NoPen)
                    painter.setBrush(QColor(12, 16, 20, 210))
                    painter.drawRoundedRect(chip, 3, 3)
                    painter.setPen(QColor("#eaf6ff"))
                    painter.drawText(chip, Qt.AlignCenter, chip_text)
                if rect.width() >= 32:
                    handles = self.fade_handles(index, clip)
                    for key, handle in (("in", handles["in"]), ("out", handles["out"])):
                        hot = self.hover_clip_id == clip["id"] and self.hover_handle == key
                        fill = (QColor("#8ee1ff") if handles[key + "_auto"] else
                                QColor("#7fd4ff") if key == "in" else QColor("#ffffff"))
                        painter.setPen(QPen(QColor("#10151a"), 1))
                        painter.setBrush(fill.lighter(120) if hot else fill)
                        if key == "in":
                            triangle = QPolygonF([
                                QPointF(handle.left(), handle.top()),
                                QPointF(handle.right(), handle.top()),
                                QPointF(handle.left(), handle.bottom())])
                        else:
                            triangle = QPolygonF([
                                QPointF(handle.right(), handle.top()),
                                QPointF(handle.left(), handle.top()),
                                QPointF(handle.right(), handle.bottom())])
                        painter.drawPolygon(triangle)
                if clip["id"] in selected_all:
                    painter.setPen(QPen(QColor(SELECT_COLOR), 2))
                    painter.setBrush(Qt.NoBrush)
                    painter.drawRoundedRect(rect.adjusted(1, 1, -1, -1), 4, 4)
                painter.setPen(QPen(QColor("#dce7f4"), 2))
                painter.drawLine(QPointF(rect.left() + 3, rect.top() + 14),
                                 QPointF(rect.left() + 3, rect.bottom() - 4))
                painter.drawLine(QPointF(rect.right() - 3, rect.top() + 14),
                                 QPointF(rect.right() - 3, rect.bottom() - 4))
            painter.restore()

            dragging = self.track_drag_index == index
            moved_far = (dragging and abs(self.track_drag_start_y - self.drag_mouse_y)
                         > 0.2 * self.TRACK_HEIGHT)
            if dragging and moved_far:
                label_color = "#46617f"
            elif index == self.active_track:
                label_color = "#3b526b"
            else:
                label_color = "#292f38"
            painter.fillRect(0, y, self.TRACK_LABEL_WIDTH, self.TRACK_HEIGHT,
                             QColor(label_color))
            painter.setPen(QColor("#e0e5ed"))
            painter.setFont(QFont("Segoe UI", 9, QFont.Bold))
            painter.drawText(9, y + 2, self.TRACK_LABEL_WIDTH - 52, 16,
                             Qt.AlignVCenter | Qt.AlignLeft, track["name"])
            for arrow, delta in ((self.track_up_rect(index), -1),
                                 (self.track_down_rect(index), 1)):
                enabled = (index > 0) if delta < 0 else (index < len(self.tracks) - 1)
                painter.setPen(QPen(QColor("#6f7c8c") if enabled else QColor("#3a424e"), 1))
                painter.setBrush(QColor("#333b46") if enabled else QColor("#262c34"))
                painter.drawRoundedRect(arrow, 3, 3)
                painter.setPen(QColor("#dfe7f0") if enabled else QColor("#4a525e"))
                painter.setFont(QFont("Segoe UI", 7, QFont.Bold))
                painter.drawText(arrow, Qt.AlignCenter, "▲" if delta < 0 else "▼")
            flag_rect = self.track_flag_rect(index)
            off = (not track.get("visible", True)) if track["type"] == "video" \
                else track.get("muted", False)
            painter.setPen(QPen(QColor("#8995a5"), 1))
            painter.setBrush(QColor("#596575") if off else QColor("#343c47"))
            painter.drawRoundedRect(flag_rect, 4, 4)
            self._draw_track_flag(painter, flag_rect, track)
            key = "volume" if track["type"] == "audio" else "opacity"
            level = max(0.0, min(1.0, float(track.get(key, 1.0))))
            left, right, sy = 46, self.TRACK_LABEL_WIDTH - 10, y + 32
            painter.setPen(Qt.NoPen)
            painter.setBrush(QColor("#171b20"))
            painter.drawRoundedRect(QRectF(left, sy - 3, right - left, 6), 3, 3)
            painter.setBrush(QColor("#6e9bc8"))
            painter.drawRoundedRect(QRectF(left, sy - 3, (right - left) * level, 6), 3, 3)
            painter.setPen(QColor("#aeb8c6"))
            painter.setFont(QFont("Segoe UI", 7))
            caption = tr("TRACK_VOLUME") if track["type"] == "audio" \
                else tr("TRACK_OPACITY")
            caption = caption.replace("...", "")
            painter.drawText(left, y + 40, right - left + 6, 14, Qt.AlignLeft | Qt.AlignVCenter,
                             "{}: {}%".format(caption, int(round(level * 100))))
            painter.setPen(QPen(QColor("#343b45"), 1))
            painter.drawLine(0, y + self.TRACK_HEIGHT, width, y + self.TRACK_HEIGHT)
            if self.drag_mode == "move" and self.drop_track_hint == index:
                painter.setPen(QPen(QColor(ACCENT), 2))
                painter.setBrush(Qt.NoBrush)
                painter.drawRect(QRectF(1, y + 1, self.TRACK_LABEL_WIDTH - 2,
                                        self.TRACK_HEIGHT - 2))

            painter.restore()
        painter.save()
        painter.setClipRect(QRectF(self.content_left, self.RULER_HEIGHT,
                                   max(0, width - self.content_left),
                                   max(0, bottom - self.RULER_HEIGHT)))
        for track_index, track in enumerate(self.tracks):
            ordered = sorted(track.get("clips", []), key=clip_order_key)
            track_y = (self.RULER_HEIGHT + track_index * self.TRACK_HEIGHT + 5
                       - self.vertical_offset)
            for i, left_clip in enumerate(ordered):
                left_end = clip_geometry(left_clip)[2]
                for right_clip in ordered[i + 1:]:
                    o_start, o_duration, _ = clip_geometry(right_clip)
                    overlap = min(left_end, o_start + o_duration) - o_start
                    if overlap < 0.01:
                        continue
                    x1, x2 = self.timeline_x(o_start), self.timeline_x(o_start + overlap)
                    rect = QRectF(x1, track_y, max(2.0, x2 - x1), self.TRACK_HEIGHT - 10)
                    # Two opposing diagonals show both fragments of the transition.
                    # A separate golden frame is not drawn: it duplicated the blue line.
                    # The first diagonal shows the fade-out of
                    # the previous clip, the second the fade-in of the next one.
                    # Две встречные диагонали показывают оба фрагмента перехода.
                    # Отдельную золотую рамку не рисуем: она дублировала синюю линию.
                    # Первая диагональ показывает затухание
                    # предыдущего клипа, вторая — нарастание следующего.
                    painter.setPen(QPen(QColor("#ff9f72"), 2.2))
                    painter.drawLine(QPointF(rect.left(), rect.top() + 2),
                                     QPointF(rect.right(), rect.bottom() - 2))
                    painter.setPen(QPen(QColor("#8ee1ff"), 2.2))
                    painter.drawLine(QPointF(rect.left(), rect.bottom() - 2),
                                     QPointF(rect.right(), rect.top() + 2))
                    label_font = QFont("Segoe UI", 7, QFont.Bold)
                    painter.setFont(label_font)
                    metrics = QFontMetrics(label_font)
                    number = self.fade_text(overlap)
                    full = tr("TRANSITION_LABEL").format(number)
                    # Full label does not fit: keep only the number.
                    # Не влезает полная подпись — оставляем только число.
                    if metrics.horizontalAdvance(full) + 12 <= rect.width():
                        label = full
                    elif metrics.horizontalAdvance(number) + 6 <= rect.width():
                        label = number
                    else:
                        label = ""
                    if label:
                        painter.drawText(rect.adjusted(0, 0, 0, -2),
                                         Qt.AlignBottom | Qt.AlignHCenter, label)
        painter.restore()

        if self.marquee is not None:
            box = self.marquee_box()
            painter.setPen(QPen(QColor(RANGE_COLOR), 1, Qt.DashLine))
            painter.setBrush(QColor(127, 212, 255, 40))
            painter.drawRect(box)

        rng = self.get_range()
        if rng:
            x1 = self.timeline_x(rng[0])
            x2 = self.timeline_x(rng[1])
            painter.setPen(Qt.NoPen)
            painter.setBrush(QColor(127, 212, 255, 38))
            painter.drawRect(QRectF(x1, self.RULER_HEIGHT, x2 - x1,
                                    max(0, bottom - self.RULER_HEIGHT)))
            painter.setPen(QPen(QColor(RANGE_COLOR), 2))
            painter.drawLine(QPointF(x1, self.RULER_HEIGHT), QPointF(x1, bottom))
            painter.drawLine(QPointF(x2, self.RULER_HEIGHT), QPointF(x2, bottom))
            if x2 - x1 > 120:
                painter.setFont(QFont("Segoe UI", 8, QFont.Bold))
                painter.setPen(QColor(RANGE_COLOR))
                painter.drawText(QRectF(x1, self.RULER_HEIGHT + 2, x2 - x1, 16),
                                 Qt.AlignCenter,
                                 "{:.2f} – {:.2f} с".format(rng[0], rng[1]))

        # Empty header area below the tracks and the right edge line of the header column down to the bottom.
        # Пустая область заголовков под дорожками и правая линия колонки заголовков до самого низа.
        if bottom < height:
            painter.fillRect(0, bottom, self.TRACK_LABEL_WIDTH, height - bottom, QColor("#1f2329"))
        painter.setPen(QPen(QColor("#5a626d"), 1))
        painter.drawLine(self.TRACK_LABEL_WIDTH - 1, self.RULER_HEIGHT,
                         self.TRACK_LABEL_WIDTH - 1, height)

        if self.content_left - 1 <= start_x <= width:
            painter.setPen(QPen(QColor("#8b95a3"), 1))
            painter.drawLine(QPointF(start_x, self.RULER_HEIGHT),
                             QPointF(start_x, bottom))

        if self.track_drag_index is not None and self.track_drop_index is not None:
            line_y = max(self.RULER_HEIGHT,
                         min(self.RULER_HEIGHT + self.track_drop_index * self.TRACK_HEIGHT
                             - self.vertical_offset, bottom))
            painter.setPen(QPen(QColor(ACCENT), 3))
            painter.drawLine(QPointF(0, line_y), QPointF(width, line_y))
            painter.setBrush(QColor(ACCENT))
            painter.setPen(Qt.NoPen)
            painter.drawPolygon(QPolygonF([QPointF(2, line_y - 6), QPointF(14, line_y),
                                           QPointF(2, line_y + 6)]))
            painter.drawPolygon(QPolygonF([QPointF(width - 2, line_y - 6),
                                           QPointF(width - 14, line_y),
                                           QPointF(width - 2, line_y + 6)]))

        playhead_x = self.timeline_x(self.playhead)
        if playhead_x >= self.content_left - 1:
            painter.setPen(QPen(QColor("#ff6464"), 2))
            painter.drawLine(int(playhead_x), 0, int(playhead_x), bottom)
            painter.setBrush(QColor("#ff6464"))
            painter.setPen(Qt.NoPen)
            painter.drawPolygon(QPolygonF([QPointF(playhead_x - 6, 0),
                                           QPointF(playhead_x + 6, 0),
                                           QPointF(playhead_x, 9)]))

        return

    def _add_button_rect(self, from_right):

            return QRectF(-1000, -1000, 0, 0)

    def applied_effects(self, clip):
        """Effects that can be removed from the clip: [(key, label)]. / Эффекты клипа, которые можно убрать."""
        found = []
        if float(clip.get("fade_in", 0) or 0) > 1e-6:
            found.append(("fade_in", tr("FADE_IN")))
        if float(clip.get("fade_out", 0) or 0) > 1e-6:
            found.append(("fade_out", tr("FADE_OUT")))
        if abs(clip_speed(clip) - 1.0) > 1e-6:
            found.append(("speed", tr("SPEED")))
        motion = clip_motion(clip)
        if motion is not None:
            found.append(("motion", tr("MOTION_SHAKE") if motion["type"] == "shake"
                          else tr("MOTION_WAVE")))
        if clip_blur(clip) >= 0.05:
            found.append(("blur", tr("BLUR")))
        if clip.get("removers"):
            found.append(("removers", tr("REMOVER_SHORT")))
        if clip.get("chroma"):
            found.append(("chroma", tr("GREENSCREEN")))
        for key, label in FILTER_EFFECTS:
            if clip.get(key):
                found.append((key, tr(label)))
        return found

    # Which clip kinds accept which effect when pasting. / Какие типы клипов принимают какой эффект при вставке.
    EFFECT_KINDS = {"fade_in": ("video", "image", "text", "audio"),
                    "fade_out": ("video", "image", "text", "audio"),
                    "speed": ("video", "audio"),
                    "motion": ("video", "image", "text"), "blur": ("video", "image", "text"),
                    "removers": ("video", "image"), "chroma": ("video", "image"),
                    "sharpen": ("video", "image"), "denoise": ("video", "image"),
                    "oldfilm": ("video", "image"), "stabilize": ("video",)}

    def copy_effects(self, clip):
        """Remember the clip's effects for pasting onto other clips. / Запомнить эффекты клипа для вставки в другие клипы."""
        keys = [k for k, _ in self.applied_effects(clip) if k in self.EFFECT_KINDS]
        if not keys:
            return
        self.effects_clipboard = {k: json.loads(json.dumps(clip.get(k, 1.0 if k == "speed" else None)))
                                  for k in keys}
        names = ", ".join(label for k, label in self.applied_effects(clip) if k in self.EFFECT_KINDS)
        self.status_message.emit(tr("EFFECTS_COPIED").format(names))

    def paste_effects(self, anchor):
        """Apply the remembered effects to all selected clips (Ctrl-selection included) and their linked partners.
        Применить запомненные эффекты ко всем выделенным клипам (в том числе Ctrl-выделению) и их связанным парам."""
        if not self.effects_clipboard:
            return
        targets = [c for _, c in self.selected_clips()]
        if not any(c["id"] == anchor["id"] for c in targets):
            targets = [anchor]
        seen = {c["id"] for c in targets}
        for member in list(targets):
            for _, other in link_group(self.tracks, member, only_linked=True):
                if other["id"] not in seen:
                    seen.add(other["id"])
                    targets.append(other)
        self.begin_action()
        changed = 0
        for member in targets:
            kind = member.get("kind")
            done = False
            for key, value in self.effects_clipboard.items():
                if kind not in self.EFFECT_KINDS[key] or value is None:
                    continue
                value = json.loads(json.dumps(value))
                if key == "speed":
                    if is_still(member):
                        continue
                    old = clip_speed(member)
                    value = max(SPEED_MIN, min(SPEED_MAX, float(value)))
                    new_duration = float(member["duration"]) * old / value
                    member["speed"] = value
                    limit = clip_source_limit(member)
                    if limit is not None:
                        new_duration = min(new_duration, limit)
                    member["duration"] = max(0.1, new_duration)
                    for fade_key in ("fade_in", "fade_out"):
                        if float(member.get(fade_key, 0) or 0) > member["duration"]:
                            member[fade_key] = member["duration"]
                elif key in ("fade_in", "fade_out"):
                    member[key] = min(float(value), float(member["duration"]))
                else:
                    member[key] = value
                done = True
            changed += 1 if done else 0
        self.content_changed.emit()
        self.end_action()
        self.update()
        self.status_message.emit(tr("EFFECTS_PASTED").format(changed))

    def remove_effect(self, anchor, key):
        """Remove one effect (or all) from the selected clips. / Убрать эффект (или все) у выделенных клипов."""
        group = [c for _, c in self.selected_clips()]
        if not any(c["id"] == anchor["id"] for c in group):
            group = [anchor]
        # The linked partner (video <-> audio) always gets the same change, so speed / duration stay in sync.
        # Связанная пара (видео <-> аудио) всегда меняется так же, чтобы скорость и длительность совпадали.
        seen = {c["id"] for c in group}
        for member in list(group):
            for _, other in link_group(self.tracks, member, only_linked=True):
                if other["id"] not in seen:
                    seen.add(other["id"])
                    group.append(other)
        keys = [k for k, _ in self.applied_effects(anchor)] if key == "all" else [key]
        self.begin_action()
        for member in group:
            for item in keys:
                if item in ("fade_in", "fade_out", "motion", "blur", "removers", "chroma",
                            "sharpen", "denoise", "stabilize", "oldfilm"):
                    member.pop(item, None)
                elif item == "speed" and abs(clip_speed(member) - 1.0) > 1e-6:
                    new_duration = float(member["duration"]) * clip_speed(member)
                    limit = clip_source_limit(member)
                    if limit is not None:
                        new_duration = min(new_duration, limit)
                    member["speed"] = 1.0
                    member["duration"] = max(0.1, new_duration)
        self.content_changed.emit()
        self.end_action()
        self.update()

    def effect_names(self, clip):
        """Names of the clip's effects (not transitions) for the track label. / Названия эффектов клипа (не переходов) для подписи на дорожке."""
        names = []
        motion = clip_motion(clip)
        if motion is not None:
            names.append(tr("MOTION_SHAKE") if motion["type"] == "shake"
                         else tr("MOTION_WAVE"))
        if clip_blur(clip) >= 0.05:
            names.append(tr("BLUR"))
        if clip.get("removers"):
            names.append(tr("REMOVER_SHORT"))
        if clip.get("chroma"):
            names.append(tr("GREENSCREEN"))
        names.extend(tr(label) for key, label in FILTER_EFFECTS if clip.get(key))
        return names

    TEXT_STYLE_EXCLUDE = ("text", "name", "id", "kind",
                          "start", "duration", "source_in", "source_duration", "path",
                          "link_id", "linked", "level", "place", "fade_in", "fade_out",
                          "transition", "motion", "blur", "speed", "chroma", "removers",
                          "sharpen", "denoise", "stabilize", "oldfilm")

    def copy_text_style(self, clip):
        self.text_style_clipboard = {k: v for k, v in clip.items()
                                     if k not in self.TEXT_STYLE_EXCLUDE
                                     and k in TEXT_STYLE_KEYS}
        self.status_message.emit(tr("TEXT_PROPS_COPIED"))

    def paste_text_style(self, clip):
        style = getattr(self, "text_style_clipboard", None)
        if not style:
            return
        targets = [c for _, c in self.selected_clips() if c.get("kind") == "text"]
        if not any(c["id"] == clip["id"] for c in targets):
            targets = [clip] if clip.get("kind") == "text" else []
        if not targets:
            return
        self.begin_action()
        window = self.window()
        for target in targets:
            target.update(json.loads(json.dumps(style)))
            if hasattr(window, "_text_cache"):
                window._text_cache.pop(target["id"], None)
        self.content_changed.emit()
        self.end_action()
        self.update()
        self.status_message.emit(tr("TEXT_PROPS_PASTED").format(len(targets)))

    def copy_clip_place(self, clip):
        self.place_clipboard = json.loads(json.dumps(clip.get("place") or {}))
        self.status_message.emit(tr("CROP_COPIED"))

    def paste_clip_place(self, clip):
        if not self.place_clipboard:
            return
        kinds = ("video", "image", "text")
        targets = [c for _, c in self.selected_clips() if c.get("kind") in kinds]
        if not any(c["id"] == clip["id"] for c in targets):
            targets = [clip] if clip.get("kind") in kinds else []
        if targets:
            self.window().apply_clip_place([c["id"] for c in targets],
                                           self.place_clipboard)