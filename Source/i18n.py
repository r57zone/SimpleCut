"""Simple translations: IDS_* keys and ini files in the lang folder next to the program. / Простые переводы: ключи IDS_* и ini-файлы в папке lang рядом с программой."""
import os

LANG_DIR_NAME = "lang"

DEFAULT_LANGUAGE = "English"
_LEGACY = {"ru": "Russian", "en": "English"}
_LOCALE_MAP = {"ru": "Russian", "en": "English", "de": "German", "it": "Italian",
               "es": "Spanish", "fr": "French", "pt": "Portuguese (Brazil)",
               "tr": "Turkish", "ja": "Japanese", "ko": "Korean", "ar": "Arabic",
               "zh_tw": "Chinese (Traditional)", "zh_hk": "Chinese (Traditional)",
               "zh": "Chinese (Simplified)"}

_current = DEFAULT_LANGUAGE
_data = {}
_fallback = {}


def _base_dir():
    """Next to the .exe when frozen (PyInstaller onefile unpacks the code to a temp folder), else next to this file.
    Рядом с .exe в собранной версии (onefile распаковывает код во временную папку), иначе рядом с файлом."""
    import sys
    if getattr(sys, "frozen", False):
        beside = os.path.dirname(os.path.abspath(sys.executable))
        if os.path.isdir(os.path.join(beside, LANG_DIR_NAME)):
            return beside
        bundled = getattr(sys, "_MEIPASS", "")
        if bundled and os.path.isdir(os.path.join(bundled, LANG_DIR_NAME)):
            return bundled
        return beside
    return os.path.dirname(os.path.abspath(__file__))


def _lang_dir():
    return os.path.join(_base_dir(), LANG_DIR_NAME)


def _parse_ini(path):
    result = {}
    if not os.path.isfile(path):
        return result
    try:
        with open(path, "r", encoding="utf-8") as file:
            for line in file:
                line = line.strip()
                if not line or line.startswith(("#", ";", "[")):
                    continue
                sep = "=" if "=" in line else (":" if ":" in line else None)
                if sep is None:
                    continue
                key, value = line.split(sep, 1)
                key = key.strip()
                value = value.strip()
                if len(value) >= 2 and value[0] == value[-1] == '"':
                    value = value[1:-1]  # optional quotes (old format) / необязательные кавычки (старый формат)
                if key:
                    result[key] = value
    except OSError:
        pass
    return result


def _system_locale_code():
    """System language code using only the standard library. / Код языка системы только средствами стандартной библиотеки."""
    import locale
    import sys
    codes = []
    try:
        if sys.platform.startswith("win"):
            import ctypes
            buffer = ctypes.create_unicode_buffer(85)
            if ctypes.windll.kernel32.GetUserDefaultLocaleName(buffer, 85):
                codes.append(buffer.value)
        elif sys.platform == "darwin":
            import subprocess
            out = subprocess.run(["defaults", "read", "-g", "AppleLocale"],
                                 capture_output=True, text=True, timeout=3).stdout.strip()
            if out:
                codes.append(out)
    except Exception:
        pass
    try:
        codes.append(locale.getlocale()[0] or "")
    except Exception:
        pass
    for name in ("LC_ALL", "LC_MESSAGES", "LANG", "LANGUAGE"):
        value = os.environ.get(name, "")
        if value:
            codes.append(value.split(":")[0])
    for code in codes:
        code = (code or "").replace("-", "_").split(".")[0].split("@")[0].lower()
        if code and code not in ("c", "posix"):
            return code
    return ""


def guess_language():
    """Default language is the system language (if a translation file exists for it). / Язык по умолчанию — язык системы (если для него есть файл перевода)."""
    code = _system_locale_code()
    if code.startswith("zh"):
        traditional = any(tag in code for tag in ("tw", "hk", "mo", "hant"))
        code = "zh_tw" if traditional else "zh"
    for key in (code, code.split("_")[0]):
        name = _LOCALE_MAP.get(key)
        if name and name in available_languages():
            return name
    return DEFAULT_LANGUAGE


def available_languages():
    folder = _lang_dir()
    if not os.path.isdir(folder):
        return [DEFAULT_LANGUAGE]
    names = sorted(os.path.splitext(f)[0] for f in os.listdir(folder)
                   if f.endswith(".ini"))
    return names or [DEFAULT_LANGUAGE]


def load_language(lang=None):
    global _current, _data, _fallback
    lang = _LEGACY.get(str(lang), lang) if lang else guess_language()
    _current = lang if lang in available_languages() else DEFAULT_LANGUAGE
    folder = _lang_dir()
    _data = _parse_ini(os.path.join(folder, _current + ".ini"))
    _fallback = _parse_ini(os.path.join(folder, DEFAULT_LANGUAGE + ".ini")) \
        if _current != DEFAULT_LANGUAGE else _data
    return _current


def current_language():
    return _current


def tr(key, default=""):
    value = _data.get(key)
    if not value:
        value = _fallback.get(key)
    return value or default or key


load_language(DEFAULT_LANGUAGE)