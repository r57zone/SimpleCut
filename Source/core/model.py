import os
import math
import uuid
from i18n import tr

CONTAINERS = {
    ".mp4": {"label": "CONTAINER_MP4",
             "video": ["H.264", "H.265", "AV1", "MPEG-4"],
             "audio": ["AAC", "MP3", "AC3"], "faststart": True},
    ".mkv": {"label": "CONTAINER_MKV",
             "video": ["H.264", "H.265", "AV1", "VP9", "VP8", "MPEG-4", "MPEG-2"],
             "audio": ["AAC", "MP3", "Opus", "Vorbis", "AC3", "MP2", "PCM", "FLAC"],
             "faststart": False},
    ".webm": {"label": "CONTAINER_WEBM",
              "video": ["VP9", "VP8", "AV1"], "audio": ["Opus", "Vorbis"],
              "faststart": False},
    ".avi": {"label": "CONTAINER_AVI",
             "video": ["H.264", "MPEG-4"], "audio": ["MP3", "AC3", "MP2", "PCM"],
             "faststart": False},
    ".mov": {"label": "CONTAINER_MOV",
             "video": ["H.264", "H.265", "MPEG-4"], "audio": ["AAC", "MP3", "PCM"],
             "faststart": True},
    ".mpg": {"label": "CONTAINER_MPG",
             "video": ["MPEG-2", "MPEG-1"], "audio": ["MP2", "AC3", "MP3"],
             "faststart": False},
}
VIDEO_ENCODERS = {"H.264": "libx264", "H.265": "libx265", "AV1": "libsvtav1",
                  "VP9": "libvpx-vp9", "VP8": "libvpx", "MPEG-4": "mpeg4",
                  "MPEG-2": "mpeg2video", "MPEG-1": "mpeg1video"}
AUDIO_ENCODERS = {"AAC": "aac", "MP3": "libmp3lame", "Opus": "libopus",
                  "Vorbis": "libvorbis", "AC3": "ac3", "MP2": "mp2",
                  "PCM": "pcm_s16le", "FLAC": "flac"}
# Labels shown in lists; the project stores a short key (the first column).
# Подписи в списках; внутри проекта хранится короткий ключ (первый столбец).
VIDEO_CODEC_LABELS = {"H.264": "H.264 / AVC", "H.265": "H.265 / HEVC", "AV1": "AV1",
                      "VP9": "VP9", "VP8": "VP8",
                      "MPEG-4": "MPEG-4 Part 2 (DivX / Xvid)",
                      "MPEG-2": "MPEG-2", "MPEG-1": "MPEG-1"}
LOSSLESS_AUDIO = ("PCM", "FLAC")

VIDEO_CODEC_HINTS = {
    "H.264": "CODECHINT_H264",
    "H.265": "CODECHINT_H265",
    "AV1": "CODECHINT_AV1",
    "VP9": "CODECHINT_VP9",
    "VP8": "CODECHINT_VP8",
    "MPEG-4": "CODECHINT_MPEG4",
    "MPEG-2": "CODECHINT_MPEG2",
    "MPEG-1": "CODECHINT_MPEG1",
}
AUDIO_CODEC_HINTS = {
    "AAC": "ACODECHINT_AAC", "MP3": "ACODECHINT_MP3", "Opus": "ACODECHINT_OPUS",
    "Vorbis": "ACODECHINT_VORBIS", "AC3": "ACODECHINT_AC3", "MP2": "ACODECHINT_MP2",
    "PCM": "ACODECHINT_PCM", "FLAC": "ACODECHINT_FLAC",
}
STILL_KINDS = ("image", "text")
DEFAULT_IMAGE_DURATION = 5.0      # text clips / длительность текстовых клипов
IMAGE_DURATION = 1.0              # default for pictures, changed in the settings / по умолчанию для картинок, меняется в настройках

DROP_MODES = ("asis", "date_asc", "date_desc", "name_asc", "name_desc")


def clip_order_key(clip):
    return (float(clip.get("start", 0.0)), str(clip.get("id", "")))


def clip_geometry(clip):
    start = max(0.0, float(clip.get("start", 0.0)))
    duration = max(0.01, float(clip.get("duration", 0.01)))
    return start, duration, start + duration


def clip_level(clip):
    return max(0.0, min(1.0, float(clip.get("level", 1.0))))


def is_still(clip):
    return clip.get("kind") in STILL_KINDS


SPEED_MIN, SPEED_MAX = 0.1, 16.0
SPEED_PRESETS = (0.25, 0.5, 0.75, 1.0, 1.25, 1.5, 2.0, 3.0, 4.0, 8.0)


def clip_speed(clip):
    """Clip speed: 2.0 is twice as fast (clip is half as long), 0.5 is slow motion. / Скорость клипа: 2.0 — вдвое быстрее (клип вдвое короче), 0.5 — замедление."""
    try:
        value = float(clip.get("speed", 1.0))
    except (TypeError, ValueError):
        value = 1.0
    if is_still(clip):
        return 1.0
    return max(SPEED_MIN, min(SPEED_MAX, value))


def clip_source_limit(clip):
    """Maximum clip duration on the timeline (taking speed into account). / Максимальная длительность клипа на таймлайне (с учётом скорости)."""
    if is_still(clip):
        return None
    return max(0.1, (float(clip.get("source_duration", 0.0))
                     - float(clip.get("source_in", 0.0))) / clip_speed(clip))


def clip_loop_length(clip):
    """Length of one pass of a clip that may be extended by looping (video / audio at normal speed), else None.
    Длина одного прохода клипа, который можно продлить зацикливанием (видео / аудио с обычной скоростью), иначе None."""
    if is_still(clip) or abs(clip_speed(clip) - 1.0) > 1e-6:
        return None
    length = float(clip.get("source_duration", 0.0)) - float(clip.get("source_in", 0.0))
    return length if length >= 0.1 else None


