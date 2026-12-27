import hashlib
import math
import os
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import platform

from PySide6.QtCore import QThread, Signal

from .media import (find_ffmpeg, run_tool, register_process, unregister_process, has_audio_stream, assets_dir, stab_dir, cleanup_assets,
                    get_display_size, NO_WINDOW)
from .model import (expand_loops, CONTAINERS, VIDEO_ENCODERS, AUDIO_ENCODERS, normalize_settings,
                    clip_geometry, clip_order_key, clip_level, clip_video_fades,
                    clip_audio_fades, clip_missing, clip_place, clip_color_correction,
                    color_correction_active, trim_tracks_to_range, clip_speed,
                    clip_transition_kind, clip_transition_durations,
                    clip_motion, clip_blur, clip_removers, clip_chroma, clip_sharpen, clip_denoise, clip_oldfilm,
                    clip_stabilize, place_turn, turned_size, motion_scale, SHAKE_FREQ,
                    place_rect_pixels, fps_rational, text_anim)
from effects import text_image, crop_active, norm_crop
from i18n import tr

PROGRESS_PREFIXES = ("frame=", "fps=", "stream_", "bitrate=", "total_size=",
                     "out_time", "dup_frames=", "drop_frames=", "speed=", "progress=")


_ENCODER_CACHE = {}


def has_encoder(name):
    if name not in _ENCODER_CACHE:
        try:
            out = run_tool([find_ffmpeg(), "-hide_banner", "-encoders"],
                           text=True, errors="replace", timeout=20).stdout
            _ENCODER_CACHE[name] = any(
                line.split()[1:2] == [name] for line in out.splitlines())
        except Exception:
            _ENCODER_CACHE[name] = True
    return _ENCODER_CACHE[name]


# ---- GPU encoding / кодирование на видеокарте ----
_GPU = {"on": False}
_GPU_PROBE = {}
GPU_CANDIDATES = {"libx264": ("h264_nvenc", "h264_qsv", "h264_amf", "h264_videotoolbox"),
                  "libx265": ("hevc_nvenc", "hevc_qsv", "hevc_amf", "hevc_videotoolbox"),
                  "av1": ("av1_nvenc", "av1_qsv", "av1_amf")}


def set_gpu(enabled):
    """Switch GPU encoding on or off (H.264 / H.265 / AV1 only). / Включить или выключить кодирование на GPU (только H.264 / H.265 / AV1)."""
    _GPU["on"] = bool(enabled)


def gpu_enabled():
    return _GPU["on"]


def _gpu_works(name):
    """Does a real test encode with this hardware encoder succeed? (cached) / Удаётся ли реальное тестовое кодирование этим аппаратным кодировщиком (кэш)."""
    if name not in _GPU_PROBE:
        ok = False
        if has_encoder(name):
            try:
                result = run_tool([find_ffmpeg(), "-v", "error", "-f", "lavfi", "-i",
                                   "color=c=black:s=640x360:r=25:d=0.2", "-frames:v", "2",
                                   "-c:v", name, "-f", "null", "-"], text=True,
                                  errors="replace", timeout=30)
                ok = result.returncode == 0
            except Exception:
                ok = False
        _GPU_PROBE[name] = ok
    return _GPU_PROBE[name]


def gpu_encoder(software):
    """Working hardware encoder for a software encoder name ("libx264", "libx265", "libsvtav1", ...) or None.
    Работающий аппаратный кодировщик для имени программного кодировщика или None."""
    key = "av1" if software in ("libsvtav1", "libaom-av1") else software
    for name in GPU_CANDIDATES.get(key, ()):
        if _gpu_works(name):
            return name
    return None


def gpu_available():
    """Is there any usable hardware encoder? / Есть ли хоть один рабочий аппаратный кодировщик."""
    return any(gpu_encoder(k) for k in ("libx264", "libx265", "av1"))


def gpu_args(encoder, preset, mode, bitrate, maxrate):
    """Arguments of a hardware encoder (NVENC, Quick Sync, AMF, VideoToolbox). / Аргументы аппаратного кодировщика."""
    args = ["-c:v", encoder]
    if encoder.endswith("_nvenc"):
        args += ["-preset", {"ultrafast": "p1", "veryfast": "p2", "fast": "p3", "medium": "p4",
                             "slow": "p6"}.get(preset, "p4"), "-rc", "cbr" if mode == "cbr" else "vbr"]
    elif encoder.endswith("_qsv"):
        args += ["-preset", {"ultrafast": "veryfast", "veryfast": "veryfast", "fast": "fast",
                             "medium": "medium", "slow": "slow"}.get(preset, "medium")]
    elif encoder.endswith("_amf"):
        args += ["-quality", {"ultrafast": "speed", "veryfast": "speed", "fast": "speed",
                              "medium": "balanced", "slow": "quality"}.get(preset, "balanced"),
                 "-rc", "cbr" if mode == "cbr" else "vbr_peak"]
    args += ["-b:v", "{}k".format(bitrate)]
    if encoder.endswith("_videotoolbox"):
        return args
    args += ["-maxrate", "{}k".format(bitrate if mode == "cbr" else maxrate),
             "-bufsize", "{}k".format((bitrate if mode == "cbr" else maxrate) * 2)]
    return args


def video_encoder_args(settings, fps):
    encoder = VIDEO_ENCODERS.get(settings.get("video_codec", "H.264"), "libx264")
    if encoder == "libsvtav1" and not has_encoder("libsvtav1"):
        encoder = "libaom-av1"
    bitrate = max(100, int(settings.get("video_bitrate", 10000)))
    maxrate = max(bitrate, int(settings.get("video_max_bitrate", bitrate * 1.4)))
    preset = settings.get("encoder_preset", "medium")
    hardware = gpu_encoder(encoder) if _GPU["on"] else None
    if hardware:
        mode = settings.get("rate_mode", "vbr")
        return (gpu_args(hardware, preset, mode, bitrate, maxrate)
                + ["-pix_fmt", "yuv420p", "-g", str(max(1, int(round(float(fps) * 2))))])
    args = ["-c:v", encoder]
    if encoder in ("libx264", "libx265"):
        args += ["-preset", preset]
    elif encoder in ("libvpx-vp9", "libvpx"):
        cpu = {"ultrafast": 8, "veryfast": 6, "fast": 4,
               "medium": 2, "slow": 0}.get(preset, 2)
        args += ["-deadline", "good", "-cpu-used", str(min(cpu, 5) if encoder == "libvpx" else cpu)]
        if encoder == "libvpx-vp9":
            args += ["-row-mt", "1"]
    elif encoder == "libsvtav1":
        args += ["-preset", str({"ultrafast": 12, "veryfast": 10, "fast": 8,
                                 "medium": 6, "slow": 4}.get(preset, 6))]
    elif encoder == "libaom-av1":
        args += ["-cpu-used", str({"ultrafast": 8, "veryfast": 7, "fast": 6,
                                   "medium": 5, "slow": 3}.get(preset, 5)),
                 "-row-mt", "1"]
    simple = encoder in ("libvpx-vp9", "libvpx", "libsvtav1", "libaom-av1")
    if settings.get("rate_mode", "vbr") == "cbr" and encoder == "libsvtav1":
        args += ["-b:v", "{}k".format(bitrate), "-svtav1-params", "rc=2"]
    elif settings.get("rate_mode", "vbr") == "cbr":
        args += ["-b:v", "{}k".format(bitrate), "-minrate", "{}k".format(bitrate),
                 "-maxrate", "{}k".format(bitrate)]
        if not simple:
            args += ["-bufsize", "{}k".format(bitrate * 2)]
        if encoder == "libx264":
            args += ["-x264-params", "nal-hrd=cbr"]
    else:
        args += ["-b:v", "{}k".format(bitrate), "-maxrate", "{}k".format(maxrate)]
        if not simple:
            args += ["-bufsize", "{}k".format(maxrate * 2)]
    args += ["-pix_fmt", "yuv420p", "-g", str(max(1, int(round(float(fps) * 2))))]
    return args


def audio_encoder_args(settings):
    encoder = AUDIO_ENCODERS.get(settings.get("audio_codec", "AAC"), "aac")
    rate = int(settings.get("audio_sample_rate", 48000))
    channels = 1 if int(settings.get("audio_channels", 2)) == 1 else 2
    bitrate = max(16, int(settings.get("audio_bitrate", 192)))
    if encoder == "libopus":
        if rate not in (8000, 12000, 16000, 24000, 48000):
            rate = 48000
        bitrate = max(24, min(510, bitrate))
    elif encoder in ("ac3", "mp2") and rate not in (32000, 44100, 48000):
        rate = 48000
    elif encoder == "ac3":
        bitrate = max(32, min(640, bitrate))
    args = ["-c:a", encoder, "-ar", str(rate), "-ac", str(channels)]
    if encoder not in ("pcm_s16le", "flac"):
        args += ["-b:a", "{}k".format(bitrate)]
    return args, rate, channels


def decoder_threads(path):
    """Decoder threads of one input. All inputs of a project are open at the same time, and by default every decoder
    starts as many threads as the processor has, each holding frames: with dozens of clips that takes many gigabytes
    and the export stalls in swapping. Two threads (four for very large pictures) decode fast enough, as only a few
    clips play at a moment. Потоки декодера одного входа. Все входы проекта открыты одновременно, а каждый декодер
    по умолчанию запускает столько потоков, сколько их у процессора, и каждый держит кадры: на десятках клипов это
    гигабайты, и экспорт застревает в подкачке. Двух потоков (четырёх для очень больших кадров) хватает.
    """
    try:
        width, height = get_display_size(path)
    except Exception:
        return 2
    return 4 if max(width, height) > 2200 else 2


def crop_filter(place):
    if not crop_active(place):
        return ""
    cl, ct, cr, cb = norm_crop(place)
    return ("crop=w='iw*{w:.6f}':h='ih*{h:.6f}':"
            "x='iw*{x:.6f}':y='ih*{y:.6f}',".format(
                w=1.0 - cl - cr, h=1.0 - ct - cb, x=cl, y=ct))


def transition_effect(kind, d, w, h, fps, start, end, px):
    """Transition filters for the incoming clip.
    Фильтры перехода для входящего клипа.
    Returns (stream filters, whether an alpha fade is needed, x expression, enable expression,
    lower-layer shift parameters or None). Time in stream filters is from the clip start.
    Возвращает (фильтры потока, нужен ли альфа-fade, x-выражение, выражение enable,
    параметры сдвига нижнего слоя или None). Время в фильтрах потока — от начала клипа."""
    fade = True
    stream = ""
    x_expr = str(px)
    enable = "gte(t,{:.6f})*lt(t,{:.6f})".format(max(0.0, start), end)
    push = None
    if kind == "wipe":
        fade = False
        stream = (",format=rgba,geq=r='r(X,Y)':g='g(X,Y)':b='b(X,Y)':"
                  "a='alpha(X,Y)*clip((W*1.05*min(1,T/{d:.4f})-X)/(W*0.05),0,1)':"
                  "enable='lt(t,{d:.4f})',format=rgba".format(d=d))
    elif kind == "zoom":
        factor = "(1+0.4*(1-min(1,n/{:.4f})))".format(max(1.0, d * fps[0]))
        # ceil, not trunc: otherwise with an odd height (1075) the frame ends up one
        # pixel smaller than crop and FFmpeg fails with "Invalid too big ... size".
        # ceil, не trunc: иначе при нечётной высоте (1075) кадр становится на
        # пиксель меньше crop и FFmpeg падает с «Invalid too big … size».
        stream = (",format=rgba,scale=w='ceil(iw*{f}/2)*2':h='ceil(ih*{f}/2)*2':"
                  "eval=frame,crop={w}:{h}".format(f=factor, w=int(w), h=int(h)))
    elif kind == "push":
        fade = False
        x_expr = "'if(lt(t,{e:.6f}),{px}+{W}*(1-(t-{s:.6f})/{d:.4f}),{px})'".format(
            e=start + d, s=start, d=d, px=px, W=int(fps[1]))
        push = (start, d)
    elif kind == "glitch":
        fade = False
        stream = (",format=rgba,rgbashift=rh=-12:bh=12:gv=4:enable='lt(t,{d:.4f})',"
                  "noise=c0s=35:c1s=35:c2s=35:allf=t:enable='lt(t,{d:.4f})'".format(d=d))
        jitter = max(2, int(fps[1] * 0.02))
        x_expr = "'{px}+if(lt(t,{e:.6f}),(mod(floor((t-{s:.6f})*{f:.4f})*7,5)-2)*{j},0)'".format(
            px=px, e=start + d, s=start, f=fps[0], j=jitter)
        enable = ("gte(t,{s:.6f})*lt(t,{en:.6f})*(gte(t,{e:.6f})+"
                  "gt(mod(floor((t-{s:.6f})*{f:.4f}),3),0))".format(
                      s=max(0.0, start), en=end, e=start + d, f=fps[0]))
    return stream, fade, x_expr, enable, push


