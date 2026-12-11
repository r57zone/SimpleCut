import os
import sys
import json
import array
import uuid
import atexit
import shutil
import tempfile
import subprocess
import threading
import time

from PySide6.QtGui import QImage

FFMPEG_DIR = "ffmpeg"
NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)
# Background helpers (thumbnails, waveforms) run below normal priority so the GUI stays responsive.
# Фоновые помощники (превью, волна) работают с пониженным приоритетом, чтобы окно не тормозило.
LOW_PRIORITY = getattr(subprocess, "BELOW_NORMAL_PRIORITY_CLASS", 0)

VIDEO_EXTENSIONS = {".mp4", ".mkv", ".avi", ".mov", ".wmv", ".webm",
                    ".m4v", ".mpg", ".mpeg"}
AUDIO_EXTENSIONS = {".mp3", ".wav", ".aac", ".flac", ".ogg", ".m4a", ".wma"}
IMAGE_EXTENSIONS = {".jpg", ".jpeg", ".png", ".bmp", ".webp", ".gif"}

_ASSET_DIRS = []
_ACTIVE = set()                 # running helper processes / запущенные вспомогательные процессы
_ACTIVE_LOCK = threading.Lock()
_SHUTDOWN = threading.Event()   # set when the program is closing / ставится при закрытии программы
_SIZE_CACHE = {}
_IMAGE_CACHE = {}
_FRAME_CACHE = {}


def register_process(process):
    """Remember a helper process so that it can be killed on exit. / Запомнить процесс, чтобы завершить его при выходе."""
    if _SHUTDOWN.is_set():
        process.kill()
        raise RuntimeError("shutting down")
    with _ACTIVE_LOCK:
        _ACTIVE.add(process)


def unregister_process(process):
    with _ACTIVE_LOCK:
        _ACTIVE.discard(process)


def kill_active_processes():
    """Kill every running ffmpeg / ffprobe helper (program exit). / Завершить все запущенные ffmpeg / ffprobe (выход из программы)."""
    _SHUTDOWN.set()
    with _ACTIVE_LOCK:
        running = list(_ACTIVE)
    for process in running:
        try:
            process.kill()
        except Exception:
            pass


def run_tool(command, timeout=None, text=False, encoding=None, errors=None, low_priority=False):
    """subprocess.run replacement: no console, no stdin, killable on exit. / Замена subprocess.run: без консоли и stdin, можно убить при выходе."""
    process = subprocess.Popen(command, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                               stderr=subprocess.PIPE,
                               creationflags=NO_WINDOW | (LOW_PRIORITY if low_priority else 0), text=text,
                               encoding=encoding, errors=errors)
    try:
        register_process(process)
    except RuntimeError:
        process.wait()
        raise
    try:
        out, err = process.communicate(timeout=timeout)
    except subprocess.TimeoutExpired:
        process.kill()
        process.communicate()
        raise
    finally:
        unregister_process(process)
    return subprocess.CompletedProcess(command, process.returncode, out, err)


def app_dir():
    """Folder of the program: next to the .exe when frozen (PyInstaller), otherwise next to the scripts.
    Папка программы: рядом с .exe в собранной версии (PyInstaller), иначе рядом со скриптами."""
    if getattr(sys, "frozen", False):
        return os.path.dirname(os.path.abspath(sys.executable))
    try:
        return os.path.dirname(os.path.abspath(sys.argv[0]))
    except Exception:
        return os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


SETTINGS_NAME = "settings.ini"
OLD_SETTINGS_NAME = "simplecut_settings.ini"


def settings_path():
    """Path of the settings file (settings.ini next to the program). An existing old
    simplecut_settings.ini is copied once so that no settings are lost.
    Путь к файлу настроек (settings.ini рядом с программой). Существующий старый
    simplecut_settings.ini один раз копируется, чтобы настройки не пропали."""
    path = os.path.join(app_dir(), SETTINGS_NAME)
    old = os.path.join(app_dir(), OLD_SETTINGS_NAME)
    try:
        if not os.path.exists(path) and os.path.isfile(old):
            shutil.copy2(old, path)
    except OSError:
        pass
    return path