def loop_local_time(clip, local):
    """Time inside the source for a moment `local` seconds after the clip start (wraps around when looping).
    Время внутри источника через `local` секунд после начала клипа (при зацикливании идёт по кругу)."""
    length = clip_loop_length(clip)
    if length is not None and local >= length:
        local = local % length
    return local * clip_speed(clip)


def expand_loops(tracks):
    """Copy of the tracks where every clip longer than its source (normal speed) is replaced by consecutive pieces
    that each play the source once again. Fades stay on the outer edges, a transition on the first piece.
    Копия дорожек, где каждый клип длиннее источника (обычная скорость) заменён подряд идущими кусками, каждый из
    которых снова проигрывает источник. Затухания остаются на внешних краях, переход — на первом куске."""
    import copy
    result = []
    for track in tracks:
        new_clips = []
        for clip in track.get("clips", []):
            length = clip_loop_length(clip)
            if (length is None or clip.get("kind") not in ("video", "audio")
                    or float(clip.get("duration", 0.0)) <= length + 0.01):
                new_clips.append(clip)
                continue
            total = float(clip["duration"])
            count = int(math.ceil(total / length - 1e-9))
            for index in range(count):
                piece = copy.deepcopy(clip)
                piece["start"] = float(clip["start"]) + index * length
                piece["duration"] = min(length, total - index * length)
                if index:
                    piece["id"] = "{}#loop{}".format(clip.get("id", ""), index)
                    piece.pop("fade_in", None)
                    piece.pop("transition", None)
                if index < count - 1:
                    piece.pop("fade_out", None)
                new_clips.append(piece)
        item = dict(track)
        item["clips"] = new_clips
        result.append(item)
    return result


def format_speed(value):
    text = "{:.2f}".format(float(value)).rstrip("0").rstrip(".")
    return text + "x"


def clip_missing(clip):
    if clip.get("kind") == "text":
        return False
    path = clip.get("path", "")
    return not path or not os.path.isfile(path)


def missing_files(tracks):
    result = []
    for track in tracks:
        for clip in track.get("clips", []):
            if clip_missing(clip):
                path = clip.get("path", "")
                if path and path not in result:
                    result.append(path)
    return result


def trim_tracks_to_range(tracks, start, end):
    """Copies of tracks and clips trimmed to the range [start, end].
    Копии дорожек и клипов, обрезанные по диапазону [start, end].

    Fades are shortened together with the cut-off edges, source_in
    is shifted, so the piece is assembled exactly like the visible fragment.
    Затухания укорачиваются вместе с отрезанными краями, source_in
    сдвигается, поэтому кусок собирается точно как видимый фрагмент.
    """
    start = max(0.0, float(start))
    end = max(start + 0.05, float(end))
    result = []
    for track in tracks:
        new_track = dict(track)
        clips = []
        for clip in track.get("clips", []):
            c_start, c_dur, c_end = clip_geometry(clip)
            overlap = min(c_end, end) - max(c_start, start)
            if overlap < 0.01:
                continue
            front = max(0.0, start - c_start)
            back = max(0.0, c_end - end)
            item = dict(clip)
            item["start"] = max(c_start, start) - start
            item["duration"] = overlap
            item["source_in"] = float(clip.get("source_in", 0.0)) + front * clip_speed(clip)
            fade_in = float(clip.get("fade_in", 0.0)) - front
            fade_out = float(clip.get("fade_out", 0.0)) - back
            if fade_in > 0.005:
                item["fade_in"] = min(fade_in, overlap)
            else:
                item.pop("fade_in", None)
            if fade_out > 0.005:
                item["fade_out"] = min(fade_out, overlap)
            else:
                item.pop("fade_out", None)
            clips.append(item)
        new_track["clips"] = clips
        result.append(new_track)
    return result


def default_color_correction():
    return {"brightness": 0.0, "contrast": 1.0, "saturation": 1.0}


def clip_color_correction(clip):
    cc = clip.get("color_correction")
    if not isinstance(cc, dict):
        return default_color_correction()
    return {
        "brightness": max(-1.0, min(1.0, float(cc.get("brightness", 0.0)))),
        "contrast": max(0.0, min(3.0, float(cc.get("contrast", 1.0)))),
        "saturation": max(0.0, min(3.0, float(cc.get("saturation", 1.0))))
    }


def color_correction_active(cc):
    if not cc:
        return False
    return (abs(cc.get("brightness", 0.0)) > 0.01
            or abs(cc.get("contrast", 1.0) - 1.0) > 0.01
            or abs(cc.get("saturation", 1.0) - 1.0) > 0.01)


def default_place(kind, src_w=0, src_h=0, project_w=16, project_h=9):
    if kind == "text":
        return {"x": 0.0, "y": 0.0, "w": 1.0, "h": 1.0, "free": False,
                "crop": [0, 0, 0, 0], "crop_on": False}
    project_ratio = float(project_w) / float(project_h)
    if src_w > 0 and src_h > 0:
        source_ratio = float(src_w) / float(src_h)
        # "Fit": aspect ratio is preserved, the whole clip is centered in the frame
        # (9:16 in 16:9 gets margins on the sides). Scale/stretch is manual.
        # «Вписать»: пропорции сохраняются, клип целиком по центру кадра
        # (9:16 в 16:9 получает поля по бокам). Масштаб/растяжение — вручную.
        if source_ratio > project_ratio:
            w, h = 1.0, project_ratio / source_ratio
        else:
            h, w = 1.0, source_ratio / project_ratio
        return {"x": (1.0 - w) / 2.0, "y": (1.0 - h) / 2.0, "w": w, "h": h,
                "free": False, "crop": [0, 0, 0, 0], "crop_on": False}
    return {"x": 0.0, "y": 0.0, "w": 1.0, "h": 1.0, "free": False,
            "crop": [0, 0, 0, 0], "crop_on": False}