def rotation_filter(rotation, motion, pw, ph, px, py, start):
    """Clip rotation (static angle + "Welle" sway).
    Returns (filter, x, y, stream width and height after rotation).
    Поворот клипа (статический угол + качание «Welle»).
    Возвращает (фильтр, x, y, ширина, высота потока после поворота)."""
    wave = motion is not None and motion["type"] == "wave"
    if not wave and abs(rotation) < 0.01:
        return "", px, py, pw, ph
    base = math.radians(rotation)
    if wave:
        amp = math.radians(motion["amount"])
        angle = "{:.6f}+{:.6f}*sin(2*PI*{:.4f}*t)".format(base, amp, motion["speed"])
        side = int(math.ceil(math.hypot(pw, ph) / 2.0) * 2)
        rw = rh = side
    else:
        angle = "{:.6f}".format(base)
        rw = int(math.ceil((abs(pw * math.cos(base)) + abs(ph * math.sin(base))) / 2.0) * 2)
        rh = int(math.ceil((abs(pw * math.sin(base)) + abs(ph * math.cos(base))) / 2.0) * 2)
    flt = ",rotate=a='{}':ow={}:oh={}:c=black@0".format(angle, rw, rh)
    return flt, int(round(px - (rw - pw) / 2.0)), int(round(py - (rh - ph) / 2.0)), rw, rh