def _find_tool(name):
    """Windows: ffmpeg sits next to the program (or in the bin folder).
    Linux / macOS: first bin next to the program, then PATH and typical
    system directories (Homebrew, /usr/local/bin, /usr/bin, snap).
    Windows: ffmpeg лежит рядом с программой (или в папке bin).
    Linux / macOS: сначала bin рядом с программой, затем PATH и типичные
    системные каталоги (Homebrew, /usr/local/bin, /usr/bin, snap)."""
    base = app_dir()
    exe = name + (".exe" if sys.platform.startswith("win") else "")
    for folder in (FFMPEG_DIR, os.path.join(base, FFMPEG_DIR), os.path.join(base, "bin"), base):
        candidate = os.path.join(folder, exe)
        if os.path.isfile(candidate):
            return candidate
    found = shutil.which(name)
    if found:
        return found
    if not sys.platform.startswith("win"):
        for folder in ("/opt/homebrew/bin", "/usr/local/bin", "/usr/bin",
                       "/snap/bin", "/opt/local/bin"):
            candidate = os.path.join(folder, name)
            if os.path.isfile(candidate) and os.access(candidate, os.X_OK):
                return candidate
    return name


def ffmpeg_available():
    """True if both ffmpeg and ffprobe can be found. / True, если найдены и ffmpeg, и ffprobe."""
    for tool in (find_ffmpeg(), find_ffprobe()):
        if not (os.path.isfile(tool) or shutil.which(tool)):
            return False
    return True


def find_ffmpeg():
    return _find_tool("ffmpeg")


def find_ffprobe():
    return _find_tool("ffprobe")


def media_type(path):
    ext = os.path.splitext(path)[1].lower()
    if ext in AUDIO_EXTENSIONS:
        return "audio"
    if ext in IMAGE_EXTENSIONS:
        return "image"
    return "video"


def get_duration(path):
    try:
        result = run_tool(
            [find_ffprobe(), "-v", "error", "-show_entries", "format=duration",
             "-of", "default=noprint_wrappers=1:nokey=1", path],
            text=True, encoding="utf-8", errors="replace", timeout=15)
        if result.returncode == 0:
            return max(0.1, float(result.stdout.strip()))
    except Exception:
        pass
    return 10.0


def has_audio_stream(path):
    try:
        result = run_tool(
            [find_ffprobe(), "-v", "error", "-select_streams", "a:0",
             "-show_entries", "stream=codec_type", "-of", "csv=p=0", path],
            text=True, encoding="utf-8", errors="replace", timeout=10)
        return result.returncode == 0 and bool(result.stdout.strip())
    except Exception:
        return False


def get_display_size(path):
    """Frame size taking into account the rotation from metadata. / Размер кадра с учётом поворота из метаданных."""
    key = os.path.abspath(path)
    if key in _SIZE_CACHE:
        return _SIZE_CACHE[key]
    size = (0, 0)
    try:
        result = run_tool(
            [find_ffprobe(), "-v", "error", "-select_streams", "v:0",
             "-show_entries", "stream=width,height:stream_side_data=rotation",
             "-of", "json", path],
            text=True, encoding="utf-8", errors="replace", timeout=15)
        streams = json.loads(result.stdout or "{}").get("streams") or []
        if streams:
            width = int(streams[0].get("width") or 0)
            height = int(streams[0].get("height") or 0)
            rotation = 0
            for side in streams[0].get("side_data_list") or []:
                if "rotation" in side:
                    rotation = int(float(side["rotation"]))
            if abs(rotation) % 180 == 90:
                width, height = height, width
            size = (width, height)
    except Exception:
        pass
    if size == (0, 0):
        image = QImage(key)
        if not image.isNull():
            size = (image.width(), image.height())
    _SIZE_CACHE[key] = size
    return size


def load_image(path):
    key = os.path.abspath(path)
    try:
        stamp = os.path.getmtime(key)
    except OSError:
        return QImage()
    cached = _IMAGE_CACHE.get(key)
    if cached and cached[0] == stamp:
        return cached[1]
    image = QImage(key)
    _IMAGE_CACHE[key] = (stamp, image)
    return image