def _norm_crop_list(crop):
    crop = list(crop or [0, 0, 0, 0])
    while len(crop) < 4:
        crop.append(0.0)
    cl = max(0.0, min(1.0, float(crop[0])))
    ct = max(0.0, min(1.0, float(crop[1])))
    cr = max(0.0, min(1.0, float(crop[2])))
    cb = max(0.0, min(1.0, float(crop[3])))
    if cl + cr > 0.95:
        k = 0.95 / max(0.001, cl + cr)
        cl, cr = cl * k, cr * k
    if ct + cb > 0.95:
        k = 0.95 / max(0.001, ct + cb)
        ct, cb = ct * k, cb * k
    return [cl, ct, cr, cb]


def clip_place(clip, src_w=0, src_h=0, project_w=16, project_h=9):
    place = clip.get("place")
    if isinstance(place, dict) and all(k in place for k in ("x", "y", "w", "h")):
        return {"x": float(place["x"]), "y": float(place["y"]),
                "w": max(0.01, float(place["w"])), "h": max(0.01, float(place["h"])),
                "free": bool(place.get("free", False)),
                "crop": _norm_crop_list(place.get("crop", [0, 0, 0, 0])),
                "crop_on": bool(place.get("crop_on", False)),
                "rotate": float(place.get("rotate", 0.0) or 0.0),
                "turn": place_turn(place)}
    return default_place(clip.get("kind"), src_w, src_h, project_w, project_h)


def place_turn(place):
    """Orientation of the clip: 0, 90, 180 or 270 degrees clockwise, applied before crop, size and filters.
    Ориентация клипа: 0, 90, 180 или 270 градусов по часовой, применяется до обрезки, размера и фильтров."""
    try:
        return int(round(float((place or {}).get("turn", 0) or 0) / 90.0)) % 4 * 90
    except (TypeError, ValueError):
        return 0


def turned_size(place, size):
    """Picture size (w, h) after the orientation turn. / Размер картинки (w, h) после поворота ориентации."""
    w, h = size
    return (h, w) if place_turn(place) in (90, 270) else (w, h)


def turn_place(place, delta, project_w, project_h):
    """New placement after turning the picture by delta degrees (multiple of 90, clockwise).
    The frame turns around its centre (width and height swap in pixels), the crop margins turn with the picture,
    and a frame that no longer fits is scaled down (never up) around its centre.
    Новое положение после поворота картинки на delta градусов (кратно 90, по часовой). Рамка поворачивается вокруг
    центра (ширина и высота меняются местами в пикселях), поля обрезки поворачиваются вместе с картинкой,
    а не поместившаяся рамка уменьшается (но не увеличивается) вокруг центра."""
    steps = int(round(float(delta) / 90.0)) % 4
    new = dict(place)
    new["turn"] = (place_turn(place) + steps * 90) % 360
    if steps == 0:
        return new
    crop = _norm_crop_list(place.get("crop", [0, 0, 0, 0]))
    for _ in range(steps):
        cl, ct, cr, cb = crop
        crop = [cb, cl, ct, cr]        # clockwise: bottom -> left, left -> top, top -> right, right -> bottom
    new["crop"] = crop
    if steps in (1, 3):
        pw, ph = float(project_w), float(project_h)
        cx = place["x"] + place["w"] / 2.0
        cy = place["y"] + place["h"] / 2.0
        w = place["h"] * ph / pw
        h = place["w"] * pw / ph
        k = min(1.0, 1.0 / max(1e-6, w), 1.0 / max(1e-6, h))
        w, h = w * k, h * k
        new["x"], new["y"], new["w"], new["h"] = cx - w / 2.0, cy - h / 2.0, w, h
    return new


def fit_place_to_canvas(place):
    """Scales the frame (aspect ratio kept) so that it fills the whole canvas, centred.
    Масштабирует рамку (пропорции сохраняются) на весь кадр проекта, по центру."""
    new = dict(place)
    w, h = max(1e-6, float(place["w"])), max(1e-6, float(place["h"]))
    k = min(1.0 / w, 1.0 / h)
    w, h = w * k, h * k
    new["x"], new["y"], new["w"], new["h"] = (1.0 - w) / 2.0, (1.0 - h) / 2.0, w, h
    return new


def fill_place_to_canvas(place):
    """Scales the frame (aspect ratio kept, centred on the canvas) until it covers the whole canvas;
    the overhanging part lies outside the project frame and is cut off. Returns None if it already covers it.
    Масштабирует рамку (пропорции сохраняются, по центру кадра), пока она не покроет весь кадр проекта;
    выступающая часть лежит за кадром и обрезается. None, если рамка уже покрывает кадр."""
    w, h = max(1e-6, float(place["w"])), max(1e-6, float(place["h"]))
    k = max(1.0 / w, 1.0 / h)
    if k <= 1.0001:
        return None
    new = dict(place)
    w, h = w * k, h * k
    new["x"], new["y"], new["w"], new["h"] = (1.0 - w) / 2.0, (1.0 - h) / 2.0, w, h
    return new


def place_from_pan_crop(pc, src_w, src_h, project_ratio):
    pc = pc or {}
    if src_w <= 0 or src_h <= 0:
        return None
    aspect = float(pc.get("aspect") or 0.0) or float(project_ratio)
    zoom = max(0.2, min(8.0, float(pc.get("zoom", 1.0))))
    base_w = min(float(src_w), float(src_h) * aspect)
    base_h = base_w / aspect
    win_w = base_w / zoom
    win_h = base_h / zoom
    if win_w <= 0 or win_h <= 0:
        return None
    left = (src_w - win_w) * max(0.0, min(1.0, float(pc.get("cx", 0.5))))
    top = (src_h - win_h) * max(0.0, min(1.0, float(pc.get("cy", 0.5))))
    return {"x": -left / win_w, "y": -top / win_h,
            "w": src_w / win_w, "h": src_h / win_h, "free": True,
            "crop": [0, 0, 0, 0], "crop_on": False}


