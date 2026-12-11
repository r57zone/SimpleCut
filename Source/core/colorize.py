"""Preview color correction: mirrors the FFmpeg eq filter logic (YUV). / Цветокоррекция для предпросмотра: повторяет логику фильтра eq из FFmpeg (YUV)."""

try:
    import numpy as _np
except ImportError:
    _np = None

from PySide6.QtCore import Qt
from PySide6.QtGui import QImage

HAVE_NUMPY = _np is not None

PREVIEW_MAX_WIDTH = 960


def cc_active(cc):
    if not cc:
        return False
    return (abs(float(cc.get("brightness", 0.0))) > 0.005
            or abs(float(cc.get("contrast", 1.0)) - 1.0) > 0.005
            or abs(float(cc.get("saturation", 1.0)) - 1.0) > 0.005)


def cc_signature(cc):
    cc = cc or {}
    return (round(float(cc.get("brightness", 0.0)), 3),
            round(float(cc.get("contrast", 1.0)), 3),
            round(float(cc.get("saturation", 1.0)), 3))


def _clamp_channel(x):
    return max(0, min(255, int(round(x))))


def _lut_table(brightness, contrast):
    table = bytearray(256)
    for v in range(256):
        x = v / 255.0
        x = (x - 0.5) * contrast + 0.5 + brightness
        table[v] = _clamp_channel(x * 255.0)
    return bytes(table)


def apply_color_correction(image, cc, max_width=PREVIEW_MAX_WIDTH):
    """Applies the correction. Any error returns the original frame, so the preview never stalls. / Применяет коррекцию. Любая ошибка возвращает исходный кадр — превью не встаёт."""
    if image is None or image.isNull() or not cc_active(cc):
        return image
    try:
        if image.width() > max_width:
            image = image.scaledToWidth(max_width, Qt.SmoothTransformation)
        brightness = max(-1.0, min(1.0, float(cc.get("brightness", 0.0))))
        contrast = max(0.0, min(3.0, float(cc.get("contrast", 1.0))))
        saturation = max(0.0, min(3.0, float(cc.get("saturation", 1.0))))
        if _np is not None:
            return _apply_numpy(image, brightness, contrast, saturation)
        return _apply_lut(image, brightness, contrast)
    except Exception:
        return image


def _apply_numpy(image, brightness, contrast, saturation):
    src = image.convertToFormat(QImage.Format_RGBA8888)
    w, h = src.width(), src.height()
    if src.bytesPerLine() != w * 4:
        return _apply_lut(image, brightness, contrast)
    arr = _np.frombuffer(bytes(src.constBits()), dtype=_np.uint8)
    arr = arr.reshape(h, w, 4).astype(_np.float32)
    rgb = arr[..., :3] * (1.0 / 255.0)
    r, g, b = rgb[..., 0], rgb[..., 1], rgb[..., 2]
    y = 0.299 * r + 0.587 * g + 0.114 * b
    u = (b - y) * 0.564 + 0.5
    v = (r - y) * 0.713 + 0.5
    y = (y - 0.5) * contrast + 0.5 + brightness
    u = (u - 0.5) * saturation + 0.5
    v = (v - 0.5) * saturation + 0.5
    out = _np.empty((h, w, 4), dtype=_np.uint8)
    out[..., 0] = _np.clip((y + 1.402 * (v - 0.5)) * 255.0, 0, 255)
    out[..., 1] = _np.clip((y - 0.344 * (u - 0.5) - 0.714 * (v - 0.5)) * 255.0, 0, 255)
    out[..., 2] = _np.clip((y + 1.772 * (u - 0.5)) * 255.0, 0, 255)
    out[..., 3] = arr[..., 3]
    return QImage(out.tobytes(), w, h, w * 4, QImage.Format_RGBA8888).copy()


def _apply_lut(image, brightness, contrast):
    """Fallback path without numpy: brightness and contrast via a byte lookup table.
    Запасной путь без numpy: яркость и контраст таблицей байтов.

    RGB32 format: the alpha byte also goes through the table, but RGB32
    ignores it when drawing, so transparency is not corrupted.
    Формат RGB32: байт альфы тоже проходит через таблицу, но для RGB32
    он игнорируется при отрисовке, поэтому прозрачность не портится.
    """
    src = image.convertToFormat(QImage.Format_RGB32)
    w, h = src.width(), src.height()
    if src.bytesPerLine() != w * 4:
        return image
    table = _lut_table(brightness, contrast)
    data = bytes(src.constBits()).translate(table)
    return QImage(data, w, h, w * 4, QImage.Format_RGB32).copy()