def extract_frame(path, seconds=0.0, low_priority=False):
    """Source frame. / Кадр исходника."""
    if media_type(path) == "image":
        return load_image(path)
    target = os.path.join(tempfile.gettempdir(),
                          "simplecut_frame_{}.png".format(uuid.uuid4().hex[:8]))
    try:
        run_tool(
            [find_ffmpeg(), "-y", "-hide_banner", "-loglevel", "error",
             "-ss", str(max(0.0, seconds)), "-i", path, "-frames:v", "1", target],
            timeout=40, low_priority=low_priority)
        image = QImage(target)
        return image.copy() if not image.isNull() else QImage()
    except Exception:
        return QImage()
    finally:
        try:
            os.remove(target)
        except OSError:
            pass


def extract_frame_cached(path, seconds=0.0):
    """Frame with a cache, for dialog backgrounds, so FFmpeg is not invoked repeatedly. / Кадр с кэшем — для фонов в диалогах, чтобы не дёргать FFmpeg повторно."""
    if not path or not os.path.isfile(path):
        return QImage()
    key = (os.path.abspath(path), round(float(seconds), 2))
    if key in _FRAME_CACHE:
        return _FRAME_CACHE[key]
    image = extract_frame(path, seconds)
    if len(_FRAME_CACHE) > 48:
        _FRAME_CACHE.clear()
    _FRAME_CACHE[key] = image
    return image


WAVE_PEAKS_PER_SECOND = 100
WAVE_SAMPLE_RATE = 2000


def compute_waveform(path, stop_event=None):
    """Loudness peaks for drawing the waveform: bytes 0..255, with
    WAVE_PEAKS_PER_SECOND values per second of audio. Empty bytes mean there is no audio
    or FFmpeg could not read it. Called from a background thread.
    Пики громкости для рисования волны: байты 0..255, по
    WAVE_PEAKS_PER_SECOND значений на секунду звука. Пустые байты — звука нет
    или FFmpeg не смог его прочитать. Вызывается из фонового потока."""
    bucket = WAVE_SAMPLE_RATE // WAVE_PEAKS_PER_SECOND
    chunk_bytes = bucket * 2 * 2048
    command = [find_ffmpeg(), "-v", "error", "-nostdin", "-i", path, "-vn",
               "-ac", "1", "-ar", str(WAVE_SAMPLE_RATE), "-f", "s16le", "-"]
    peaks = bytearray()
    try:
        process = subprocess.Popen(command, stdout=subprocess.PIPE, stdin=subprocess.DEVNULL,
                                   stderr=subprocess.DEVNULL,
                                   creationflags=NO_WINDOW | LOW_PRIORITY)
        register_process(process)
    except Exception:
        return b""
    leftover = b""
    try:
        while True:
            if stop_event is not None and stop_event.is_set():
                process.kill()
                return b""
            data = process.stdout.read(chunk_bytes)
            if not data:
                break
            time.sleep(0.002)  # give the GUI thread the GIL / отдать GIL потоку интерфейса
            data = leftover + data
            usable = len(data) // 2 * 2
            leftover = data[usable:]
            samples = array.array("h")
            samples.frombytes(data[:usable])
            if sys.byteorder == "big":
                samples.byteswap()
            for i in range(0, len(samples), bucket):
                part = samples[i:i + bucket]
                top = max(max(part), -min(part))
                level = (min(32768, top) / 32768.0) ** 0.7
                peaks.append(min(255, int(level * 255)))
    except Exception:
        return b""
    finally:
        try:
            if process.poll() is None:
                process.kill()
            process.stdout.close()
            process.wait(timeout=5)
        except Exception:
            pass
        unregister_process(process)
    return bytes(peaks)


def assets_dir():
    directory = tempfile.mkdtemp(prefix="simplecut_")
    _ASSET_DIRS.append(directory)
    return directory


_STAB_DIR = []


def stab_dir():
    """One temporary folder for the stabilisation analysis files (reused within a session). / Одна временная папка для файлов анализа стабилизации (на весь сеанс)."""
    if not _STAB_DIR or not os.path.isdir(_STAB_DIR[0]):
        _STAB_DIR[:] = [assets_dir()]
    return _STAB_DIR[0]


def cleanup_assets():
    while _ASSET_DIRS:
        shutil.rmtree(_ASSET_DIRS.pop(), ignore_errors=True)
    _FRAME_CACHE.clear()
        
_FRAME_CACHE = {}

atexit.register(cleanup_assets)