MOTIONS = ("shake", "wave")
MOTION_DEFAULTS = {"shake": {"speed": 1.0, "amount": 1.5},   # amount: % of frame / % кадра
                   "wave": {"speed": 0.5, "amount": 3.0}}    # amount: degrees / градусы


# Text clip styling properties (without text and position), for copying.
# Свойства оформления текстового клипа (без текста и положения) — для копирования.
# Position (x, y, w, h, placement) is copied too. / Положение (x, y, w, h, placement) тоже копируется.
TEXT_STYLE_KEYS = ("font", "size", "bold", "italic", "color", "outline", "outline_color",
                   "background", "bg_color", "bg_alpha", "bg_round", "bg_radius", "bg_pad", "bg_pad_x",
                   "bg_pad_y", "shadow", "shadow_color", "shadow_alpha", "shadow_dx",
                   "shadow_dy", "shadow_size", "align", "x", "y", "w", "h", "placement",
                   "snap_grid", "anim", "anim_duration")

# Text animations (played once at the start of the clip). / Анимации текста (один раз в начале клипа).
TEXT_ANIMS = ("none", "typewriter", "fade_up", "pop", "jump", "words")
TEXT_ANIM_LABELS = {"none": "TEXT_ANIM_NONE", "typewriter": "TEXT_ANIM_TYPEWRITER",
                    "fade_up": "TEXT_ANIM_FADE_UP", "pop": "TEXT_ANIM_POP",
                    "jump": "TEXT_ANIM_JUMP", "words": "TEXT_ANIM_WORDS"}
TEXT_ANIM_DEFAULT_DURATION = 1.2


def text_anim(clip):
    """(kind, duration) of the animation or (None, 0). / (вид, длительность) анимации или (None, 0)."""
    kind = str((clip or {}).get("anim", "none") or "none")
    if kind not in TEXT_ANIMS or kind == "none":
        return None, 0.0
    try:
        duration = float(clip.get("anim_duration", TEXT_ANIM_DEFAULT_DURATION))
    except (TypeError, ValueError):
        duration = TEXT_ANIM_DEFAULT_DURATION
    return kind, max(0.1, min(10.0, duration))


def _ease_out_cubic(p):
    return 1.0 - (1.0 - p) ** 3


def _ease_out_back(p, overshoot=2.2):
    q = p - 1.0
    return 1.0 + (overshoot + 1.0) * q ** 3 + overshoot * q ** 2


def text_anim_state(kind, index, count, t, duration):
    """State of unit `index` of `count` at time t: (opacity, shift in font heights (+ down), scale).
    Состояние элемента `index` из `count` в момент t: (прозрачность, сдвиг в высотах шрифта (+ вниз), масштаб)."""
    if kind is None:
        return 1.0, 0.0, 1.0
    count = max(1, int(count))
    unit = max(0.12, duration * {"typewriter": 0.12, "pop": 0.55}.get(kind, 0.4))
    unit = min(unit, duration)
    start = index * (duration - unit) / float(max(1, count - 1)) if count > 1 else 0.0
    p = max(0.0, min(1.0, (t - start) / unit))
    if kind == "typewriter":
        return (1.0 if t >= start else 0.0), 0.0, 1.0
    if kind == "fade_up":
        e = _ease_out_cubic(p)
        return e, (1.0 - e) * 0.45, 1.0
    if kind == "pop":
        # Springy pop: the letter grows from nothing, overshoots a little, swings back and settles,
        # rising from slightly below while it does so. / Пружинистое появление: буква вырастает из ничего,
        # слегка перелетает, возвращается и успокаивается, поднимаясь чуть снизу.
        if p <= 0.0:
            return 0.0, 0.0, 0.0
        spring = 1.0 if p >= 1.0 else 1.0 - math.exp(-6.0 * p) * math.cos(2.0 * math.pi * 1.25 * p)
        return min(1.0, p * 6.0), (1.0 - spring) * 0.3, max(0.0, spring)
    if kind == "jump":
        # The text is visible from the start; each letter hops up and lands again.
        # Текст виден с самого начала; каждая буква подпрыгивает и приземляется.
        hop = math.sin(math.pi * p) if 0.0 < p < 1.0 else 0.0
        return 1.0, -0.45 * hop, 1.0 + 0.12 * hop
    if kind == "words":
        e = _ease_out_cubic(p)
        return e, (1.0 - e) * 0.6, 1.0
    return 1.0, 0.0, 1.0


def text_layout(content, kind, width, advance, line_height, align="center"):
    """Splits wrapped text into animation units (letters, or words for "words").
    Returns (units, total_height); unit = (text, x, line index); x is relative to the box left edge.
    `advance(text)` is the text width in pixels. Разбивает перенесённый текст на элементы анимации
    (буквы, для «words» — слова). Возвращает (units, общая высота); x — от левого края рамки."""
    lines = []
    for paragraph in str(content).split("\n"):
        words = paragraph.split(" ")
        current = ""
        for word in words:
            trial = word if not current else current + " " + word
            if current and advance(trial) > width:
                lines.append(current)
                current = word
            else:
                current = trial
        lines.append(current)
    units = []
    for number, line in enumerate(lines):
        total = advance(line)
        if align == "left":
            origin = 0.0
        elif align == "right":
            origin = width - total
        else:
            origin = (width - total) / 2.0
        if kind == "words":
            position = 0
            for word in line.split(" "):
                if word:
                    units.append((word, origin + advance(line[:position]), number))
                position += len(word) + 1
        else:
            for position, char in enumerate(line):
                if char != " ":
                    units.append((char, origin + advance(line[:position]), number))
    return units, len(lines) * line_height