def remover_graph(clip, size, tag, label):
    """Object remover: fills / blurs / smears regions of the source frame.
    Returns (filter list, last label). / Удаление объектов: заливка, размытие или растяжение
    пикселей областей исходного кадра. Возвращает (фильтры, последняя метка)."""
    sw, sh = max(2, int(size[0])), max(2, int(size[1]))
    filters = []
    for k, item in enumerate(clip_removers(clip)):
        x = max(0, min(sw - 2, int(round(item["x"] * sw))))
        y = max(0, min(sh - 2, int(round(item["y"] * sh))))
        w = max(2, min(sw - x, int(round(item["w"] * sw))))
        h = max(2, min(sh - y, int(round(item["h"] * sh))))
        out = "{}_{}".format(tag, k + 1)
        sigma = max(0.1, item["blur"] * sh / 1080.0)
        if item["type"] == "solid":
            filters.append("[{}]drawbox=x={}:y={}:w={}:h={}:color=0x{}@{:.3f}:t=fill[{}]".format(
                label, x, y, w, h, item["color"][1:], item["alpha"], out))
        elif item["type"] == "pixelate":
            # Mosaic: shrink the region with averaging, then enlarge without smoothing.
            # Мозаика: уменьшаем область с усреднением и увеличиваем без сглаживания.
            block = max(2, int(round(item["block"] * sh / 1080.0)))
            sw_small, sh_small = max(1, -(-w // block)), max(1, -(-h // block))
            filters.append("[{l}]split[{o}b][{o}c];[{o}c]crop={w}:{h}:{x}:{y},"
                           "scale={a}:{c}:flags=area,scale={w}:{h}:flags=neighbor[{o}p];"
                           "[{o}b][{o}p]overlay={x}:{y}:format=auto[{o}]".format(
                               l=label, o=out, w=w, h=h, x=x, y=y, a=sw_small, c=sh_small))
        elif item["type"] == "blur":
            filters.append("[{l}]split[{o}b][{o}c];[{o}c]gblur=sigma={s:.3f}:steps=2,"
                           "crop={w}:{h}:{x}:{y}[{o}p];"
                           "[{o}b][{o}p]overlay={x}:{y}:format=auto[{o}]".format(
                               l=label, o=out, w=w, h=h, x=x, y=y, s=sigma))
        else:
            xl, xr = max(0, x - 1), min(sw - 1, x + w)
            yt, yb = max(0, y - 1), min(sh - 1, y + h)
            # Which neighbouring pixels are used: both sides or one chosen side.
            # Какие соседние пиксели используются: обе стороны или выбранная сторона.
            xs, ys = item["xs"], item["ys"]
            xcols = {"both": [("l", xl), ("r", xr)], "left": [("l", xl)], "right": [("r", xr)]}[xs]
            yrows = {"both": [("t", yt), ("u", yb)], "top": [("t", yt)], "bottom": [("u", yb)]}[ys]
            parts = ["[{l}]split={n}[{o}b]{pads};".format(
                l=label, o=out, n=1 + len(xcols) + len(yrows),
                pads="".join("[{}s{}]".format(out, k) for k in range(len(xcols) + len(yrows))))]
            for k, (name, pos) in enumerate(xcols):
                parts.append("[{o}s{k}]crop=1:{h}:{p}:{y}[{o}{n}];".format(
                    o=out, k=k, h=h, p=pos, y=y, n=name))
            for k, (name, pos) in enumerate(yrows):
                parts.append("[{o}s{k}]crop={w}:1:{x}:{p}[{o}{n}];".format(
                    o=out, k=len(xcols) + k, w=w, x=x, p=pos, n=name))
            if len(xcols) == 2:
                parts.append("[{o}l][{o}r]hstack,scale={w}:{h}:flags=area[{o}px];".format(
                    o=out, w=w, h=h))
            else:
                parts.append("[{o}{n}]scale={w}:{h}:flags=neighbor[{o}px];".format(
                    o=out, n=xcols[0][0], w=w, h=h))
            if len(yrows) == 2:
                parts.append("[{o}t][{o}u]vstack,scale={w}:{h}:flags=area[{o}py];".format(
                    o=out, w=w, h=h))
            else:
                parts.append("[{o}{n}]scale={w}:{h}:flags=neighbor[{o}py];".format(
                    o=out, n=yrows[0][0], w=w, h=h))
            parts.append("[{o}py][{o}px]blend=all_mode=normal:all_opacity={m:.3f}[{o}pm]".format(
                o=out, m=item["mix"]))
            filters.append("".join(parts))
            patch = "{o}pm".format(o=out)
            if item["xy_blur"]:
                filters.append("[{o}pm]gblur=sigma={s:.3f}:steps=2[{o}pq]".format(
                    o=out, s=sigma))
                patch = "{o}pq".format(o=out)
            filters.append("[{o}b][{p}]overlay={x}:{y}:format=auto[{o}]".format(
                o=out, p=patch, x=x, y=y))
        label = out
    return filters, label


def chroma_filter(clip):
    """Green screen: key out one colour (+ remove colour spill). Returns "" or a filter chain ending with a comma.
    Хромакей: вырезает один цвет (+ убирает цветовую засветку). Возвращает "" или цепочку фильтров с запятой."""
    chroma = clip_chroma(clip)
    if not chroma:
        return ""
    color = chroma["color"][1:].lower()
    similarity = chroma["tolerance"] / 100.0 * 0.6
    blend = chroma["softness"] / 100.0 * 0.4
    text = "chromakey=color=0x{}:similarity={:.4f}:blend={:.4f},format=gbrap,".format(
        color, max(0.01, similarity), blend)
    if chroma["despill"] > 0:
        red, green, blue = (int(color[i:i + 2], 16) for i in (0, 2, 4))
        kind = "blue" if blue > green and blue > red else "green"
        text += "despill=type={}:mix={:.3f}:expand=0,".format(kind, chroma["despill"] / 100.0)
    return text + "format=rgba,"


_FILTER_CACHE = {}


def has_filter(name):
    """Does this FFmpeg build contain the filter? / Есть ли фильтр в этой сборке FFmpeg?"""
    if name not in _FILTER_CACHE:
        try:
            out = run_tool([find_ffmpeg(), "-hide_banner", "-filters"],
                           text=True, errors="replace", timeout=20).stdout
            _FILTER_CACHE[name] = any(line.split()[1:2] == [name] for line in out.splitlines())
        except Exception:
            _FILTER_CACHE[name] = True
    return _FILTER_CACHE[name]


def filter_path(path):
    """File name as a filter option value (escaped for the option level and the graph level).
    Имя файла как значение опции фильтра (экранирование для уровня опции и уровня графа)."""
    text = os.path.abspath(path).replace("\\", "/")
    text = "".join("\\" + c if c in ":'" else c for c in text)
    return "".join("\\" + c if c in "\\'[],;" else c for c in text)


def sharpen_filter(clip):
    """Sharpen filter or "" (no trailing comma). / Фильтр резкости или "" (без запятой в конце)."""
    sharpen = clip_sharpen(clip)
    if not sharpen:
        return ""
    if sharpen["method"] == "cas":
        return "cas=strength={:.3f}".format(sharpen["amount"] / 100.0)
    # unsharp allows at most (lx/2 + ly/2)*2 <= 25, so the size is 13 at most / unsharp допускает не более 25, значит размер не больше 13
    size = 2 * min(6, sharpen["radius"]) + 1
    return "unsharp=lx={0}:ly={0}:la={1:.3f}:cx=3:cy=3:ca=0".format(size, sharpen["amount"] / 100.0)


def vhs_defects(width, height, k, preview=False, uid=""):
    """Subtle analogue tape defects as chain parts. Like the VHS tools of After Effects / Sapphire / NTSC-RS they are
    soft, semi-transparent layers on top of the untouched picture (dropouts with soft tails, a faint noise band that
    rolls upwards, a soft smear band, noise at the bottom edge, small flicker, rare faint flashes and signal dips);
    the picture itself is not displaced. Pseudo-random functions of the frame number and slow sums of unrelated sines
    give irregular bursts of different strength without a repeating pattern.
    Preview shows the bands forced on a single frame, without flashes and signal dips.
    Тонкие дефекты аналоговой ленты. Как в VHS-инструментах After Effects / Sapphire / NTSC-RS это мягкие
    полупрозрачные слои поверх нетронутой картинки (выпадения с мягкими хвостами, слабая шумовая полоса, ползущая
    вверх, мягкая полоса размытия, шум у нижнего края, лёгкое мерцание, редкие слабые вспышки и просадки сигнала);
    сама картинка не смещается. Псевдослучайные функции номера кадра и медленные суммы несоизмеримых синусов дают
    неравномерные всплески разной силы без повторяющегося узора.
    Предпросмотр показывает полосы принудительно на одном кадре, без вспышек и просадок сигнала."""
    W, H = int(width), int(height)
    parts = []

    def rnd(seed, var="n"):
        # Pseudo-random 0..1 from the frame number. / Псевдослучайное число 0..1 из номера кадра.
        return "mod(abs(sin({}*12.9898+{})*43758.5453),1)".format(var, seed)

    def slow(f1, f2, f3, p):
        # Slow irregular wave (sum of three unrelated sines). / Медленная неровная волна (сумма трёх несоизмеримых синусов).
        return "(sin(t*{}+{})+sin(t*{}+{})+sin(t*{}+{}))".format(f1, p, f2, p * 1.7 + 0.3, f3, p * 2.3 + 1.1)

    tag = "vh{}".format(uid)
    noise = "noise=c0s={0}:c1s={0}:c2s={0}:c0f=t+u:c1f=t+u:c2f=t+u"

    # Small flicker every frame and a rare, faint flash of brightness. / Лёгкое мерцание каждого кадра и редкие слабые вспышки яркости.
    flash = "0" if preview else "gt({},2.6)*gt({},0.5)*{}".format(slow(0.7, 1.9, 4.3, 2.0), rnd(5.1), rnd(6.7))
    parts.append("eq=brightness='0.008*({})-0.004+0.06*{}':contrast='1+0.03*({})-0.015':eval=frame"
                 .format(rnd(1.3), flash, rnd(2.9)))

    def band(index, seed, width_frac, band_h, y_expr, content, gate, opacity, fade_x, fade_y, blur=0.0):
        """One semi-transparent layer. opacity = (lowest, spread): varies from frame to frame.
        Один полупрозрачный слой. opacity = (минимум, разброс): меняется от кадра к кадру."""
        cw = W if width_frac >= 1.0 else max(8, int(round(W * width_frac)))
        bh = max(2, min(H, int(round(band_h)))) // 2 * 2    # even height / чётная высота
        x_expr = "0" if cw >= W else "({}-{})*{}".format(W, cw, rnd(seed + 1.0))
        y = y_expr.format(top=max(0, H - bh), h=bh)
        a_label, b_label, c_label = ("{}{}{}".format(tag, index, c) for c in "abc")
        prof = ""
        if fade_x:
            prof += "*pow(sin(PI*(X+0.5)/W),0.7)"
        if fade_y:
            prof += "*pow(sin(PI*(Y+0.5)/H),0.8)"
        alpha = "geq=r='r(X,Y)':g='g(X,Y)':b='b(X,Y)':a='alpha(X,Y)*({}+{}*{}){}'".format(
            opacity[0], opacity[1], rnd(seed + 3.0, "N"), prof)
        soft = ",gblur=sigma={:.2f}:sigmaV=0".format(blur) if blur > 0 else ""
        parts.append("split=2[{a}][{b}];[{b}]crop=w={cw}:h={bh}:x='{x}':y='{y}',format=rgba,{content}{soft},{alpha},"
                     "format=rgba[{c}];[{a}][{c}]overlay=x='{x}':y='{y}':format=auto:enable='{gate}'".format(
                         a=a_label, b=b_label, c=c_label, cw=cw, bh=bh, x=x_expr, y=y, content=content,
                         soft=soft, alpha=alpha, gate="1" if preview else gate))

    def burst(thr, seed, keep):
        # Slow wave above a threshold = burst; inside it single frames drop out at random.
        # Медленная волна выше порога = всплеск; внутри него отдельные кадры случайно пропадают.
        return "gt({},{})*gt({},{})".format(slow(0.9 + seed * 0.13, 2.3 + seed * 0.07, 5.1 - seed * 0.11, seed), thr,
                                           rnd(seed * 3.7), keep)

    # Dropouts: short, soft light and dark dashes with faded ends, in bursts. / Выпадения: короткие мягкие светлые и тёмные штрихи с затухающими концами, всплесками.
    band(1, 10.0, 0.12, H * 0.008, "{top}*" + rnd(10.5),
         "eq=brightness=0.5:contrast=1.6:saturation=0.15," + noise.format(30),
         burst(1.7, 1, 0.4), (0.18, 0.30), True, False, blur=1.2 * k)
    band(2, 20.0, 0.26, H * 0.005, "{top}*" + rnd(20.5),
         "eq=brightness=-0.35:contrast=1.3," + noise.format(25),
         burst(1.8, 2, 0.5), (0.12, 0.25), True, False, blur=1.5 * k)
    band(3, 30.0, 0.06, H * 0.012, "{top}*" + rnd(30.5),
         "eq=brightness=0.55:contrast=1.8:saturation=0," + noise.format(40),
         burst(1.9, 3, 0.55), (0.15, 0.25), True, True, blur=1.0 * k)
    # Faint tracking noise: a soft, grainy light band that rolls upwards and fades away. / Слабый шум трекинга: мягкая зернистая светлая полоса, ползёт вверх и исчезает.
    band(4, 40.0, 1.0, H * 0.06, "{top}*(0.97-0.7*mod(t*0.19+0.3,1))",
         "eq=brightness=0.18:saturation=0.3:contrast=1.2," + noise.format(60),
         burst(2.0, 4, 0.2), (0.10, 0.16), False, True, blur=2.5 * k)
    # Soft smear: a taller, blurred band, as if the picture lost sharpness for a moment. / Мягкое смазывание: высокая размытая полоса, будто картинка на миг потеряла резкость.
    band(5, 50.0, 1.0, H * 0.10, "{top}*mod(abs(sin(floor(t*3)*7.77+5.0)*43758.5453),1)",
         "eq=saturation=0.8," + noise.format(10),
         burst(2.2, 5, 0.0), (0.25, 0.30), False, True, blur=7.0 * k)
    # Noise at the bottom edge (head switching), faint and always there. / Шум у нижнего края (переключение головок), слабый, всегда.
    band(6, 60.0, 1.0, max(4, H * 0.025), "{top}",
         "eq=brightness=0.05:saturation=0.5," + noise.format(45), "1", (0.20, 0.10), False, True, blur=1.5 * k)
    if not preview:
        # Rare single frames with a dip of the signal: faint noise and softness. / Редкие отдельные кадры с просадкой сигнала: слабый шум и мягкость.
        loss = "lt({},0.008)".format(rnd(77.7))
        parts.append(noise.format(28) + ":enable='{}'".format(loss))
        parts.append("gblur=sigma={:.2f}:sigmaV=0:enable='{}'".format(2.5 * k, loss))
    return parts


def oldfilm_filter(clip, width, height, preview=False, uid=""):
    """"Old film" (VHS look) filter chain for a picture of width x height pixels, with a leading comma, or "".
    Colour fringes, soft picture, faded colours with lifted blacks, scan lines, noise, occasional horizontal jitter
    and optional analogue tape defects (see vhs_defects; preview=True shows them on a single frame; uid keeps labels unique).
    Цепочка фильтров «старая плёнка» (look VHS) для картинки width x height, с запятой в начале, или "".
    Цветная кайма, мягкое изображение, выцветшие цвета с поднятыми чёрными, строки развёртки, шум, редкое дрожание
    и необязательные дефекты аналоговой ленты (см. vhs_defects; preview=True показывает их на одном кадре; uid делает метки уникальными)."""
    film = clip_oldfilm(clip)
    if not film:
        return ""
    k = max(0.25, float(width) / 1920.0)
    parts = []
    if film["jitter"] > 0:
        # Now and then the picture is shifted sideways by a few pixels (random per frame).
        # Время от времени картинка смещается вбок на несколько пикселей (случайно для каждого кадра).
        m = max(2, int(round(width * 0.012 * film["jitter"] / 100.0)))
        parts.append("crop=w=iw-{two}:h=ih:x='{m}+if(gt(random(0),0.93),(random(1)-0.5)*{two},0)':y=0,"
                     "scale={w}:{h}:flags=bilinear,setsar=1".format(two=2 * m, m=m, w=int(width), h=int(height)))
    if film["bleed"] > 0:
        # Red to the right, blue to the left: the typical smeared VHS chroma. / Красный вправо, синий влево: типичное размазанное цветное изображение VHS.
        shift = max(1, int(round(film["bleed"] / 100.0 * 9 * k)))
        parts.append("rgbashift=rh={0}:bh=-{0}:gv=0:edge=smear".format(shift))
    sigma = film["soften"] / 100.0 * 3.5 * k
    if sigma >= 0.2:
        parts.append("gblur=sigma={:.2f}:sigmaV={:.2f}".format(sigma, sigma * 0.25))
    if film["fade"] > 0:
        # Lifted blacks, reduced highlights, slightly cool shadows and warm highlights, flat contrast.
        # Поднятые чёрные, приглушённые света, слегка холодные тени и тёплые света, плоский контраст.
        f = film["fade"] / 100.0
        parts.append("curves=all='0/{lo:.3f} 1/{hi:.3f}'".format(lo=0.07 * f, hi=1.0 - 0.05 * f))
        parts.append("colorbalance=rs={a:.3f}:bs={b:.3f}:rh={c:.3f}:bh={d:.3f}".format(
            a=-0.04 * f, b=0.06 * f, c=0.05 * f, d=-0.04 * f))
        parts.append("eq=saturation={:.3f}:contrast={:.3f}".format(1.0 - 0.3 * f, 1.0 - 0.1 * f))
    if film["lines"] > 0:
        step = max(2, int(round(height / 240.0)))
        parts.append("drawgrid=w=0:h={}:t={}:c=black@{:.2f}".format(
            step, max(1, step // 2), 0.5 * film["lines"] / 100.0))
    if film["streaks"]:
        parts.extend(vhs_defects(width, height, k, preview, uid))
    amount = int(round(film["noise"] / 100.0 * 40))
    if amount > 0:
        # Alpha channel (c3) stays untouched. / Альфа-канал (c3) не затрагивается.
        parts.append("noise=c0s={0}:c1s={0}:c2s={0}:c0f=t+u:c1f=t+u:c2f=t+u".format(amount))
    return ("," + ",".join(parts)) if parts else ""


def denoise_filter(clip):
    """Returns (filter or "", the filter drops the alpha channel). / Возвращает (фильтр или "", фильтр теряет альфа-канал)."""
    denoise = clip_denoise(clip)
    if not denoise:
        return "", False
    strength, temporal = denoise["strength"], denoise["temporal"]
    if denoise["method"] == "nlmeans":
        return "nlmeans=s={:.2f}:p=7:r=11".format(max(1.0, strength * 0.2)), True
    if denoise["method"] == "atadenoise":
        a = min(0.3, 0.02 * strength / 20.0)
        b = min(5.0, 0.04 * strength / 20.0)
        frames = 3 + 2 * int(temporal * 0.12)
        return ("atadenoise=0a={a:.4f}:0b={b:.4f}:1a={a:.4f}:1b={b:.4f}:2a={a:.4f}:2b={b:.4f}:s={s}"
                .format(a=a, b=b, s=frames)), False
    ls, lt = strength * 0.2, temporal * 0.2
    return "hqdn3d={:.3f}:{:.3f}:{:.3f}:{:.3f}".format(ls, ls * 0.75, lt, lt * 0.75), True


def stab_analysis(path, start, length, stab):
    """Pass 1 of the two-pass stabilisation: analyses the part of the file that is used; the result file is reused.
    Проход 1 двухпроходной стабилизации: анализирует используемую часть файла; файл результата используется повторно."""
    if not has_filter("vidstabdetect"):
        raise RuntimeError(tr("STAB_NO_VIDSTAB"))
    try:
        stamp = "{}:{}".format(os.path.getmtime(path), os.path.getsize(path))
    except OSError:
        stamp = ""
    key = "{}|{}|{:.6f}|{:.6f}|{}|{}|{}".format(os.path.abspath(path), stamp, start, length,
                                               stab["shakiness"], stab["accuracy"], stab["tripod"])
    trf = os.path.join(stab_dir(), "stab_{}.trf".format(hashlib.md5(key.encode("utf-8")).hexdigest()))
    if os.path.isfile(trf) and os.path.getsize(trf) > 0:
        return trf
    detect = "vidstabdetect=shakiness={}:accuracy={}:result={}".format(
        stab["shakiness"], stab["accuracy"], filter_path(trf))
    if stab["tripod"]:
        detect += ":tripod=1"
    result = run_tool([find_ffmpeg(), "-y", "-hide_banner", "-loglevel", "error",
                       "-ss", "{:.6f}".format(start), "-t", "{:.6f}".format(length), "-i", path,
                       "-vf", detect, "-f", "null", "-"], text=True, errors="replace")
    if result.returncode != 0 or not os.path.isfile(trf):
        raise RuntimeError(tr("STAB_FAILED") + "\n" + (result.stderr or "")[-600:])
    return trf


def stabilize_filter(clip, trf):
    """Stabilisation filter(s) for the start of the clip chain (no trailing comma) or "". / Фильтры стабилизации для начала цепочки клипа (без запятой в конце) или "". """
    stab = clip_stabilize(clip)
    if not stab or clip.get("kind") != "video":
        return ""
    if stab["method"] == "deshake":
        if not has_filter("deshake"):
            raise RuntimeError(tr("STAB_NO_DESHAKE"))
        return "format=yuv420p,deshake=rx={}:ry={}:edge={}:blocksize={}:contrast={},format=yuv420p".format(
            stab["rx"], stab["ry"], stab["edge"], stab["blocksize"], stab["contrast"])
    if not has_filter("vidstabtransform"):
        raise RuntimeError(tr("STAB_NO_VIDSTAB"))
    # The explicit pixel formats keep FFmpeg from choosing a format with alpha (planes) that vid.stab cannot handle.
    # Явные форматы пикселей не дают FFmpeg выбрать формат с альфой, с которым vid.stab не справляется.
    text = ("format=yuv420p,vidstabtransform=input={}:smoothing={}:optzoom={}:zoom={}:crop={}:interpol={}"
            .format(filter_path(trf), stab["smoothing"], stab["optzoom"], stab["zoom"],
                    stab["border"], stab["interpol"]))
    if stab["tripod"]:
        text += ":tripod=1"
    return text + ",format=yuv420p"


def blur_filter(clip, height):
    amount = clip_blur(clip)
    if amount < 0.05:
        return ""
    return ",gblur=sigma={:.3f}:steps=2".format(max(0.1, amount * float(height) / 1080.0))


def shake_expressions(motion, width, height, start):
    s, a = motion["speed"], motion["amount"] / 100.0
    (f1, p1), (f2, p2), (f3, p3), (f4, p4) = SHAKE_FREQ
    tau = "(t-{:.6f})".format(start)
    dx = "{:.3f}*(sin(2*PI*{:.4f}*{t}+{:.2f})+0.6*sin(2*PI*{:.4f}*{t}+{:.2f}))/1.6".format(
        a * width, s * f1, p1, s * f2, p2, t=tau)
    dy = "{:.3f}*(sin(2*PI*{:.4f}*{t}+{:.2f})+0.6*sin(2*PI*{:.4f}*{t}+{:.2f}))/1.6".format(
        a * height, s * f3, p3, s * f4, p4, t=tau)
    return dx, dy


def atempo_filter(speed):
    """atempo chain (each filter holds 0.5-2.0, so 4x = 2x*2x). / Цепочка atempo (каждый фильтр держит 0.5–2.0, поэтому 4x = 2x·2x)."""
    speed = float(speed)
    if abs(speed - 1.0) < 1e-6:
        return ""
    parts = []
    while speed > 2.0:
        parts.append("atempo=2.0")
        speed /= 2.0
    while speed < 0.5:
        parts.append("atempo=0.5")
        speed /= 0.5
    parts.append("atempo={:.6f}".format(speed))
    return ",".join(parts) + ","


def color_filter(clip):
    cc = clip_color_correction(clip)
    if not color_correction_active(cc):
        return ""
    return "eq=brightness={:.3f}:contrast={:.3f}:saturation={:.3f},".format(
        cc["brightness"], cc["contrast"], cc["saturation"])


def _compose(tracks, width, height, fps, want_audio=True,
             audio_rate=48000, audio_channels=2, analyze=True,
             want_video=True, force_duration=None):
    all_clips = []
    for track_index, track in enumerate(tracks):
        for clip in track.get("clips", []):
            item = dict(clip)
            item["track_index"] = track_index
            all_clips.append(item)
    if not all_clips and force_duration is None:
        raise RuntimeError(tr("RENDER_NO_CLIPS_IN_RANGE"))
    total_duration = max([float(c["start"]) + float(c["duration"]) for c in all_clips] or [0.0])
    if force_duration is not None:
        # A piece of a segmented render: exactly the length of the piece, even where the clips end earlier.
        # Кусок посегментного рендера: ровно длина куска, даже если клипы заканчиваются раньше.
        total_duration = float(force_duration)
    if total_duration <= 0:
        raise RuntimeError(tr("RENDER_EMPTY_DURATION"))

    fps_text = fps_rational(fps)
    layout_name = "mono" if audio_channels == 1 else "stereo"
    command = [find_ffmpeg(), "-y", "-hide_banner", "-loglevel", "error"]
    assets = None
    used = []
    for clip in all_clips:
        if clip_missing(clip):
            continue
        path = clip.get("path", "")
        duration = max(0.1, float(clip["duration"]))
        source_in = max(0.0, float(clip.get("source_in", 0.0)))
        track = tracks[clip["track_index"]]
        kind = clip.get("kind")
        visible = bool(track.get("visible", True))
        take_video = want_video and kind in ("video", "image", "text") and visible
        take_audio = (want_audio and kind == "audio"
                      and not track.get("muted", False) and has_audio_stream(path))
        if not take_video and not take_audio:
            continue
        if kind == "text":
            if assets is None:
                assets = assets_dir()
            anim_kind, anim_len = text_anim(clip)
            if anim_kind:
                # Animated text: a short PNG sequence (the animation itself); the last frame is held
                # by tpad in the clip chain. Анимированный текст: короткая PNG-последовательность
                # (сама анимация); последний кадр удерживается фильтром tpad в цепочке клипа.
                frames = max(2, min(int(math.ceil(anim_len * float(fps))) + 1,
                                    int(math.ceil(duration * float(fps)))))
                pattern = os.path.join(assets, "text_{}_{}_%05d.png".format(clip.get("id"), frames))
                if analyze:
                    for number in range(frames):
                        text_image(clip, width, height, number / float(fps)).save(
                            pattern % number, "PNG")
                command += ["-framerate", fps_text, "-start_number", "0", "-i", pattern]
                clip["_text_anim"] = True
            else:
                clip["_text_anim"] = False
                png = os.path.join(assets, "text_{}.png".format(clip.get("id")))
                text_image(clip, width, height).save(png, "PNG")
                command += ["-loop", "1", "-framerate", fps_text,
                            "-t", str(duration), "-i", png]
            size = (width, height)
        elif kind == "image":
            command += ["-loop", "1", "-framerate", fps_text,
                        "-t", str(duration), "-i", path]
            size = get_display_size(path)
        else:
            if take_video:
                # A quarter-frame margin: exactly on the frame boundary -ss could, because of float,
                # drop the needed first frame, and the cut looked later.
                # Четверть кадра запаса: ровно на границе кадра -ss из-за float
                # мог отбросить нужный первый кадр, и разрез казался позже.
                quarter = 0.25 / max(1.0, float(fps))
                seek = max(0.0, source_in - quarter)
                length = max(0.04, duration * clip_speed(clip))
                stab = clip_stabilize(clip)
                if stab and stab["method"] == "vidstab":
                    # Pass 1 over exactly the part that is read below. / Проход 1 ровно по той части, что читается ниже.
                    clip["_trf"] = (stab_analysis(path, seek, length, stab) if analyze
                                    else "analysis.trf")
                command += ["-threads", str(decoder_threads(path)),
                            "-ss", "{:.6f}".format(seek), "-t", "{:.6f}".format(length), "-i", path]
            else:
                command += ["-ss", str(source_in),
                            "-t", "{:.6f}".format(duration * clip_speed(clip)), "-i", path]
            size = get_display_size(path) if take_video else (0, 0)
        used.append((clip, take_video, take_audio, size))
    if not used and force_duration is None:
        raise RuntimeError(tr("RENDER_NO_EXISTING_FILES"))

    filters = []
    if want_video:
        filters.append("color=c=black:s={}x{}:r={}:d={}[base]".format(
            width, height, fps_text, total_duration))
    last_video = "base" if want_video else None
    frame = 1.0 / max(1.0, float(fps))
    video_items = [(i, item) for i, item in enumerate(used) if item[1]]
    video_items.sort(key=lambda pair: (-pair[1][0]["track_index"],
                                       clip_order_key(pair[1][0])))
    for number, (input_index, (clip, _, _, size)) in enumerate(video_items):
        start, duration, end = clip_geometry(clip)
        label = "v{}".format(number)
        track = tracks[clip["track_index"]]
        opacity = max(0.0, min(1.0, float(track.get("opacity", 1.0)) * clip_level(clip)))
        fade_in, fade_out = clip_video_fades(track, clip)
        # The orientation turn (0/90/180/270) comes first: crop, size, filters and removers see the turned picture.
        # Поворот ориентации (0/90/180/270) идёт первым: обрезка, размер, фильтры и удаление объектов видят повёрнутую картинку.
        size = turned_size(clip.get("place"), size)
        place = clip_place(clip, size[0], size[1], width, height)
        auto_in, auto_out = clip_transition_durations(track, clip)
        effect = clip_transition_kind(clip) if auto_in >= 0.01 else "dissolve"
        px, py, pw, ph = place_rect_pixels(place, width, height)
        motion = clip_motion(clip)
        if motion is not None:
            k = motion_scale(motion, pw, ph)
            cx, cy = px + pw / 2.0, py + ph / 2.0
            pw, ph = max(2, int(round(pw * k))), max(2, int(round(ph * k)))
            px, py = int(round(cx - pw / 2.0)), int(round(cy - ph / 2.0))
        rotation = float(place.get("rotate", 0.0) or 0.0)
        crop_text = crop_filter(place)
        if (motion is None and abs(rotation) < 0.01 and not blur_filter(clip, height)
                and not oldfilm_filter(clip, pw, ph)):
            # A picture that sticks out of the frame is cropped to the visible part BEFORE it is scaled: a clip
            # placed at 3400 x 1920 for a 1080 x 1920 frame costs a third, and the many waiting layers need far less memory.
            # Картинка, выходящая за кадр, обрезается до видимой части ДО масштабирования: клип 3400 x 1920 в кадре
            # 1080 x 1920 обходится втрое дешевле, а множество ожидающих слоёв занимает намного меньше памяти.
            vx0, vy0 = max(px, 0), max(py, 0)
            vx1, vy1 = min(px + pw, width), min(py + ph, height)
            if (vx1 - vx0 >= 2 and vy1 - vy0 >= 2 and (vx0, vy0, vx1 - vx0, vy1 - vy0) != (px, py, pw, ph)):
                cl, ct, cr, cb = norm_crop(place) if crop_active(place) else (0.0, 0.0, 0.0, 0.0)
                sw_, sh_ = 1.0 - cl - cr, 1.0 - ct - cb
                new_l, new_r = cl + sw_ * (vx0 - px) / float(pw), cr + sw_ * (px + pw - vx1) / float(pw)
                new_t, new_b = ct + sh_ * (vy0 - py) / float(ph), cb + sh_ * (py + ph - vy1) / float(ph)
                crop_text = ("crop=w='iw*{w:.6f}':h='ih*{h:.6f}':x='iw*{x:.6f}':y='ih*{y:.6f}',".format(
                    w=1.0 - new_l - new_r, h=1.0 - new_t - new_b, x=new_l, y=new_t))
                px, py, pw, ph = vx0, vy0, vx1 - vx0, vy1 - vy0
        rotate_chain, ox, oy, rw, rh = rotation_filter(rotation, motion, pw, ph, px, py, start)
        # Stabilisation works on the original frames (before speed / fps change); then denoise, sharpen.
        # Стабилизация работает с исходными кадрами (до смены скорости / fps); затем шумоподавление, резкость.
        stab_text = stabilize_filter(clip, clip.get("_trf", ""))
        if clip.get("_text_anim"):
            # Hold the last animation frame for the whole clip. / Удержать последний кадр анимации на весь клип.
            stab_text = "tpad=stop_mode=clone:stop_duration={:.6f},trim=duration={:.6f}".format(
                duration + 1.0, duration) + ("," + stab_text if stab_text else "")
        head = "[{i}:v]{stab}setpts=(PTS-STARTPTS)/{speed:.6f},fps={fps},format=rgba".format(
            i=input_index, fps=fps_text, speed=clip_speed(clip),
            stab=(stab_text + ",") if stab_text else "")
        turn = place_turn(place)
        if turn:
            head += ",{}".format({90: "transpose=1", 180: "hflip,vflip", 270: "transpose=2"}[turn])
        denoise_text, drops_alpha = denoise_filter(clip)
        sharpen_text = sharpen_filter(clip)
        if denoise_text and drops_alpha and clip.get("kind") == "image":
            # Still pictures may be transparent: the alpha channel is taken apart and put back.
            # Картинки могут быть прозрачными: альфа-канал отделяется и возвращается.
            filters.append(head + ",split[fxa{n}][fxb{n}]".format(n=number))
            filters.append("[fxa{n}]alphaextract[fxl{n}]".format(n=number))
            filters.append("[fxb{n}]{d},format=yuv444p[fxc{n}]".format(n=number, d=denoise_text))
            filters.append("[fxc{n}][fxl{n}]alphamerge,format=rgba[fxd{n}]".format(n=number))
            head = "[fxd{n}]null".format(n=number)
            denoise_text = ""
        extra = [x for x in (denoise_text, sharpen_text) if x]
        if extra:
            head += "," + ",".join(extra)
        tail = ("{key}{crop}{cc}scale={w}:{h}:flags=lanczos,setsar=1{film}{blur}{rot}[rawv{n}]".format(
            key=chroma_filter(clip),
            film=oldfilm_filter(clip, pw, ph, uid=number),
            crop=crop_text, rot=rotate_chain, blur=blur_filter(clip, height),
            cc=color_filter(clip), w=pw, h=ph, n=number))
        if clip_removers(clip):
            # Object remover works on the untouched source frame, before crop / scale.
            # Удаление объектов работает на исходном кадре — до обрезки и масштаба.
            filters.append(head + "[rm{}_0]".format(number))
            more, last = remover_graph(clip, size, "rm{}".format(number), "rm{}_0".format(number))
            filters.extend(more)
            filters.append("[{}]{}".format(last, tail))
        else:
            filters.append(head + "," + tail)
        fill_background = bool(clip.get("fill_background", False))
        if fill_background:
            color = str(clip.get("background_color", "#000000")).strip()
            if len(color) != 7 or not color.startswith("#") or any(
                    ch not in "0123456789abcdefABCDEF" for ch in color[1:]):
                color = "#000000"
            bg_label = "bg{}".format(number)
            comp_label = "comp{}".format(number)
            filters.append("color=c={}:s={}x{}:r={}:d={:.6f},format=rgba[{}]".format(
                color.replace("#", "0x"), width, height, fps_text, duration, bg_label))
            filters.append("[{}][rawv{}]overlay=x={}:y={}:format=auto:shortest=1,"
                           "format=rgba[{}]".format(bg_label, number, ox, oy, comp_label))
            chain = "[{}]colorchannelmixer=aa={:.4f}".format(comp_label, opacity)
            fx_stream, fx_fade, fx_x, fx_enable, fx_push = transition_effect(
                effect, fade_in, width, height, (float(fps), width, height), start, end, 0)
            chain += fx_stream
            if fade_in >= 0.01 and fx_fade:
                chain += ",fade=t=in:st=0:d={:.4f}:alpha=1".format(fade_in)
            if fade_out >= 0.01:
                chain += ",fade=t=out:st={:.4f}:d={:.4f}:alpha=1".format(
                    max(0.0, duration - fade_out), fade_out)
            # The first frame is stamped a quarter frame early: an output frame that lies a hair before the clip start
            # (hard cut, first frame of a segment) would otherwise find no frame of the clip and show black.
            # Первый кадр ставится на четверть кадра раньше: иначе кадр вывода чуть раньше начала клипа (жёсткий
            # стык, первый кадр сегмента) не находил кадра клипа и показывал чёрный.
            chain += ",settb=AVTB,setpts=PTS+{:.6f}/TB[{}]".format(max(0.0, start - frame * 0.25), label)
            filters.append(chain)
            overlay_x, overlay_y = fx_x, 0
        else:
            chain = "[rawv{}]colorchannelmixer=aa={:.4f}".format(number, opacity)
            fx_stream, fx_fade, fx_x, fx_enable, fx_push = transition_effect(
                effect, fade_in, rw, rh, (float(fps), width, height), start, end, ox)
            chain += fx_stream
            if fade_in >= 0.01 and fx_fade:
                chain += ",fade=t=in:st=0:d={:.4f}:alpha=1".format(fade_in)
            if fade_out >= 0.01:
                chain += ",fade=t=out:st={:.4f}:d={:.4f}:alpha=1".format(
                    max(0.0, duration - fade_out), fade_out)
            # The first frame is stamped a quarter frame early: an output frame that lies a hair before the clip start
            # (hard cut, first frame of a segment) would otherwise find no frame of the clip and show black.
            # Первый кадр ставится на четверть кадра раньше: иначе кадр вывода чуть раньше начала клипа (жёсткий
            # стык, первый кадр сегмента) не находил кадра клипа и показывал чёрный.
            chain += ",settb=AVTB,setpts=PTS+{:.6f}/TB[{}]".format(max(0.0, start - frame * 0.25), label)
            filters.append(chain)
            overlay_x, overlay_y = fx_x, oy
            if motion is not None and motion["type"] == "shake":
                shake_x, shake_y = shake_expressions(motion, width, height, start)
                overlay_x = "'{}+{}'".format(fx_x.strip("'"), shake_x)
                overlay_y = "'{}+{}'".format(oy, shake_y)
        if fx_push is not None:
            # "Push": the lower layer slides out to the left while the clip slides in from the right.
            # «Push»: нижний слой уезжает влево, пока клип въезжает справа.
            push_start, push_dur = fx_push
            filters.append("color=c=black:s={}x{}:r={}:d={}[pushbg{}]".format(
                width, height, fps_text, total_duration, number))
            filters.append(
                "[pushbg{n}][{lv}]overlay=x='if(between(t,{s:.6f},{e:.6f}),"
                "-{W}*(t-{s:.6f})/{d:.4f},0)':y=0:format=auto[push{n}]".format(
                    n=number, lv=last_video, s=push_start, e=push_start + push_dur,
                    W=width, d=push_dur))
            last_video = "push{}".format(number)
        out_label = "mixv{}".format(number)
        # The window ends exactly at the clip end (not a quarter frame earlier): at a hard cut the output frame can lie
        # a hair before the start of the next clip, and then neither clip was drawn (one black frame).
        # Окно заканчивается ровно в конце клипа (а не на четверть кадра раньше): при жёстком стыке кадр вывода может
        # лежать чуть раньше начала следующего клипа, и тогда не рисовался ни один (один чёрный кадр).
        # A clip that is overlapped by its successor stays on a little longer than its own end (its last frame is
        # repeated): the successor is picked by frame time and its last fade frame is not fully opaque yet, so a
        # gap there showed the black background for one frame (flicker at the end of the transition).
        # Клип, перекрытый следующим, остаётся чуть дольше своего конца (повторяется последний кадр): следующий
        # выбирается по времени кадра, и его последний кадр затухания ещё не полностью непрозрачен — без запаса
        # в конце перехода на один кадр мелькал чёрный фон.
        enable_end = end + (frame * 2.0 if auto_out >= 0.01 and effect != "glitch" else 0.0)
        enable_expr = fx_enable if effect == "glitch" else "gte(t,{:.6f})*lt(t,{:.6f})".format(
            max(0.0, start - frame * 0.25), enable_end)
        filters.append(
            "[{}][{}]overlay=x={}:y={}:format=auto:eof_action=repeat:repeatlast=1:"
            "enable='{}'[{}]".format(
                last_video, label, overlay_x, overlay_y, enable_expr, out_label))
        last_video = out_label

    audio_label = None
    if want_audio:
        audio_labels = []
        for input_index, (clip, _, take_audio, _) in enumerate(used):
            if not take_audio:
                continue
            start, duration, _ = clip_geometry(clip)
            label = "a{}".format(len(audio_labels))
            track = tracks[clip["track_index"]]
            volume = max(0.0, min(1.0, float(track.get("volume", 1.0)) * clip_level(clip)))
            fade_in, fade_out = clip_audio_fades(track, clip)
            # Mono sound: mix down to one channel first, then back to the output layout (both sides get the same signal).
            # Моно-звук: сначала сведение в один канал, затем обратно в выходную раскладку (обе стороны одинаковы).
            mono_step = "aformat=channel_layouts=mono," if clip.get("mono") and layout_name != "mono" else ""
            chain = ("[{i}:a]" + mono_step + "aformat=sample_fmts=fltp:sample_rates={rate}:"
                     "channel_layouts={layout},{tempo}atrim=duration={d:.6f},"
                     "asetpts=PTS-STARTPTS,volume={v:.4f}").format(
                         i=input_index, rate=audio_rate, layout=layout_name,
                         tempo=atempo_filter(clip_speed(clip)),
                         d=duration, v=volume)
            if fade_in >= 0.01:
                chain += ",afade=t=in:st=0:d={:.4f}:curve=qsin".format(fade_in)
            if fade_out >= 0.01:
                chain += ",afade=t=out:st={:.4f}:d={:.4f}:curve=qsin".format(
                    max(0.0, duration - fade_out), fade_out)
            chain += ",adelay={}:all=1[{}]".format(int(round(start * 1000)), label)
            filters.append(chain)
            audio_labels.append(label)
        if audio_labels:
            joined = "".join("[{}]".format(x) for x in audio_labels)
            filters.append(
                "{}amix=inputs={}:duration=longest:dropout_transition=0:normalize=0,"
                "alimiter=limit=0.97:level=false[aout]".format(
                    joined, len(audio_labels)))
            # No apad / atrim / aresample here: with an endless apad and atrim after it newer ffmpeg versions (8.x)
            # produced audio frames without timestamps ("Queue input is backward in time", thousands of
            # "Non-monotonic DTS") and the render stood still. The length is limited by -t of the command.
            # Без apad / atrim / aresample: с бесконечным apad и atrim после него новые ffmpeg (8.x) выдавали
            # аудиокадры без меток времени, и рендер вставал. Длина ограничена параметром -t команды.
        else:
            filters.append("anullsrc=channel_layout={}:sample_rate={}[aout]".format(
                layout_name, audio_rate))
        audio_label = "aout"
    return command, filters, last_video, audio_label, total_duration


def build_render_command(tracks, output_path, preview=False, project_settings=None,
                         time_range=None, analyze=True, part=None, force_duration=None):
    """part: None = picture and sound together; "video" / "audio" = only that stream (pieces of a segmented render).
    part: None = картинка и звук вместе; "video" / "audio" = только этот поток (части посегментного рендера)."""
    settings = normalize_settings(project_settings)
    tracks = expand_loops(tracks)
    if time_range is not None:
        tracks = trim_tracks_to_range(tracks, time_range[0], time_range[1])
    if preview:
        settings.update({"container": ".mp4", "video_codec": "H.264", "rate_mode": "vbr",
                         "video_bitrate": 1500, "video_max_bitrate": 2000,
                         "audio_codec": "AAC", "audio_sample_rate": 48000,
                         "audio_bitrate": 128, "audio_channels": 2,
                         "encoder_preset": "ultrafast"})
        width, height, fps = 640, 360, 25.0
    else:
        width = int(settings["width"]); height = int(settings["height"])
        fps = float(settings["fps"])
    extension = os.path.splitext(output_path)[1].lower()
    container = CONTAINERS.get(extension, CONTAINERS[settings["container"]])
    if settings["video_codec"] not in container["video"]:
        settings["video_codec"] = container["video"][0]
    if settings["audio_codec"] not in container["audio"]:
        settings["audio_codec"] = container["audio"][0]
    audio_args, audio_rate, audio_channels = audio_encoder_args(settings)
    command, filters, video, audio, duration = _compose(
        tracks, width, height, fps, part != "video", audio_rate, audio_channels, analyze,
        want_video=(part != "audio"), force_duration=force_duration)
    if part == "audio":
        command += ["-filter_complex", ";".join(filters), "-map", "[{}]".format(audio),
                    "-t", str(duration), "-vn"]
        command += audio_args
        command += ["-progress", "pipe:1", "-nostats", output_path]
        return command, duration
    filters.append("[{}]format=yuv420p[vout]".format(video))
    command += ["-filter_complex", ";".join(filters), "-map", "[vout]"]
    if part != "video":
        command += ["-map", "[{}]".format(audio)]
    command += ["-t", str(duration), "-r", fps_rational(fps)]
    command += video_encoder_args(settings, fps)
    if part == "video":
        command += ["-an"]
    else:
        command += audio_args
    if settings["video_codec"] == "H.265" and extension in (".mp4", ".mov"):
        command += ["-tag:v", "hvc1"]
    if container["faststart"]:
        command += ["-movflags", "+faststart"]
    command += ["-progress", "pipe:1", "-nostats", output_path]
    return command, duration


SEGMENT_MIN_CLIPS = 12      # more simultaneously used picture clips than this -> segmented render
SEGMENT_MAX_OPEN = 8        # picture clips (= open input files) per segment


def video_clip_list(tracks):
    """Picture clips that really go into the render (visible track, file present).
    Клипы с картинкой, которые реально попадают в рендер (видимая дорожка, файл на месте)."""
    result = []
    for track in tracks:
        if not track.get("visible", True):
            continue
        for clip in track.get("clips", []):
            if clip.get("kind") in ("video", "image", "text") and not clip_missing(clip):
                result.append((track, clip))
    return result


def plan_segments(tracks, fps, max_open=SEGMENT_MAX_OPEN):
    """Cut points [(a, b), ...] for a segmented render, or [] when one pass is fine.

    ffmpeg opens every input of the filter graph right at the start and keeps its first frames: with 80 clips
    that is several GB. Here the timeline is cut into pieces with at most max_open picture clips each. A cut is
    placed only where nothing is changing: not inside a fade / transition / text animation and not inside a clip
    with motion or stabilisation (those depend on the clip as a whole). Cuts lie on frame boundaries.
    ffmpeg открывает ВСЕ входы графа сразу и держит их первые кадры: для 80 клипов это несколько ГБ. Здесь
    таймлайн режется на куски не более чем с max_open клипами. Разрез ставится только там, где ничего не
    меняется: не внутри затухания / перехода / анимации текста и не внутри клипа с движением или стабилизацией.
    Разрезы лежат на границах кадров."""
    items = video_clip_list(tracks)
    if len(items) <= SEGMENT_MIN_CLIPS:
        return []
    fps = max(1.0, float(fps))
    total = 0.0
    for track in tracks:
        for clip in track.get("clips", []):
            total = max(total, float(clip["start"]) + float(clip["duration"]))
    spans = []
    zones = []
    for track, clip in items:
        start, duration, end = clip_geometry(clip)
        spans.append((start, end))
        auto_in, _ = clip_transition_durations(track, clip)
        fade_in, fade_out = clip_video_fades(track, clip)
        zones.append((start, start + max(fade_in, auto_in)))
        zones.append((end - fade_out, end))
        if clip.get("kind") == "text":
            _, anim_len = text_anim(clip)
            zones.append((start, start + anim_len))
        if clip_motion(clip) is not None or clip_stabilize(clip):
            zones.append((start, end))
    eps = 0.5 / fps

    def snap(t):
        return round(t * fps) / fps

    candidates = set()
    for start, end in spans:
        for t in (snap(start), snap(end)):
            if eps < t < total - eps and not any(z0 + eps < t < z1 - eps for z0, z1 in zones):
                candidates.add(t)
    candidates = sorted(candidates)

    def open_count(a, b):
        return sum(1 for s, e in spans if min(e, b) - max(s, a) > 0.01)

    cuts = []
    a = 0.0
    previous = None
    for t in candidates:
        if t <= a + eps:
            continue
        if open_count(a, t) > max_open and previous is not None:
            cuts.append((a, previous))
            a = previous
            previous = t if t > a + eps else None
            continue
        previous = t
    cuts.append((a, total))
    return cuts if len(cuts) > 1 else []


def _seamless_loop(filters, video, duration, audio=None):
    """Smooth loop: the first part is cut off the start and appended to the end with a cross-fade,
    so the last frame flows into the new first frame.
    Плавная петля: начало отрезается и добавляется в конец с переходом,
    так что последний кадр плавно переходит в новый первый."""
    fade = min(1.0, duration / 3.0)
    if fade < 0.2:
        return video, duration
    filters.append("[{}]split[slp1][slp2]".format(video))
    filters.append("[slp1]trim=start={:.4f}:end={:.4f},setpts=PTS-STARTPTS[slpm]".format(
        fade, duration))
    filters.append("[slp2]trim=start=0:end={:.4f},setpts=PTS-STARTPTS[slph]".format(fade))
    filters.append("[slpm][slph]xfade=transition=fade:duration={:.4f}:offset={:.4f}[slpo]".format(
        fade, max(0.0, duration - 2.0 * fade)))
    if audio:
        # The same cut-and-cross-fade for the sound. / То же самое для звука.
        # (acrossfade after asplit produces no output in ffmpeg, so the cross-fade is built
        # from afade + amix + concat.) / (acrossfade после asplit в ffmpeg даёт пустой результат,
        # поэтому переход собран из afade + amix + concat.)
        filters.append("[{}]asplit=3[sla1][sla2][sla3]".format(audio))
        filters.append("[sla1]atrim=start={:.4f}:end={:.4f},asetpts=PTS-STARTPTS[slab]".format(
            fade, duration - fade))
        filters.append("[sla2]atrim=start={:.4f}:end={:.4f},asetpts=PTS-STARTPTS,"
                       "afade=t=out:d={:.4f}[slat]".format(duration - fade, duration, fade))
        filters.append("[sla3]atrim=start=0:end={:.4f},asetpts=PTS-STARTPTS,"
                       "afade=t=in:d={:.4f}[slah]".format(fade, fade))
        filters.append("[slat][slah]amix=inputs=2:normalize=0:duration=longest[slax]")
        filters.append("[slab][slax]concat=n=2:v=0:a=1[slao]")
        return "slpo", duration - fade, "slao"
    return "slpo", duration - fade, None


# Codecs offered for the animation export (first one = default). / Кодеки для экспорта анимации (первый — по умолчанию).
ANIM_CODECS = {"mp4": ("h264", "h265", "av1"), "webm": ("vp9", "vp8", "av1")}
_ANIM_ENCODERS = {"h264": ("libx264",), "h265": ("libx265",), "vp9": ("libvpx-vp9",),
                  "vp8": ("libvpx",), "av1": ("libsvtav1", "libaom-av1")}


def anim_encoder(fmt, codec=None):
    """Encoder name for an animation format and codec; falls back to the default codec. / Имя кодировщика для формата и кодека анимации; иначе кодек по умолчанию."""
    allowed = ANIM_CODECS.get(fmt, ANIM_CODECS["mp4"])
    if codec not in allowed:
        codec = allowed[0]
    names = _ANIM_ENCODERS[codec]
    for name in names:
        if has_encoder(name):
            return name
    return names[0]


def anim_codecs(fmt):
    """Codecs of the format whose encoder exists in this FFmpeg. / Кодеки формата, чей кодировщик есть в этом FFmpeg."""
    return [c for c in ANIM_CODECS.get(fmt, ()) if any(has_encoder(n) for n in _ANIM_ENCODERS[c])]


ANIM_PRESETS = {"fast": ("veryfast", 5), "medium": ("medium", 2), "slow": ("slow", 1)}


def build_gif_command(tracks, output_path, gif_width=640, gif_height=None, gif_fps=12,
                      loop=True, smooth=True, project_settings=None, time_range=None,
                      seamless=False, fmt="gif", bitrate=1500, mode="vbr",
                      quality="medium", no_audio=True, crop=None, codec=None, analyze=True):
    """Animation export: GIF, MP4 or WEBM. / Экспорт анимации: GIF, MP4 или WEBM."""
    settings = normalize_settings(project_settings)
    tracks = expand_loops(tracks)
    if time_range is not None:
        tracks = trim_tracks_to_range(tracks, time_range[0], time_range[1])
    width, height = int(settings["width"]), int(settings["height"])
    gif_width = max(16, int(gif_width) // 2 * 2)
    if gif_height is None:
        gif_height = int(round(gif_width * height / float(width)))
    gif_height = max(16, int(gif_height) // 2 * 2)
    gif_fps = max(1, min(120, int(round(float(gif_fps)))))
    fmt = str(fmt).lower()
    with_audio = fmt in ("mp4", "webm") and not no_audio
    command, filters, video, audio, duration = _compose(
        tracks, width, height, float(settings["fps"]), want_audio=with_audio, analyze=analyze)
    if seamless:
        video, duration, looped_audio = _seamless_loop(
            filters, video, duration, audio if with_audio else None)
        if looped_audio:
            audio = looped_audio
    cut = ""
    if crop:
        # Exported part of the frame (project pixels). / Экспортируемая часть кадра (пиксели проекта).
        cx = max(0, min(width - 16, int(crop[0]) // 2 * 2))
        cy = max(0, min(height - 16, int(crop[1]) // 2 * 2))
        cw = max(16, min(width - cx, int(crop[2])) // 2 * 2)
        ch = max(16, min(height - cy, int(crop[3])) // 2 * 2)
        if (cx, cy, cw, ch) != (0, 0, width, height):
            cut = "crop={}:{}:{}:{},".format(cw, ch, cx, cy)
    if fmt == "gif":
        filters.append("[{}]{}fps={},scale={}:{}:flags=lanczos,split[ga][gb]".format(
            video, cut, gif_fps, gif_width, gif_height))
        filters.append("[ga]palettegen=stats_mode=diff[gp]")
        filters.append("[gb][gp]paletteuse=dither={}:diff_mode=rectangle[gout]".format(
            "floyd_steinberg" if smooth else "bayer:bayer_scale=5"))
        command += ["-filter_complex", ";".join(filters), "-map", "[gout]",
                    "-loop", "0" if loop else "-1", "-t", str(duration),
                    "-progress", "pipe:1", "-nostats", output_path]
        return command, duration
    filters.append("[{}]{}fps={},scale={}:{}:flags=lanczos,format=yuv420p[aout_v]".format(
        video, cut, gif_fps, gif_width, gif_height))
    rate = max(50, int(bitrate))
    preset, cpu_used = ANIM_PRESETS.get(quality, ANIM_PRESETS["medium"])
    encoder = anim_encoder(fmt, codec)
    if mode == "cbr" and encoder != "libsvtav1":
        rate_args = ["-b:v", "{}k".format(rate), "-minrate", "{}k".format(rate),
                     "-maxrate", "{}k".format(rate), "-bufsize", "{}k".format(rate * 2)]
    elif mode == "cbr":
        rate_args = ["-b:v", "{}k".format(rate), "-svtav1-params", "rc=2"]
    elif encoder in ("libsvtav1", "libaom-av1"):
        rate_args = ["-b:v", "{}k".format(rate)]
    else:
        rate_args = ["-b:v", "{}k".format(rate), "-maxrate", "{}k".format(int(rate * 1.5)),
                     "-bufsize", "{}k".format(rate * 3)]
    command += ["-filter_complex", ";".join(filters), "-map", "[aout_v]"]
    if with_audio and audio:
        command += ["-map", "[{}]".format(audio)]
    hardware = gpu_encoder(encoder) if (_GPU["on"] and fmt in ("mp4", "webm")) else None
    if hardware:
        command += gpu_args(hardware, "fast" if quality == "fast" else (
            "slow" if quality == "slow" else "medium"), mode, rate, int(rate * 1.5))
        rate_args = []
    else:
        command += ["-c:v", encoder]
    if hardware:
        pass
    elif encoder in ("libx264", "libx265"):
        command += ["-preset", preset]
    elif encoder == "libsvtav1":
        command += ["-preset", str({"fast": 10, "medium": 8, "slow": 5}.get(quality, 8))]
    elif encoder == "libaom-av1":
        command += ["-cpu-used", str({"fast": 8, "medium": 6, "slow": 4}.get(quality, 6)),
                    "-row-mt", "1"]
    elif encoder == "libvpx":
        command += ["-deadline", "good", "-cpu-used", str(min(cpu_used, 5))]
    else:
        command += ["-deadline", "good", "-cpu-used", str(cpu_used), "-row-mt", "1"]
    command += rate_args
    if encoder == "libx265" and not hardware:
        command += ["-x265-params", "log-level=error"]
    if encoder == "libx265" and fmt == "mp4":
        command += ["-tag:v", "hvc1"]
    if fmt == "mp4":
        command += ["-movflags", "+faststart"]
    if with_audio and audio:
        command += ["-c:a", "libopus", "-b:a", "96k"] if fmt == "webm" else [
            "-c:a", "aac", "-b:a", "128k"]
    command += ["-t", str(duration), "-progress", "pipe:1", "-nostats", output_path]
    return command, duration


def process_memory_mb(pid):
    """Resident memory of a process in MB or None. / Занятая процессом память в МБ или None."""
    try:
        import psutil
        return int(psutil.Process(pid).memory_info().rss / 1048576)
    except Exception:
        pass
    try:
        with open("/proc/%d/status" % pid) as handle:
            return int(handle.read().split("VmRSS:")[1].split()[0]) // 1024
    except Exception:
        pass
    try:
        import ctypes
        from ctypes import wintypes

        class Counters(ctypes.Structure):
            _fields_ = [("cb", wintypes.DWORD), ("PageFaultCount", wintypes.DWORD),
                        ("PeakWorkingSetSize", ctypes.c_size_t), ("WorkingSetSize", ctypes.c_size_t),
                        ("QuotaPeakPagedPoolUsage", ctypes.c_size_t), ("QuotaPagedPoolUsage", ctypes.c_size_t),
                        ("QuotaPeakNonPagedPoolUsage", ctypes.c_size_t), ("QuotaNonPagedPoolUsage", ctypes.c_size_t),
                        ("PagefileUsage", ctypes.c_size_t), ("PeakPagefileUsage", ctypes.c_size_t)]
        handle = ctypes.windll.kernel32.OpenProcess(0x1000 | 0x0400, False, pid)
        if handle:
            counters = Counters()
            counters.cb = ctypes.sizeof(counters)
            ok = ctypes.windll.psapi.GetProcessMemoryInfo(handle, ctypes.byref(counters), counters.cb)
            ctypes.windll.kernel32.CloseHandle(handle)
            if ok:
                return int(counters.WorkingSetSize / 1048576)
    except Exception:
        pass
    return None


def free_memory_mb():
    """(free, total) memory of the computer in MB or None. / (свободно, всего) памяти компьютера в МБ или None."""
    try:
        import psutil
        info = psutil.virtual_memory()
        return int(info.available / 1048576), int(info.total / 1048576)
    except Exception:
        pass
    try:
        values = {}
        with open("/proc/meminfo") as handle:
            for line in handle:
                key, _, rest = line.partition(":")
                values[key] = int(rest.split()[0]) // 1024
        return values["MemAvailable"], values["MemTotal"]
    except Exception:
        pass
    try:
        import ctypes

        class Status(ctypes.Structure):
            _fields_ = [("dwLength", ctypes.c_ulong), ("dwMemoryLoad", ctypes.c_ulong),
                        ("ullTotalPhys", ctypes.c_ulonglong), ("ullAvailPhys", ctypes.c_ulonglong),
                        ("ullTotalPageFile", ctypes.c_ulonglong), ("ullAvailPageFile", ctypes.c_ulonglong),
                        ("ullTotalVirtual", ctypes.c_ulonglong), ("ullAvailVirtual", ctypes.c_ulonglong),
                        ("ullAvailExtendedVirtual", ctypes.c_ulonglong)]
        status = Status()
        status.dwLength = ctypes.sizeof(status)
        ctypes.windll.kernel32.GlobalMemoryStatusEx(ctypes.byref(status))
        return int(status.ullAvailPhys / 1048576), int(status.ullTotalPhys / 1048576)
    except Exception:
        return None


_GRAPH_FILE_OPTION = []


def graph_file_option():
    """How this ffmpeg reads a filter graph from a file: "-/filter_complex" (ffmpeg 7 and newer) or the older
    "-filter_complex_script"; found out once by a tiny test run. Как этот ffmpeg читает граф фильтров из файла:
    "-/filter_complex" (ffmpeg 7 и новее) или старый "-filter_complex_script"; определяется один раз пробным запуском."""
    if _GRAPH_FILE_OPTION:
        return _GRAPH_FILE_OPTION[0]
    option = "-filter_complex_script"
    try:
        probe = os.path.join(assets_dir(), "probe.txt")
        with open(probe, "w", encoding="utf-8") as handle:
            handle.write("color=c=black:s=16x16:d=0.1[o]")
        result = run_tool([find_ffmpeg(), "-hide_banner", "-v", "error", "-/filter_complex", probe, "-map", "[o]",
                           "-frames:v", "1", "-f", "null", "-"], timeout=20)
        if result.returncode == 0:
            option = "-/filter_complex"
    except Exception:
        pass
    _GRAPH_FILE_OPTION.append(option)
    return option


COMMAND_LINE_LIMIT = 8000


def shorten_command(command):
    """Windows allows about 32,000 characters in a command line, and the filter graph of a project with many clips
    is longer than that ("[WinError 206] file name or extension too long"). A long graph therefore goes into a
    temporary file. Windows допускает в командной строке около 32 000 символов, а граф фильтров проекта с множеством
    клипов длиннее ("[WinError 206]"). Поэтому длинный граф записывается во временный файл."""
    try:
        position = command.index("-filter_complex")
    except ValueError:
        return command
    if len(subprocess.list2cmdline([str(a) for a in command])) <= COMMAND_LINE_LIMIT:
        return command
    path = os.path.join(assets_dir(), "graph.txt")
    with open(path, "w", encoding="utf-8", newline="\n") as handle:
        handle.write(command[position + 1])
    return command[:position] + [graph_file_option(), path] + command[position + 2:]


class RenderLog:
    """Render log file next to the output file. Writes are flushed at once, so the file is useful even if the program
    or the computer hangs; after close() nothing more is written (cancel just ends the log).
    Лог рендера рядом с выходным файлом. Записи сразу сбрасываются на диск, поэтому файл полезен, даже если программа
    или компьютер зависли; после close() ничего не пишется (отмена просто завершает лог)."""

    def __init__(self, path):
        self.path = path
        self.start = time.time()
        self.lock = threading.Lock()
        self.handle = None
        try:
            self.handle = open(path, "w", encoding="utf-8", errors="replace")
        except OSError:
            self.handle = None

    def write(self, text):
        with self.lock:
            if self.handle is None:
                return
            stamp = "[{:8.1f}s] ".format(time.time() - self.start)
            try:
                for line in str(text).splitlines() or [""]:
                    self.handle.write(stamp + line + "\n")
                self.handle.flush()
            except (OSError, ValueError):
                self.handle = None

    def close(self, text=None):
        if text:
            self.write(text)
        with self.lock:
            if self.handle is not None:
                try:
                    self.handle.close()
                except OSError:
                    pass
                self.handle = None


def render_log_path(output_path):
    """Log file name: output name with ".log" instead of the extension. / Имя лога: имя вывода с ".log" вместо расширения."""
    return os.path.splitext(output_path)[0] + ".log"


class RenderWorker(QThread):
    progress = Signal(int)
    completed = Signal(str)
    failed = Signal(str)

    def __init__(self, tracks, output_path, preview=False, project_settings=None,
                 gif_options=None, time_range=None, log_path=None):
        super().__init__()
        self.log = RenderLog(log_path) if log_path else None
        self.tracks = tracks
        self.output_path = output_path
        self.preview = preview
        self.project_settings = dict(project_settings or {})
        self.gif_options = gif_options
        self.time_range = time_range
        self.process = None
        self.cancel_requested = False
        self.used_gpu = False
        self.command = None
        self.graph_text = ""

    def cancel(self):
        self.cancel_requested = True
        if self.log:
            self.log.close("Cancelled by the user.")
        if self.process and self.process.poll() is None:
            self.process.terminate()

    def run(self):
        """Render; if a hardware encoder fails, one more try with the software encoder.
        Рендер; если аппаратный кодировщик не сработал, ещё одна попытка программным."""
        try:
            self._log_header()
            outcome = self._run_once()
            if outcome[0] == "failed" and self.used_gpu and not self.cancel_requested:
                if self.log:
                    self.log.write("Hardware encoder failed, trying the software encoder. / "
                                   "Аппаратный кодировщик не сработал, пробуем программный.")
                previous = gpu_enabled()
                set_gpu(False)
                try:
                    outcome = self._run_once()
                finally:
                    set_gpu(previous)
            kind, message = outcome
            if self.log:
                self.log.close("Result: {}{}".format(kind, ("\n" + message) if kind != "ok" else ""))
            if kind == "ok":
                self.progress.emit(100)
                self.completed.emit(self.output_path)
            else:
                self.failed.emit(message)
        except Exception as error:
            if self.log:
                self.log.close("Error: {}".format(error))
            self.failed.emit(str(error))
        finally:
            if self.log:
                self.log.close()
            cleanup_assets()

    def _log_header(self):
        """System, project and settings at the start of the log. / Система, проект и настройки в начале лога."""
        if not self.log:
            return
        clips = sum(len(track.get("clips", [])) for track in self.tracks)
        memory = free_memory_mb()
        self.log.write("SimpleCut render log")
        self.log.write("Time: " + time.strftime("%Y-%m-%d %H:%M:%S"))
        self.log.write("System: {} / Python {}".format(platform.platform(), sys.version.split()[0]))
        self.log.write("Processor threads: {}".format(os.cpu_count()))
        if memory:
            self.log.write("Memory: {} MB free of {} MB".format(memory[0], memory[1]))
        self.log.write("Output: " + self.output_path)
        self.log.write("Time range: {}".format(self.time_range))
        self.log.write("Tracks: {}, clips: {}".format(len(self.tracks), clips))
        self.log.write("Project settings: {}".format(self.project_settings))
        if self.gif_options:
            self.log.write("Animation options: {}".format(self.gif_options))

    def _watch_log(self, process, state):
        """Every few seconds: frame, speed, memory of ffmpeg and of the computer; a stall is visible as "no new frame for N s".
        Каждые несколько секунд: кадр, скорость, память ffmpeg и компьютера; зависание видно как «нет новых кадров N с»."""
        while process.poll() is None and self.log and self.log.handle is not None:
            time.sleep(5.0)
            if process.poll() is not None:
                break
            memory = free_memory_mb()
            self.log.write("progress: frame {} | fps {} | out_time {} | speed {} | size {} | dup {} | drop {} | "
                           "no new frame for {:.0f} s | ffmpeg memory {} MB | free memory {}".format(
                               state["frame"], state.get("fps", "?"), state.get("out_time", "?"),
                               state.get("speed", "?"), state.get("total_size", "?"), state.get("dup_frames", "?"),
                               state.get("drop_frames", "?"), time.time() - state["changed"],
                               process_memory_mb(process.pid), "{} MB".format(memory[0]) if memory else "?"))

    def _output_fps(self):
        """Frame rate of the output file (from "-r" or the animation settings). / Частота кадров выходного файла (из "-r" или настроек анимации)."""
        try:
            if "-r" in self.command:
                text = self.command[self.command.index("-r") + 1]
                top, _, bottom = text.partition("/")
                return float(top) / float(bottom or 1)
            if self.gif_options:
                return float(self.gif_options.get("gif_fps", 12))
        except (ValueError, ZeroDivisionError, IndexError):
            pass
        return 25.0

    def _run_once(self):
        """One attempt: returns ("ok" | "failed" | "cancelled", message). / Одна попытка: возвращает (результат, сообщение)."""
        self.used_gpu = False
        try:
            if self.gif_options:
                self.command, duration = build_gif_command(
                    self.tracks, self.output_path,
                    project_settings=self.project_settings,
                    time_range=self.time_range, **self.gif_options)
                return self._run_command(self.command, duration, 0, 99, self.output_path)
            tracks = expand_loops(self.tracks)
            if self.time_range is not None:
                tracks = trim_tracks_to_range(tracks, self.time_range[0], self.time_range[1])
            if not self.preview:
                settings = normalize_settings(self.project_settings)
                plan = plan_segments(tracks, float(settings["fps"]))
                if plan:
                    return self._run_segmented(tracks, plan)
            self.command, duration = build_render_command(
                self.tracks, self.output_path, self.preview,
                self.project_settings, time_range=self.time_range)
            return self._run_command(self.command, duration, 0, 99, self.output_path)
        except Exception as error:
            return "failed", str(error)

    def _run_segmented(self, tracks, plan):
        """Many clips: the sound in one pass, the picture in pieces with few open files each, then joined without
        re-encoding. Memory stays at the size of one piece instead of the whole project.
        Много клипов: звук одним проходом, картинка кусками с малым числом открытых файлов, затем склейка без
        перекодирования. Память равна одному куску, а не всему проекту."""
        settings = normalize_settings(self.project_settings)
        fps = float(settings["fps"])
        extension = os.path.splitext(self.output_path)[1].lower()
        folder = os.path.dirname(os.path.abspath(self.output_path))
        try:
            work = tempfile.mkdtemp(prefix="simplecut_parts_", dir=folder)
        except OSError:
            work = tempfile.mkdtemp(prefix="simplecut_parts_")
        if self.log:
            self.log.write("Segmented render: {} pieces, working folder {}".format(
                len(plan), work))
            for number, (a, b) in enumerate(plan):
                self.log.write("  piece {}: {:.3f} - {:.3f} s".format(number + 1, a, b))
        try:
            total = plan[-1][1]
            audio_file = os.path.join(work, "audio" + extension)
            command, duration = build_render_command(
                tracks, audio_file, False, self.project_settings, part="audio")
            self.command = command
            # Progress: sound 0-3 %, pieces 3-97 %, joining 97-99 %. / Прогресс: звук 0-3 %, куски 3-97 %, склейка 97-99 %.
            kind, message = self._run_command(command, duration, 0, 3, audio_file, by_time=True, label="audio")
            if kind != "ok":
                return kind, message
            parts = []
            done = 0.0
            for number, (a, b) in enumerate(plan):
                if self.cancel_requested:
                    return "cancelled", tr("RENDER_CANCELLED")
                piece = trim_tracks_to_range(tracks, a, b)
                part_file = os.path.join(work, "part{:03d}{}".format(number, extension))
                length = b - a
                command, length = build_render_command(
                    piece, part_file, False, self.project_settings, part="video", force_duration=length)
                self.command = command
                lo = 3 + 94.0 * done / total
                hi = 3 + 94.0 * (done + length) / total
                kind, message = self._run_command(command, length, lo, hi, part_file,
                                                  label="piece {}/{}".format(number + 1, len(plan)))
                if kind != "ok":
                    return kind, message
                parts.append(part_file)
                done += length
            listing = os.path.join(work, "parts.txt")
            with open(listing, "w", encoding="utf-8") as handle:
                for part_file in parts:
                    handle.write("file '{}'\n".format(part_file.replace("\\", "/").replace("'", "'\\''")))
            command = [find_ffmpeg(), "-y", "-hide_banner", "-loglevel", "error",
                       "-f", "concat", "-safe", "0", "-i", listing, "-i", audio_file,
                       "-map", "0:v", "-map", "1:a", "-c", "copy", "-t", "{:.6f}".format(total)]
            if settings["video_codec"] == "H.265" and extension in (".mp4", ".mov"):
                command += ["-tag:v", "hvc1"]
            container = CONTAINERS.get(extension, CONTAINERS[settings["container"]])
            if container["faststart"]:
                command += ["-movflags", "+faststart"]
            command += ["-progress", "pipe:1", "-nostats", self.output_path]
            self.command = command
            return self._run_command(command, total, 97, 99, self.output_path, by_time=True, label="join")
        finally:
            shutil.rmtree(work, ignore_errors=True)

    STALL_SECONDS = 180

    def _stall_guard(self, process, guard):
        """Stops an ffmpeg that has not advanced for STALL_SECONDS (so the bar never hangs forever).
        Останавливает ffmpeg, не продвигавшийся STALL_SECONDS секунд (чтобы полоса не висела вечно)."""
        while process.poll() is None:
            time.sleep(2.0)
            if time.time() - guard["mark"] > self.STALL_SECONDS and process.poll() is None:
                guard["stalled"] = True
                if self.log:
                    self.log.write("No progress for {} s, ffmpeg is stopped.".format(self.STALL_SECONDS))
                try:
                    process.kill()
                except OSError:
                    pass
                return

    def _run_command(self, command, duration, lo, hi, output, by_time=False, label=""):
        """Runs one ffmpeg command and maps its progress onto lo..hi percent.
        Запускает одну команду ffmpeg и переносит её прогресс на lo..hi процентов."""
        tail = []
        self.command = command
        self.used_gpu = self.used_gpu or any(
            isinstance(a, str) and a.split("_")[-1] in ("nvenc", "qsv", "amf", "videotoolbox")
            and a.startswith(("h264_", "hevc_", "av1_")) for a in command)
        self.graph_text = command[command.index("-filter_complex") + 1] if "-filter_complex" in command else ""
        if self.log:
            # More detailed ffmpeg messages (inputs, warnings) while logging. / Более подробные сообщения ffmpeg при ведении лога.
            if "-loglevel" in command:
                command[command.index("-loglevel") + 1] = "info"
            self.log.write("Step: {}".format(label or "render"))
            self.log.write("Hardware encoder: {}".format(self.used_gpu))
            self.log.write("Inputs: {}".format(command.count("-i")))
            self.log.write("ffmpeg command (filter graph below):")
            for position, argument in enumerate(command):
                if position and command[position - 1] == "-filter_complex":
                    self.log.write("  -filter_complex <{} characters>".format(len(argument)))
                else:
                    self.log.write("  " + str(argument))
            if self.graph_text:
                self.log.write("Filter graph:")
                self.log.write(self.graph_text.replace(";", ";\n"))
        command = shorten_command(command)
        if self.log and "-filter_complex" not in command and self.graph_text:
            self.log.write("The filter graph is too long for the command line, it is passed in a file ({}).".format(
                               graph_file_option()))
        try:
            self.process = subprocess.Popen(
                command, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                text=True, encoding="utf-8", errors="replace", creationflags=NO_WINDOW,
                stdin=subprocess.DEVNULL)
            register_process(self.process)   # killed on program exit / завершается при выходе
            watcher_state = {"frame": 0, "changed": time.time()}
            if self.log:
                self.log.write("ffmpeg started, process id {}".format(self.process.pid))
                threading.Thread(target=self._watch_log, args=(self.process, watcher_state), daemon=True).start()
            # Progress counts the written VIDEO frames. out_time_ms is the maximum over all streams, and the audio
            # is finished long before the (slow) video encoder: the bar would jump to 99 % and stay there.
            # Прогресс считает записанные КАДРЫ видео. out_time_ms — максимум по всем потокам, а звук готов гораздо
            # раньше (медленного) видеокодировщика: полоса прыгала бы на 99 % и застревала.
            total_frames = duration * (1.0 if by_time else self._output_fps())
            last = -1
            guard = {"value": None, "mark": time.time(), "stalled": False}
            threading.Thread(target=self._stall_guard, args=(self.process, guard), daemon=True).start()
            for line in self.process.stdout:
                if self.cancel_requested:
                    break
                line = line.strip()
                if self.log:
                    if line.startswith(PROGRESS_PREFIXES):
                        if line.startswith("frame="):
                            try:
                                frame_now = int(line.split("=", 1)[1])
                            except ValueError:
                                frame_now = watcher_state["frame"]
                            if frame_now != watcher_state["frame"]:
                                watcher_state["frame"], watcher_state["changed"] = frame_now, time.time()
                        elif line.startswith(("fps=", "out_time=", "speed=", "total_size=", "dup_frames=", "drop_frames=")):
                            watcher_state[line.split("=", 1)[0]] = line.split("=", 1)[1]
                    elif line:
                        self.log.write("ffmpeg: " + line)
                done = None
                if by_time and line.startswith("out_time_us="):
                    try:
                        done = int(line.split("=", 1)[1]) / 1e6
                    except ValueError:
                        done = None
                elif not by_time and line.startswith("frame="):
                    try:
                        done = int(line.split("=", 1)[1])
                    except ValueError:
                        done = None
                if done is not None and done != guard["value"]:
                    guard["value"], guard["mark"] = done, time.time()
                if done is not None and total_frames > 0:
                    value = int(lo + (hi - lo) * min(1.0, done / total_frames))
                    value = min(99, value)
                    if value > last:
                        last = value
                        self.progress.emit(value)
                elif line and not line.startswith(PROGRESS_PREFIXES):
                    tail = (tail + [line])[-12:]
            code = self.process.wait()
            if self.cancel_requested:
                if os.path.exists(output):
                    try:
                        os.remove(output)
                    except OSError:
                        pass
                return "cancelled", tr("RENDER_CANCELLED")
            if code == 0 and os.path.isfile(output):
                return "ok", ""
            message = tr("FFMPEG_FAILED").format(code)
            if guard["stalled"]:
                message = tr("RENDER_STALLED")
            if tail:
                message += "\n\n" + "\n".join(tail)
            if self.graph_text:
                message += "\n\n" + tr("FILTER_GRAPH") + "\n" + self.graph_text[:1200]
            return "failed", message
        except Exception as error:
            return "failed", str(error)
        finally:
            if self.process is not None:
                unregister_process(self.process)
                self.process = None