BLUR_MAX = 100.0

REMOVER_TYPES = ("solid", "blur", "xy", "pixelate")


def default_remover(kind="solid", x=0.4, y=0.4, w=0.2, h=0.2):
    """New object-remover region (fractions of the source frame). / Новая область удаления объекта (доли кадра)."""
    return {"type": kind, "x": x, "y": y, "w": w, "h": h, "color": "#000000", "alpha": 1.0,
            "blur": 20.0, "mix": 0.5, "xy_blur": False, "block": 16,
            "xs": "both", "ys": "both"}


def default_chroma():
    """Green screen defaults (tolerance / softness / spill in percent). / Значения по умолчанию для хромакея (допуск / мягкость / засветка в процентах)."""
    return {"color": "#00ff00", "tolerance": 30, "softness": 10, "despill": 30}


def clip_chroma(clip):
    """Valid green screen settings of a clip or None. / Допустимые настройки хромакея клипа или None."""
    item = clip.get("chroma")
    if not isinstance(item, dict):
        return None
    try:
        color = str(item.get("color", "#00ff00"))
        if len(color) != 7 or not color.startswith("#"):
            color = "#00ff00"
        int(color[1:], 16)
        return {"color": color,
                "tolerance": max(1, min(100, int(item.get("tolerance", 30)))),
                "softness": max(0, min(100, int(item.get("softness", 10)))),
                "despill": max(0, min(100, int(item.get("despill", 30))))}
    except (TypeError, ValueError):
        return None


SHARPEN_METHODS = ("unsharp", "cas")
DENOISE_METHODS = ("hqdn3d", "nlmeans", "atadenoise")
STABILIZE_METHODS = ("vidstab", "deshake")


def _num(item, key, default, low, high, kind=int):
    """Number from a settings dict, limited to a range. / Число из словаря настроек, ограниченное диапазоном."""
    try:
        return max(low, min(high, kind(item.get(key, default))))
    except (TypeError, ValueError):
        return default


def default_sharpen():
    """Sharpen defaults (amount in percent, radius in pixels). / Резкость по умолчанию (сила в процентах, радиус в пикселях)."""
    return {"method": "unsharp", "amount": 100, "radius": 2}


def clip_sharpen(clip):
    """Valid sharpen settings of a clip or None. / Допустимые настройки резкости клипа или None."""
    item = clip.get("sharpen")
    if not isinstance(item, dict):
        return None
    method = item.get("method", "unsharp")
    if method not in SHARPEN_METHODS:
        method = "unsharp"
    return {"method": method,
            "amount": _num(item, "amount", 100, 1, 300 if method == "unsharp" else 100),
            "radius": _num(item, "radius", 2, 1, 6)}


OLDFILM_KEYS = ("bleed", "soften", "noise", "lines", "fade", "jitter")


def default_oldfilm():
    """"Old film" (VHS look) defaults, every value 0..100 %. / «Старая плёнка» (look VHS) по умолчанию, каждое значение 0..100 %."""
    # "streaks": optional VHS tracking streaks, off by default / «streaks»: необязательные полосы VHS, по умолчанию выключены
    return {"bleed": 45, "soften": 35, "noise": 35, "lines": 35, "fade": 40, "jitter": 5, "streaks": 0}


def clip_oldfilm(clip):
    """Valid "old film" settings of a clip or None. / Допустимые настройки «старой плёнки» клипа или None."""
    item = clip.get("oldfilm")
    if not isinstance(item, dict):
        return None
    base = default_oldfilm()
    values = {key: _num(item, key, base[key], 0, 100) for key in OLDFILM_KEYS}
    values["streaks"] = 1 if item.get("streaks") else 0
    return values


def default_denoise():
    """Denoise defaults (strength / temporal strength in percent). / Шумоподавление по умолчанию (сила / временная сила в процентах)."""
    return {"method": "hqdn3d", "strength": 20, "temporal": 30}


def clip_denoise(clip):
    """Valid denoise settings of a clip or None. / Допустимые настройки шумоподавления клипа или None."""
    item = clip.get("denoise")
    if not isinstance(item, dict):
        return None
    method = item.get("method", "hqdn3d")
    if method not in DENOISE_METHODS:
        method = "hqdn3d"
    return {"method": method, "strength": _num(item, "strength", 20, 1, 100),
            "temporal": _num(item, "temporal", 30, 0, 100)}


def default_stabilize():
    """Stabilisation defaults for both algorithms. / Стабилизация: значения по умолчанию для обоих алгоритмов."""
    return {"method": "vidstab",
            "shakiness": 5, "accuracy": 9, "smoothing": 15, "optzoom": 1, "zoom": 0,
            "border": "keep", "interpol": "bicubic", "tripod": False,
            "rx": 16, "ry": 16, "edge": "mirror", "blocksize": 8, "contrast": 125}


def clip_stabilize(clip):
    """Valid stabilisation settings of a clip or None. / Допустимые настройки стабилизации клипа или None."""
    item = clip.get("stabilize")
    if not isinstance(item, dict):
        return None
    base = default_stabilize()
    method = item.get("method", "vidstab")
    result = {"method": method if method in STABILIZE_METHODS else "vidstab",
              "shakiness": _num(item, "shakiness", 5, 1, 10),
              "accuracy": _num(item, "accuracy", 9, 1, 15),
              "smoothing": _num(item, "smoothing", 15, 0, 100),
              "optzoom": _num(item, "optzoom", 1, 0, 2),
              "zoom": _num(item, "zoom", 0, -50, 50),
              "border": item.get("border") if item.get("border") in ("keep", "black") else "keep",
              "interpol": item.get("interpol") if item.get("interpol") in (
                  "linear", "bilinear", "bicubic") else base["interpol"],
              "tripod": bool(item.get("tripod", False)),
              # deshake accepts only multiples of 16 / deshake принимает только кратные 16
              "rx": _num(item, "rx", 16, 0, 64) // 16 * 16 if _num(item, "rx", 16, 0, 64) % 16 < 8
              else _num(item, "rx", 16, 0, 64) // 16 * 16 + 16,
              "ry": _num(item, "ry", 16, 0, 64) // 16 * 16 if _num(item, "ry", 16, 0, 64) % 16 < 8
              else _num(item, "ry", 16, 0, 64) // 16 * 16 + 16,
              "edge": item.get("edge") if item.get("edge") in (
                  "blank", "original", "clamp", "mirror") else "mirror",
              "blocksize": _num(item, "blocksize", 8, 4, 128),
              "contrast": _num(item, "contrast", 125, 1, 255)}
    result["accuracy"] = max(result["accuracy"], result["shakiness"])
    return result


def clip_removers(clip):
    """Valid remover regions of a clip. / Допустимые области удаления объектов клипа."""
    result = []
    for item in clip.get("removers", []) or []:
        try:
            kind = item.get("type", "solid")
            if kind not in REMOVER_TYPES:
                continue
            x = max(0.0, min(0.99, float(item.get("x", 0.0))))
            y = max(0.0, min(0.99, float(item.get("y", 0.0))))
            w = max(0.005, min(1.0 - x, float(item.get("w", 0.1))))
            h = max(0.005, min(1.0 - y, float(item.get("h", 0.1))))
            color = str(item.get("color", "#000000"))
            if len(color) != 7 or not color.startswith("#"):
                color = "#000000"
            result.append({"type": kind, "x": x, "y": y, "w": w, "h": h, "color": color,
                           "alpha": max(0.0, min(1.0, float(item.get("alpha", 1.0)))),
                           "blur": max(0.0, min(BLUR_MAX, float(item.get("blur", 20.0)))),
                           "mix": max(0.0, min(1.0, float(item.get("mix", 0.5)))),
                           "xy_blur": bool(item.get("xy_blur", False)),
                           "block": max(2, min(200, int(item.get("block", 16)))),
                           "xs": item.get("xs") if item.get("xs") in ("both", "left", "right") else "both",
                           "ys": item.get("ys") if item.get("ys") in ("both", "top", "bottom") else "both"})
        except (TypeError, ValueError, AttributeError):
            continue
    return result


def clip_blur(clip):
    """Clip blur strength (0 is off); units are pixels of a 1080p frame. / Сила размытия клипа (0 — выключено); единицы — пиксели кадра 1080p."""
    try:
        return max(0.0, min(BLUR_MAX, float(clip.get("blur", 0.0) or 0.0)))
    except (TypeError, ValueError):
        return 0.0


def clip_motion(clip):
    """Clip motion effect («Wackeln» / «Welle») or None. / Эффект движения клипа («Wackeln» / «Welle») или None."""
    motion = clip.get("motion")
    if not isinstance(motion, dict) or motion.get("type") not in MOTIONS:
        return None
    base = MOTION_DEFAULTS[motion["type"]]
    try:
        speed = max(0.05, min(20.0, float(motion.get("speed", base["speed"]))))
        amount = max(0.05, min(45.0, float(motion.get("amount", base["amount"]))))
    except (TypeError, ValueError):
        return None
    return {"type": motion["type"], "speed": speed, "amount": amount}


SHAKE_FREQ = ((5.3, 0.0), (11.7, 1.3), (6.1, 0.7), (13.3, 2.1))


def motion_scale(motion, rect_w_px, rect_h_px):
    """Clip zoom that hides the edges during shake/sway. / Увеличение клипа, скрывающее края при тряске/качании."""
    if motion is None:
        return 1.0
    if motion["type"] == "shake":
        return 1.0 + 2.0 * motion["amount"] / 100.0
    angle = math.radians(motion["amount"])
    ratio = max(rect_w_px, rect_h_px) / float(max(1.0, min(rect_w_px, rect_h_px)))
    return math.cos(angle) + ratio * math.sin(angle)


def motion_at(motion, tau):
    """(angle in degrees, X shift, Y shift) as fractions of the frame at time tau from
    the clip start. The same formulas as in the FFmpeg expressions.
    (угол в градусах, сдвиг по X, сдвиг по Y) в долях кадра в момент tau от
    начала клипа. Те же формулы, что в выражениях FFmpeg."""
    if motion is None:
        return 0.0, 0.0, 0.0
    s = motion["speed"]
    if motion["type"] == "wave":
        return motion["amount"] * math.sin(2 * math.pi * s * tau), 0.0, 0.0
    a = motion["amount"] / 100.0
    (f1, p1), (f2, p2), (f3, p3), (f4, p4) = SHAKE_FREQ
    dx = a * (math.sin(2 * math.pi * s * f1 * tau + p1)
              + 0.6 * math.sin(2 * math.pi * s * f2 * tau + p2)) / 1.6
    dy = a * (math.sin(2 * math.pi * s * f3 * tau + p3)
              + 0.6 * math.sin(2 * math.pi * s * f4 * tau + p4)) / 1.6
    return 0.0, dx, dy


def place_rect_pixels(place, width, height):
    return (int(round(place["x"] * width)), int(round(place["y"] * height)),
            max(2, int(round(place["w"] * width))),
            max(2, int(round(place["h"] * height))))


def clip_transition_durations(track, clip):
    start, duration, end = clip_geometry(clip)
    key = clip_order_key(clip)
    fade_in = fade_out = 0.0
    for other in track.get("clips", []):
        if other is clip or other.get("id") == clip.get("id"):
            continue
        o_start, _, o_end = clip_geometry(other)
        overlap = min(end, o_end) - max(start, o_start)
        if overlap < 0.01:
            continue
        if clip_order_key(other) < key:
            fade_in = max(fade_in, overlap)
        else:
            fade_out = max(fade_out, overlap)
    return min(fade_in, duration), min(fade_out, duration)


TRANSITIONS = ("dissolve", "wipe", "push", "zoom", "glitch")
TRANSITION_LABEL_KEYS = {"dissolve": "TR_DISSOLVE", "wipe": "TR_WIPE", "push": "TR_PUSH",
                         "zoom": "TR_ZOOM", "glitch": "TR_GLITCH"}
_DEFAULT_TRANSITION = ["dissolve"]


def set_default_transition(kind):
    _DEFAULT_TRANSITION[0] = kind if kind in TRANSITIONS else "dissolve"


def default_transition():
    return _DEFAULT_TRANSITION[0]


def distribute_evenly(clips, overlap=0.0):
    """Place still pictures one after another with equal durations between the start of the first and the end of
    the last one (sorted by their position on the timeline). With overlap > 0 neighbours overlap by that time (a
    transition between them, none at the ends); the whole span stays the same. Returns the overlap actually used.
    Раскладывает картинки друг за другом с равной длительностью от начала первой до конца последней (в порядке
    их положения на таймлайне). При overlap > 0 соседние перекрываются на это время (переход между ними, на краях
    нет); весь промежуток остаётся прежним. Возвращает фактически использованный нахлёст."""
    ordered = sorted(clips, key=clip_order_key)
    count = len(ordered)
    if count < 2:
        return 0.0
    begin = min(clip_geometry(c)[0] for c in ordered)
    finish = max(clip_geometry(c)[2] for c in ordered)
    span = finish - begin
    # An overlap may take at most a half of one picture: d <= span / (count + 1).
    # Нахлёст не больше половины картинки: d <= span / (count + 1).
    overlap = max(0.0, min(float(overlap), span / (count + 1.0)))
    each = (span + (count - 1) * overlap) / count
    for index, clip in enumerate(ordered):
        clip["start"] = begin + index * (each - overlap)
        clip["duration"] = each
        if overlap > 0:
            clip.pop("transition", None)    # the default transition applies / действует переход по умолчанию
    return overlap


def clip_transition_kind(clip):
    """The transition effect is stored on the incoming (later) clip; if not set,
    the default transition from settings applies.
    Эффект перехода хранится у входящего (позднего) клипа; если не задан,
    действует переход по умолчанию из настроек."""
    kind = clip.get("transition")
    return kind if kind in TRANSITIONS else _DEFAULT_TRANSITION[0]


def clip_video_fades(track, clip):
    auto_in, auto_out = clip_transition_durations(track, clip)
    _, duration, _ = clip_geometry(clip)
    fade_in = max(float(clip.get("fade_in", 0.0)), auto_in)
    fade_out = 0.0 if auto_out >= 0.01 else float(clip.get("fade_out", 0.0))
    return min(fade_in, duration), min(fade_out, duration)


def clip_audio_fades(track, clip):
    auto_in, auto_out = clip_transition_durations(track, clip)
    _, duration, _ = clip_geometry(clip)
    return (min(max(float(clip.get("fade_in", 0.0)), auto_in), duration),
            min(max(float(clip.get("fade_out", 0.0)), auto_out), duration))


def fade_gain(local, duration, fade_in, fade_out, equal_power=False):
    def curve(t):
        t = max(0.0, min(1.0, t))
        return math.sin(t * math.pi / 2.0) if equal_power else t

    gain = 1.0
    if fade_in >= 0.01:
        gain *= curve(local / fade_in)
    if fade_out >= 0.01:
        gain *= curve((duration - local) / fade_out)
    return max(0.0, min(1.0, gain))


def split_fades(clip, cut):
    duration = max(0.01, float(clip.get("duration", 0.01)))
    return (min(float(clip.get("fade_in", 0.0)), cut),
            min(float(clip.get("fade_out", 0.0)), max(0.0, duration - cut)))


def link_group(tracks, clip, only_linked=False):
    lid = clip.get("link_id")
    result = []
    for ti, track in enumerate(tracks):
        for other in track.get("clips", []):
            if other.get("id") == clip.get("id"):
                result.append((ti, other))
            elif lid and other.get("link_id") == lid:
                if not only_linked or (other.get("linked", True)
                                       and clip.get("linked", True)):
                    result.append((ti, other))
    return result


def new_track(track_type, number):
    name = tr("TRACK_VIDEO_NAME") if track_type == "video" else tr("TRACK_AUDIO_NAME")
    track = {"id": str(uuid.uuid4()), "name": name.format(number),
             "type": track_type, "clips": [], "volume": 1.0, "opacity": 1.0}
    if track_type == "video":
        track["visible"] = True
    else:
        track["muted"] = False
    return track


def to_project_path(path, project_dir):
    if not path:
        return ""
    absolute = os.path.abspath(path)
    if project_dir:
        base = os.path.abspath(project_dir)
        try:
            if os.path.commonpath([base, absolute]) == base:
                return os.path.relpath(absolute, base).replace("\\", "/")
        except (ValueError, OSError):
            pass
    return absolute


def from_project_path(path, project_dir):
    if not path:
        return ""
    if os.path.isabs(path):
        return os.path.normpath(path)
    base = os.path.abspath(project_dir or os.getcwd())
    return os.path.normpath(os.path.join(base, str(path).replace("/", os.sep)))


def resolve_media_path(path, project_dir):
    candidate = from_project_path(path, project_dir)
    if candidate and os.path.isfile(candidate):
        return candidate
    name = os.path.basename(str(path or ""))
    if name and project_dir:
        base = os.path.abspath(project_dir)
        for folder in (base, os.path.join(base, "media"), os.path.join(base, "assets")):
            guess = os.path.join(folder, name)
            if os.path.isfile(guess):
                return guess
    return candidate


def default_settings():
    return {"width": 1920, "height": 1080, "fps": 30.0,
            "container": ".mp4", "video_codec": "H.264",
            "rate_mode": "vbr", "video_bitrate": 10000, "video_max_bitrate": 14000,
            "audio_codec": "AAC", "audio_sample_rate": 48000,
            "audio_bitrate": 192, "audio_channels": 2, "encoder_preset": "medium"}


def normalize_settings(data):
    settings = default_settings()
    if not isinstance(data, dict):
        return settings
    try:
        settings["width"] = max(16, int(data.get("width", 1920)) // 2 * 2)
        settings["height"] = max(16, int(data.get("height", 1080)) // 2 * 2)
        settings["fps"] = min(240.0, max(1.0, float(data.get("fps", 30.0))))
        settings["container"] = data.get("container", ".mp4")
        settings["video_codec"] = data.get("video_codec", data.get("codec", "H.264"))
        settings["rate_mode"] = data.get("rate_mode", "vbr")
        settings["video_bitrate"] = max(100, int(data.get("video_bitrate", 10000)))
        settings["video_max_bitrate"] = max(
            settings["video_bitrate"],
            int(data.get("video_max_bitrate", settings["video_bitrate"] * 1.4)))
        settings["audio_codec"] = data.get("audio_codec", "AAC")
        settings["audio_sample_rate"] = int(data.get("audio_sample_rate", 48000))
        settings["audio_bitrate"] = max(16, int(data.get("audio_bitrate", 192)))
        settings["audio_channels"] = 1 if int(data.get("audio_channels", 2)) == 1 else 2
        settings["encoder_preset"] = data.get("encoder_preset", "medium")
    except (TypeError, ValueError):
        pass
    if settings["container"] not in CONTAINERS:
        settings["container"] = ".mp4"
    info = CONTAINERS[settings["container"]]
    if settings["video_codec"] not in info["video"]:
        settings["video_codec"] = info["video"][0]
    if settings["audio_codec"] not in info["audio"]:
        settings["audio_codec"] = info["audio"][0]
    if settings["rate_mode"] not in ("cbr", "vbr"):
        settings["rate_mode"] = "vbr"
    if settings["encoder_preset"] not in ("ultrafast", "veryfast", "fast",
                                          "medium", "slow"):
        settings["encoder_preset"] = "medium"
    return settings


def fps_rational(value):
    v = float(value)
    for known, text in ((23.976, "24000/1001"), (29.97, "30000/1001"),
                        (59.94, "60000/1001"), (119.88, "120000/1001")):
        if abs(v - known) < 0.01:
            return text
    if abs(v - round(v)) < 0.001:
        return str(int(round(v)))
    return "{:.6f}".format(v).rstrip("0").rstrip(".")


def format_timecode(seconds, fps):
    """HH:MM:SS:FF, the last part is the frame number within the second (0..fps-1).
    For 29.97 and 59.94 we count by the nominal 30 and 60 (no drop-frame).
    ЧЧ:ММ:СС:КК — последняя часть номер кадра внутри секунды (0..fps-1).
    Для 29,97 и 59,94 считаем по номинальным 30 и 60 (без drop-frame)."""
    nominal = max(1, int(round(float(fps))))
    total = int(max(0.0, float(seconds)) * float(fps) + 1e-6)
    whole, frame = divmod(total, nominal)
    return "{:02d}:{:02d}:{:02d}:{:02d}".format(
        whole // 3600, (whole // 60) % 60, whole % 60, frame)


def format_duration(seconds, fps):
    """Transition duration: under a second, a frame count ("10"); from a second up,
    a time ("00:01", with frames "00:01:15" if present).
    Длительность перехода: до секунды — число кадров («10»), от секунды —
    время («00:01», с кадрами «00:01:15», если они есть)."""
    nominal = max(1, int(round(float(fps))))
    total = int(round(max(0.0, float(seconds)) * float(fps)))
    if total < nominal:
        return str(total)
    whole, frame = divmod(total, nominal)
    text = "{:02d}:{:02d}".format(whole // 60, whole % 60)
    return text if frame == 0 else text + ":{:02d}".format(frame)


def parse_float_text(text, fallback):
    text = str(text).strip().replace(",", ".")
    number = ""
    for char in text:
        if char.isdigit() or (char == "." and "." not in number):
            number += char
        elif number:
            break
    try:
        return float(number) if number else fallback
    except ValueError:
        return fallback

def _natural_key(text):
    import re as _re
    return [int(part) if part.isdigit() else part for part in _re.split(r"(\d+)", text.lower())]


def sort_dropped_paths(paths, mode):
    """Order of files dropped on the timeline. asis = as delivered; date = modification time; name = file name with
    numbers compared as numbers (img2 before img10).
    Порядок файлов, брошенных на таймлайн. asis = как есть; date = время изменения; name = имя файла, числа
    сравниваются как числа (img2 раньше img10)."""
    paths = list(paths)
    if mode not in DROP_MODES or mode == "asis":
        return paths

    def date_key(path):
        try:
            return (os.path.getmtime(path), _natural_key(os.path.basename(path)))
        except OSError:
            return (0.0, _natural_key(os.path.basename(path)))

    reverse = mode.endswith("desc")
    if mode.startswith("date"):
        return sorted(paths, key=date_key, reverse=reverse)
    return sorted(paths, key=lambda path: _natural_key(os.path.basename(path)), reverse=reverse)
