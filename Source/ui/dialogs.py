import os
import json
import base64

from PySide6.QtCore import Qt, QEvent, QSettings
from PySide6.QtGui import QPixmap, QColor
from PySide6.QtWidgets import (
    QDialog, QWidget, QLayout, QVBoxLayout, QHBoxLayout, QFormLayout, QComboBox, QSpinBox,
    QDoubleSpinBox, QCheckBox, QPushButton, QLabel, QGroupBox, QRadioButton,
    QButtonGroup, QLineEdit, QScrollArea, QFrame, QFileDialog, QMessageBox, QSlider,
    QColorDialog, QInputDialog, QSizePolicy, QMenu, QApplication
)

from core.model import (place_turn, CONTAINERS, VIDEO_CODEC_HINTS, AUDIO_CODEC_HINTS,
                        VIDEO_CODEC_LABELS, LOSSLESS_AUDIO, normalize_settings,
                        fps_rational, parse_float_text, default_color_correction)
from core.colorize import apply_color_correction
from core.media import app_dir, settings_path
from core.render import gpu_enabled, gpu_available, set_gpu
from colorpick import pick_color
from i18n import tr


def combo_int(combo, fallback):
    index = combo.currentIndex()
    text = combo.currentText().strip()
    if index >= 0 and text == combo.itemText(index):
        data = combo.itemData(index)
        if data is not None:
            return int(data)
    digits = "".join(ch for ch in text if ch.isdigit())
    return int(digits) if digits else fallback


PROFILES_KEY = "profiles/custom"


def load_user_profiles(app_settings):
    """Custom output profiles from the program INI: {name: settings}. / Свои профили вывода из INI программы: {имя: настройки}."""
    if app_settings is None:
        return {}
    try:
        raw = str(app_settings.value(PROFILES_KEY, "") or "")
        data = json.loads(base64.urlsafe_b64decode(raw.encode("ascii")).decode("utf-8"))
        return {str(k): normalize_settings(v) for k, v in data.items()
                if isinstance(v, dict)}
    except Exception:
        return {}


def save_user_profiles(app_settings, profiles):
    if app_settings is None:
        return
    raw = base64.urlsafe_b64encode(
        json.dumps(profiles, ensure_ascii=False).encode("utf-8")).decode("ascii")
    app_settings.setValue(PROFILES_KEY, raw)
    app_settings.sync()


class ColorCorrectionDialog(QDialog):
    """Live preview on a single frame: the main preview does not show the correction. / Живое превью на одном кадре: основной предпросмотр коррекцию не показывает."""

    PREVIEW_WIDTH = 460

    def __init__(self, cc, parent=None, sample=None):
        super().__init__(parent)
        self.setWindowTitle(tr("CC_TITLE"))
        self.setWindowFlags(self.windowFlags() | Qt.WindowMinimizeButtonHint
                            | Qt.WindowMaximizeButtonHint)
        self.setMinimumWidth(500)
        self.resize(560, 640)
        cc = cc or default_color_correction()
        self.sample = sample
        layout = QVBoxLayout(self)
        layout.setSpacing(8)

        self.preview_label = QLabel()
        self.preview_label.setAlignment(Qt.AlignCenter)
        self.preview_label.setMinimumHeight(200)
        self.preview_label.setStyleSheet("background:#0d1015; border:1px solid #343941;")
        # The preview grows with the window. / Предпросмотр растёт вместе с окном.
        self.preview_label.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Ignored)
        layout.addWidget(self.preview_label, 1)

        form = QFormLayout()
        form.setSpacing(8)
        form.setLabelAlignment(Qt.AlignRight | Qt.AlignVCenter)

        self.brightness = QSlider(Qt.Horizontal)
        self.brightness.setRange(-100, 100)
        self.brightness.setValue(int(float(cc.get("brightness", 0.0)) * 100))
        self.brightness_label = QLabel()
        self.brightness_label.setMinimumWidth(56)
        row = QHBoxLayout()
        row.addWidget(self.brightness, 1)
        row.addWidget(self.brightness_label)
        form.addRow(tr("BRIGHTNESS"), row)

        self.contrast = QSlider(Qt.Horizontal)
        self.contrast.setRange(0, 300)
        self.contrast.setValue(int(float(cc.get("contrast", 1.0)) * 100))
        self.contrast_label = QLabel()
        self.contrast_label.setMinimumWidth(56)
        row = QHBoxLayout()
        row.addWidget(self.contrast, 1)
        row.addWidget(self.contrast_label)
        form.addRow(tr("CONTRAST"), row)

        self.saturation = QSlider(Qt.Horizontal)
        self.saturation.setRange(0, 300)
        self.saturation.setValue(int(float(cc.get("saturation", 1.0)) * 100))
        self.saturation_label = QLabel()
        self.saturation_label.setMinimumWidth(56)
        row = QHBoxLayout()
        row.addWidget(self.saturation, 1)
        row.addWidget(self.saturation_label)
        form.addRow(tr("SATURATION"), row)
        layout.addLayout(form)

        hint = QLabel(tr("CC_HINT"))
        hint.setWordWrap(True)
        hint.setStyleSheet("color:#9aa3af; font-size:8pt;")
        layout.addWidget(hint)

        buttons = QHBoxLayout()
        reset = QPushButton(tr("RESET"))
        ok = QPushButton(tr("APPLY"))
        cancel = QPushButton(tr("CANCEL"))
        reset.clicked.connect(self._reset)
        ok.clicked.connect(self.accept)
        cancel.clicked.connect(self.reject)
        buttons.addWidget(reset)
        buttons.addStretch()
        buttons.addWidget(ok)
        buttons.addWidget(cancel)
        layout.addLayout(buttons)

        self.brightness.valueChanged.connect(self._update_labels)
        self.contrast.valueChanged.connect(self._update_labels)
        self.saturation.valueChanged.connect(self._update_labels)
        self._update_labels()

    def _current_cc(self):
        return {"brightness": self.brightness.value() / 100.0,
                "contrast": self.contrast.value() / 100.0,
                "saturation": self.saturation.value() / 100.0}

    def _update_labels(self, *_):
        self.brightness_label.setText("{:+d}".format(self.brightness.value()))
        self.contrast_label.setText("{} %".format(self.contrast.value()))
        self.saturation_label.setText("{} %".format(self.saturation.value()))
        self._refresh_preview()

    def _refresh_preview(self):
        if self.sample is None or self.sample.isNull():
            self.preview_label.setPixmap(QPixmap())
            self.preview_label.setText(tr("CC_NO_SAMPLE"))
            return
        out = apply_color_correction(self.sample, self._current_cc(), max_width=1280)
        pixmap = QPixmap.fromImage(out)
        self.preview_label.setPixmap(pixmap.scaled(
            max(100, self.preview_label.width() - 6), max(100, self.preview_label.height() - 6),
            Qt.KeepAspectRatio, Qt.SmoothTransformation))

    def resizeEvent(self, event):
        super().resizeEvent(event)
        self._refresh_preview()

    def _reset(self):
        self.brightness.setValue(0)
        self.contrast.setValue(100)
        self.saturation.setValue(100)

    def result_cc(self):
        return self._current_cc()


class GpuCheckBox(QCheckBox):
    """"GPU acceleration" in the export dialogs: switching it on runs a real test encode; the value is applied
    and saved (settings.ini) with commit(), i.e. when the dialog is accepted.
    «GPU-ускорение» в диалогах экспорта: при включении выполняется реальное тестовое кодирование; значение
    применяется и сохраняется (settings.ini) вызовом commit(), т.е. при подтверждении диалога."""

    def __init__(self, parent=None):
        super().__init__(tr("GPU_ACCEL"), parent)
        self.setChecked(gpu_enabled())
        self.toggled.connect(self._toggled)

    def _toggled(self, enabled):
        if not enabled:
            return
        QApplication.setOverrideCursor(Qt.WaitCursor)
        try:
            found = gpu_available()
        finally:
            QApplication.restoreOverrideCursor()
        if not found:
            QMessageBox.information(self, tr("GPU_ACCEL"), tr("GPU_NONE"))
            self.blockSignals(True)
            self.setChecked(False)
            self.blockSignals(False)

    def commit(self):
        set_gpu(self.isChecked())
        settings = QSettings(settings_path(), QSettings.IniFormat)
        settings.setValue("export/gpu", "true" if self.isChecked() else "false")
        settings.sync()


class OutputSettingsDialog(QDialog):
    """Left: file/format/video, right: audio/encoding/summary. / Слева файл/формат/видео, справа звук/кодирование/сводка."""

    ASPECTS = {
        "fullhd": (1920, 1080), "hd": (1280, 720), "uhd4k": (3840, 2160),
        "classic43": (1440, 1080), "ultrawide219": (2560, 1080),
        "vertical916": (1080, 1920), "square11": (1080, 1080),
        "social45": (1080, 1350), "three2": (1620, 1080), "custom": None,
    }
    FPS_ITEMS = (("FPS_23976", 23.976), ("FPS_24", 24.0), ("FPS_25", 25.0),
                 ("FPS_29970", 29.97), ("FPS_30", 30.0), ("FPS_50", 50.0),
                 ("FPS_59940", 59.94), ("FPS_60", 60.0))
    RATE_ITEMS = (("RATE_1500", 1500), ("RATE_2500", 2500), ("RATE_4000", 4000),
                  ("RATE_6000", 6000), ("RATE_8000", 8000), ("RATE_12000", 12000),
                  ("RATE_20000", 20000), ("RATE_28000", 28000), ("RATE_50000", 50000))
    AUDIO_PROFILES = {
        "custom": None,
        "standard": ("AAC", 48000, 192, 2),
        "high": ("AAC", 48000, 320, 2),
        "speech": ("AAC", 44100, 96, 1),
        "mp3": ("MP3", 44100, 192, 2),
        "webm": ("Opus", 48000, 160, 2),
        "pcm": ("PCM", 48000, 1411, 2),
        "ac3": ("AC3", 48000, 384, 2),
        "flac": ("FLAC", 48000, 192, 2),
    }
    DELIVERY = {
        "custom": None,
        "youtube": {
            "width": 1920, "height": 1080, "fps": 30.0, "container": ".mp4",
            "video_codec": "H.264", "rate_mode": "vbr", "video_bitrate": 10000,
            "video_max_bitrate": 14000, "audio_codec": "AAC", "audio_sample_rate": 48000,
            "audio_bitrate": 192, "audio_channels": 2, "encoder_preset": "medium"},
        "messenger": {
            "width": 1280, "height": 720, "fps": 30.0, "container": ".mp4",
            "video_codec": "H.264", "rate_mode": "vbr", "video_bitrate": 2500,
            "video_max_bitrate": 4000, "audio_codec": "AAC", "audio_sample_rate": 44100,
            "audio_bitrate": 128, "audio_channels": 2, "encoder_preset": "veryfast"},
        "social": {
            "width": 1080, "height": 1920, "fps": 30.0, "container": ".mp4",
            "video_codec": "H.264", "rate_mode": "vbr", "video_bitrate": 8000,
            "video_max_bitrate": 12000, "audio_codec": "AAC", "audio_sample_rate": 48000,
            "audio_bitrate": 160, "audio_channels": 2, "encoder_preset": "medium"},
        "archive": {
            "width": 1920, "height": 1080, "fps": 30.0, "container": ".mp4",
            "video_codec": "H.265", "rate_mode": "vbr", "video_bitrate": 16000,
            "video_max_bitrate": 22000, "audio_codec": "AAC", "audio_sample_rate": 48000,
            "audio_bitrate": 256, "audio_channels": 2, "encoder_preset": "slow"},
        "web": {
            "width": 1920, "height": 1080, "fps": 30.0, "container": ".webm",
            "video_codec": "VP9", "rate_mode": "vbr", "video_bitrate": 6000,
            "video_max_bitrate": 9000, "audio_codec": "Opus", "audio_sample_rate": 48000,
            "audio_bitrate": 160, "audio_channels": 2, "encoder_preset": "fast"},
        "av1": {
            "width": 1920, "height": 1080, "fps": 30.0, "container": ".webm",
            "video_codec": "AV1", "rate_mode": "vbr", "video_bitrate": 5000,
            "video_max_bitrate": 8000, "audio_codec": "Opus", "audio_sample_rate": 48000,
            "audio_bitrate": 160, "audio_channels": 2, "encoder_preset": "fast"},
        "dvd": {
            "width": 720, "height": 576, "fps": 25.0, "container": ".mpg",
            "video_codec": "MPEG-2", "rate_mode": "vbr", "video_bitrate": 6000,
            "video_max_bitrate": 8000, "audio_codec": "AC3", "audio_sample_rate": 48000,
            "audio_bitrate": 384, "audio_channels": 2, "encoder_preset": "medium"},
        "vcd": {
            "width": 352, "height": 288, "fps": 25.0, "container": ".mpg",
            "video_codec": "MPEG-1", "rate_mode": "cbr", "video_bitrate": 1150,
            "video_max_bitrate": 1150, "audio_codec": "MP2", "audio_sample_rate": 44100,
            "audio_bitrate": 224, "audio_channels": 2, "encoder_preset": "medium"},
        "avi_legacy": {
            "width": 720, "height": 576, "fps": 25.0, "container": ".avi",
            "video_codec": "MPEG-4", "rate_mode": "vbr", "video_bitrate": 2500,
            "video_max_bitrate": 4000, "audio_codec": "MP3", "audio_sample_rate": 44100,
            "audio_bitrate": 192, "audio_channels": 2, "encoder_preset": "medium"},
        "draft": {
            "width": 854, "height": 480, "fps": 25.0, "container": ".mp4",
            "video_codec": "H.264", "rate_mode": "vbr", "video_bitrate": 1500,
            "video_max_bitrate": 2500, "audio_codec": "AAC", "audio_sample_rate": 44100,
            "audio_bitrate": 96, "audio_channels": 2, "encoder_preset": "ultrafast"},
    }
    def __init__(self, settings, parent=None, output_path=None, with_output=True,
                 duration=0.0):
        super().__init__(parent)
        self.app_settings = getattr(parent, "app_settings", None)
        self.user_profiles = load_user_profiles(self.app_settings)
        self.setWindowTitle(tr("OS_TITLE_RENDER") if with_output else tr("OS_TITLE_PROJECT"))
        self.with_output = with_output
        self.output_path = None
        self.duration = max(0.0, float(duration))
        self._updating = True
        settings = normalize_settings(settings)

        outer = QVBoxLayout(self)
        outer.setContentsMargins(10, 10, 10, 10)
        outer.setSpacing(8)
        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QFrame.NoFrame)
        scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        body = QWidget()
        columns = QHBoxLayout(body)
        columns.setContentsMargins(0, 0, 6, 0)
        columns.setSpacing(10)
        left, right = QVBoxLayout(), QVBoxLayout()
        left.setSpacing(8)
        right.setSpacing(8)
        columns.addLayout(left, 11)
        columns.addLayout(right, 9)
        scroll.setWidget(body)
        outer.addWidget(scroll, 1)

        def compact(form):
            form.setSpacing(5)
            form.setContentsMargins(8, 4, 8, 6)
            form.setLabelAlignment(Qt.AlignRight | Qt.AlignVCenter)

        def hint(text):
            label = QLabel(text)
            label.setWordWrap(True)
            label.setStyleSheet("color:#9aa3af; font-size:8pt;")
            return label

        self.container_combo = QComboBox(self)
        for ext, info in CONTAINERS.items():
            self.container_combo.addItem(tr(info["label"]), ext)

        if with_output:
            group = QGroupBox(tr("OS_GROUP_OUTPUT"))
            form = QFormLayout(group)
            compact(form)
            self.folder_edit = QLineEdit()
            folder_button = QPushButton(tr("BROWSE"))
            folder_button.setFixedWidth(80)
            folder_button.clicked.connect(self._choose_folder)
            row = QHBoxLayout()
            row.setSpacing(5)
            row.addWidget(self.folder_edit, 1)
            row.addWidget(folder_button)
            form.addRow(tr("OS_FOLDER"), row)
            self.name_edit = QLineEdit()
            name_button = QPushButton(tr("BROWSE"))
            name_button.setFixedWidth(80)
            name_button.clicked.connect(self._choose_file)
            row = QHBoxLayout()
            row.setSpacing(5)
            row.addWidget(self.name_edit, 1)
            row.addWidget(name_button)
            form.addRow(tr("NAME_LABEL"), row)
            left.addWidget(group)
        else:
            self.folder_edit = self.name_edit = None

        group = QGroupBox(tr("OS_GROUP_FORMAT"))
        form = QFormLayout(group)
        compact(form)
        self.delivery_combo = QComboBox()
        for did in self.DELIVERY:
            self.delivery_combo.addItem(tr("DELIVERY_" + did.upper()), did)
        for name in sorted(self.user_profiles, key=str.lower):
            self.delivery_combo.addItem(name, "user:" + name)
        save_profile = QPushButton(tr("PROFILE_SAVE"))
        save_profile.setToolTip(tr("PROFILE_SAVE_TIP"))
        save_profile.clicked.connect(self._save_profile)
        row = QHBoxLayout()
        row.setSpacing(5)
        row.addWidget(self.delivery_combo, 1)
        row.addWidget(save_profile)
        form.addRow(tr("OS_PROFILE"), row)
        self.aspect_combo = QComboBox()
        for aid in self.ASPECTS:
            self.aspect_combo.addItem(tr("ASPECT_" + aid.upper()), aid)
        form.addRow(tr("OS_ASPECT"), self.aspect_combo)
        self.width_spin = QSpinBox()
        self.width_spin.setRange(16, 16384)
        self.width_spin.setSingleStep(2)
        self.height_spin = QSpinBox()
        self.height_spin.setRange(16, 16384)
        self.height_spin.setSingleStep(2)
        row = QHBoxLayout()
        row.setSpacing(5)
        row.addWidget(QLabel(tr("OS_WIDTH")))
        row.addWidget(self.width_spin, 1)
        row.addWidget(QLabel(tr("OS_HEIGHT")))
        row.addWidget(self.height_spin, 1)
        form.addRow(tr("OS_SIZE"), row)
        self.fps_combo = QComboBox()
        self.fps_combo.setEditable(True)
        for label, value in self.FPS_ITEMS:
            self.fps_combo.addItem(tr(label), value)
        form.addRow(tr("OS_FPS"), self.fps_combo)
        form.addRow("", hint(tr("OS_FPS_HINT")))
        left.addWidget(group)

        group = QGroupBox(tr("OS_GROUP_VIDEO"))
        form = QFormLayout(group)
        compact(form)
        form.addRow(tr("OS_CONTAINER"), self.container_combo)
        self.video_codec = QComboBox()
        form.addRow(tr("OS_VCODEC"), self.video_codec)
        self.codec_hint = hint("")
        form.addRow("", self.codec_hint)
        self.cbr_radio = QRadioButton("CBR")
        self.vbr_radio = QRadioButton("VBR")
        self.rate_group = QButtonGroup(self)
        self.rate_group.addButton(self.cbr_radio)
        self.rate_group.addButton(self.vbr_radio)
        row = QHBoxLayout()
        row.setSpacing(10)
        row.addWidget(self.cbr_radio)
        row.addWidget(self.vbr_radio)
        row.addStretch()
        form.addRow(tr("OS_BITRATE"), row)
        self.mode_hint = hint("")
        form.addRow("", self.mode_hint)
        self.video_bitrate = QComboBox()
        self.video_bitrate.setEditable(True)
        for label, value in self.RATE_ITEMS:
            self.video_bitrate.addItem(tr(label), value)
        form.addRow(tr("OS_RATE_AVG"), self.video_bitrate)
        self.video_max_bitrate = QComboBox()
        self.video_max_bitrate.setEditable(True)
        for label, value in self.RATE_ITEMS:
            self.video_max_bitrate.addItem(tr(label), value)
        form.addRow(tr("OS_RATE_MAX"), self.video_max_bitrate)
        left.addWidget(group)
        left.addStretch()

        group = QGroupBox(tr("OS_GROUP_AUDIO"))
        form = QFormLayout(group)
        compact(form)
        self.audio_profile = QComboBox()
        for aid in self.AUDIO_PROFILES:
            self.audio_profile.addItem(tr("AUDIOPROF_" + aid.upper()), aid)
        form.addRow(tr("OS_PROFILE"), self.audio_profile)
        self.audio_codec = QComboBox()
        form.addRow(tr("OS_ACODEC"), self.audio_codec)
        self.audio_codec_hint = hint("")
        form.addRow("", self.audio_codec_hint)
        self.audio_rate = QComboBox()
        self.audio_rate.addItems(["22050", "32000", "44100", "48000", "96000"])
        form.addRow(tr("OS_ARATE"), self.audio_rate)
        self.audio_channels = QComboBox()
        self.audio_channels.addItem(tr("OS_STEREO"), 2)
        self.audio_channels.addItem(tr("OS_MONO"), 1)
        form.addRow(tr("OS_CHANNELS"), self.audio_channels)
        self.audio_bitrate = QComboBox()
        self.audio_bitrate.setEditable(True)
        self.audio_bitrate.addItems(["64", "96", "128", "160", "192", "256", "320"])
        form.addRow(tr("OS_ABITRATE"), self.audio_bitrate)
        right.addWidget(group)

        group = QGroupBox(tr("OS_GROUP_ENCODING"))
        form = QFormLayout(group)
        compact(form)
        self.encoder_preset = QComboBox()
        self.encoder_preset.addItems(["ultrafast", "veryfast", "fast", "medium", "slow"])
        form.addRow(tr("OS_SPEED"), self.encoder_preset)
        form.addRow("", hint(tr("OS_SPEED_HINT")))
        if with_output:
            self.gpu_box = GpuCheckBox()
            form.addRow("", self.gpu_box)
            # Not saved: only for this export. / Не сохраняется: только для этого рендера.
            self.log_box = QCheckBox(tr("RENDER_LOG"))
            self.log_box.setToolTip(tr("RENDER_LOG_TIP"))
            form.addRow("", self.log_box)
        right.addWidget(group)

        group = QGroupBox(tr("OS_GROUP_SUMMARY"))
        box = QVBoxLayout(group)
        box.setContentsMargins(10, 6, 10, 8)
        self.summary_value = QLabel("")
        self.summary_value.setWordWrap(True)
        self.summary_value.setStyleSheet("color:#cfd8e3; font-size:9pt;")
        box.addWidget(self.summary_value)
        right.addWidget(group)
        right.addStretch()

        buttons = QHBoxLayout()
        buttons.setSpacing(8)
        ok_button = QPushButton(tr("OS_BUILD") if with_output else tr("APPLY"))
        ok_button.setMinimumWidth(120)
        ok_button.clicked.connect(self.accept)
        cancel_button = QPushButton(tr("CANCEL"))
        cancel_button.setMinimumWidth(100)
        cancel_button.clicked.connect(self.reject)
        buttons.addWidget(ok_button)
        buttons.addStretch()
        buttons.addWidget(cancel_button)
        outer.addLayout(buttons)

        self._fill(settings, output_path)
        self.container_combo.currentIndexChanged.connect(self._container_changed)
        self.delivery_combo.currentIndexChanged.connect(self._delivery_changed)
        self.aspect_combo.currentIndexChanged.connect(self._aspect_changed)
        self.video_codec.currentIndexChanged.connect(
            lambda *_: self._codec_changed(self._ckey(self.video_codec)))
        self.cbr_radio.toggled.connect(self._mode_changed)
        self.audio_profile.currentIndexChanged.connect(self._audio_profile_changed)
        self.audio_codec.currentIndexChanged.connect(
            lambda *_: self._audio_codec_changed(self._ckey(self.audio_codec)))
        self.width_spin.valueChanged.connect(self._mark_custom)
        self.height_spin.valueChanged.connect(self._mark_custom)
        for combo in (self.video_bitrate, self.video_max_bitrate, self.audio_rate,
                      self.audio_bitrate, self.audio_channels, self.encoder_preset):
            combo.currentIndexChanged.connect(self._mark_custom)
        for combo in (self.fps_combo, self.video_bitrate,
                      self.video_max_bitrate, self.audio_bitrate):
            combo.editTextChanged.connect(self._mark_custom)

        self._updating = True
        self._aspect_changed(self.aspect_combo.currentIndex())
        self._codec_changed(self._ckey(self.video_codec))
        self._mode_changed()
        self._audio_profile_changed(self.audio_profile.currentIndex())
        self._updating = False
        self._update_summary()
        # Width follows the content: otherwise the last group is clipped without scrolling.
        # Ширина по содержимому: иначе последняя группа обрезается без прокрутки.
        needed = body.sizeHint().width() + 60
        self.setMinimumWidth(min(1400, max(900, needed)))
        self.resize(max(1020, needed), 640)

    def _update_summary(self):
        if not hasattr(self, "summary_value"):
            return
        try:
            s = self.get_settings()
        except Exception:
            return
        total = int(round(self.duration))
        audio_rate = (s["audio_sample_rate"] * s["audio_channels"] * 16 / 1000.0
                      * (0.6 if s["audio_codec"] == "FLAC" else 1.0)
                      if s["audio_codec"] in LOSSLESS_AUDIO else s["audio_bitrate"])
        size_mb = (s["video_bitrate"] + audio_rate) * 1000.0 / 8.0 * self.duration / 1048576.0
        size = (tr("OS_SIZE_GB").format(size_mb / 1024.0) if size_mb >= 1024
                else tr("OS_SIZE_MB").format(size_mb))
        mode = ("CBR {}k".format(s["video_bitrate"]) if s["rate_mode"] == "cbr"
                else "VBR {}k / {}k".format(s["video_bitrate"], s["video_max_bitrate"]))
        audio = (s["audio_codec"] if s["audio_codec"] in LOSSLESS_AUDIO
                 else "{} {}k".format(s["audio_codec"], s["audio_bitrate"]))
        lines = [tr("OS_SUM_FRAME").format(s["width"], s["height"],
                                                 fps_rational(s["fps"])),
                 tr("OS_SUM_VIDEO").format(s["video_codec"], mode),
                 tr("OS_SUM_AUDIO").format(audio, s["audio_sample_rate"],
                                                tr("OS_STEREO") if s["audio_channels"] == 2 else tr("OS_MONO")),
                 tr("OS_SUM_CONTAINER").format(s["container"].lstrip(".").upper()),
                 tr("OS_SUM_SPEED").format(s["encoder_preset"])]
        if self.duration > 0:
            lines.append(tr("OS_SUM_DURATION").format(
                total // 60, total % 60, size))
        self.summary_value.setText("\n".join(lines))

    def _fill(self, settings, output_path):
        self.container_combo.setCurrentIndex(
            max(0, self.container_combo.findData(settings["container"])))
        self._rebuild_codec_lists(settings["video_codec"], settings["audio_codec"])
        self.width_spin.setValue(settings["width"])
        self.height_spin.setValue(settings["height"])
        aspect = "custom"
        for name, size in self.ASPECTS.items():
            if size == (settings["width"], settings["height"]):
                aspect = name
                break
        self.aspect_combo.setCurrentIndex(max(0, self.aspect_combo.findData(aspect)))
        fps_index = next((i for i, (_, v) in enumerate(self.FPS_ITEMS)
                          if abs(v - settings["fps"]) < 0.01), -1)
        if fps_index >= 0:
            self.fps_combo.setCurrentIndex(fps_index)
        else:
            self.fps_combo.setEditText("{:.3f}".format(settings["fps"]).replace(".", ","))
        self._set_ckey(self.video_codec, settings["video_codec"])
        (self.cbr_radio if settings["rate_mode"] == "cbr" else self.vbr_radio).setChecked(True)
        self._set_rate(self.video_bitrate, settings["video_bitrate"])
        self._set_rate(self.video_max_bitrate, settings["video_max_bitrate"])
        self._set_ckey(self.audio_codec, settings["audio_codec"])
        if self.audio_rate.findText(str(settings["audio_sample_rate"])) < 0:
            self.audio_rate.addItem(str(settings["audio_sample_rate"]))
        self.audio_rate.setCurrentText(str(settings["audio_sample_rate"]))
        self.audio_channels.setCurrentIndex(0 if settings["audio_channels"] == 2 else 1)
        self.audio_bitrate.setCurrentText(str(settings["audio_bitrate"]))
        matched = "custom"
        for name, values in self.AUDIO_PROFILES.items():
            if values == (settings["audio_codec"], settings["audio_sample_rate"],
                          settings["audio_bitrate"], settings["audio_channels"]):
                matched = name
                break
        self.audio_profile.setCurrentIndex(max(0, self.audio_profile.findData(matched)))
        self.encoder_preset.setCurrentText(settings["encoder_preset"])
        if self.with_output and output_path:
            self.folder_edit.setText(os.path.dirname(os.path.abspath(output_path)))
            self.name_edit.setText(os.path.basename(output_path))
        elif self.with_output:
            # Applying a profile must never change the output folder or file name.
            # Применение профиля не должно менять папку и имя выходного файла.
            if not self.folder_edit.text().strip():
                self.folder_edit.setText(os.path.join(os.path.expanduser("~"), "Videos"))
            if not self.name_edit.text().strip():
                self.name_edit.setText("Project" + settings["container"])

    def _set_rate(self, combo, value):
        index = combo.findData(int(value))
        if index >= 0:
            combo.setCurrentIndex(index)
        else:
            combo.setEditText(str(int(value)))

    def _rebuild_codec_lists(self, video_current, audio_current):
        info = CONTAINERS[self.container_combo.currentData()]
        for combo, allowed, current in ((self.video_codec, info["video"], video_current),
                                        (self.audio_codec, info["audio"], audio_current)):
            combo.blockSignals(True)
            combo.clear()
            for key in allowed:
                label = VIDEO_CODEC_LABELS.get(key, key) if combo is self.video_codec else key
                combo.addItem(label, key)
            self._set_ckey(combo, current if current in allowed else allowed[0])
            combo.blockSignals(False)

    @staticmethod
    def _ckey(combo):
        data = combo.currentData()
        return str(data) if data is not None else combo.currentText()

    @staticmethod
    def _set_ckey(combo, key):
        index = combo.findData(key)
        combo.setCurrentIndex(index if index >= 0 else 0)

    def _profile_values(self, profile_id):
        if isinstance(profile_id, str) and profile_id.startswith("user:"):
            return self.user_profiles.get(profile_id[5:])
        return self.DELIVERY.get(profile_id)

    def _save_profile(self):
        name, accepted = QInputDialog.getText(self, tr("PROFILE_SAVE_TITLE"),
                                              tr("PROFILE_NAME_PROMPT"))
        name = name.strip()[:48]
        if not accepted or not name:
            return
        self.user_profiles[name] = self.get_settings()
        save_user_profiles(self.app_settings, self.user_profiles)
        data = "user:" + name
        index = self.delivery_combo.findData(data)
        self.delivery_combo.blockSignals(True)
        if index < 0:
            self.delivery_combo.addItem(name, data)
            index = self.delivery_combo.count() - 1
        self.delivery_combo.setCurrentIndex(index)
        self.delivery_combo.blockSignals(False)

    def _mark_custom(self, *_):
        if not self._updating:
            self.delivery_combo.blockSignals(True)
            self.delivery_combo.setCurrentIndex(0)
            self.delivery_combo.blockSignals(False)
        self._update_summary()

    def _container_changed(self, *_):
        if self._updating:
            return
        self._updating = True
        self._rebuild_codec_lists(self._ckey(self.video_codec),
                                  self._ckey(self.audio_codec))
        if self.with_output and self.name_edit.text().strip():
            self.name_edit.setText(os.path.splitext(self.name_edit.text().strip())[0]
                                   + self.container_combo.currentData())
        self._updating = False
        self._codec_changed(self._ckey(self.video_codec))
        self._audio_codec_changed(self._ckey(self.audio_codec))
        self._mark_custom()

    def _delivery_changed(self, index):
        values = self._profile_values(self.delivery_combo.itemData(index))
        if not values:
            return
        previous = self._updating
        self._updating = True
        self._fill(values, None)
        self._aspect_changed(self.aspect_combo.currentIndex())
        self._codec_changed(self._ckey(self.video_codec))
        self._mode_changed()
        self._audio_profile_changed(self.audio_profile.currentIndex())
        self._updating = previous
        self._update_summary()

    def _aspect_changed(self, index):
        size = self.ASPECTS.get(self.aspect_combo.itemData(index))
        self.width_spin.setEnabled(size is None)
        self.height_spin.setEnabled(size is None)
        if size:
            previous = self._updating
            self._updating = True
            self.width_spin.setValue(size[0])
            self.height_spin.setValue(size[1])
            self._updating = previous
        self._mark_custom()

    def _codec_changed(self, text):
        self.codec_hint.setText(tr(VIDEO_CODEC_HINTS.get(text, "")))
        self._mark_custom()

    def _mode_changed(self, *_):
        cbr = self.cbr_radio.isChecked()
        self.video_max_bitrate.setEnabled(not cbr)
        self.mode_hint.setText(
            tr("OS_MODE_CBR_HINT") if cbr
            else tr("OS_MODE_VBR_HINT"))
        self._mark_custom()

    def _audio_profile_changed(self, index):
        values = self.AUDIO_PROFILES.get(self.audio_profile.itemData(index))
        custom = values is None
        for widget in (self.audio_codec, self.audio_rate,
                       self.audio_channels, self.audio_bitrate):
            widget.setEnabled(custom)
        if values:
            previous = self._updating
            self._updating = True
            codec, rate, bitrate, channels = values
            allowed = CONTAINERS[self.container_combo.currentData()]["audio"]
            self._set_ckey(self.audio_codec, codec if codec in allowed else allowed[0])
            if self.audio_rate.findText(str(rate)) < 0:
                self.audio_rate.addItem(str(rate))
            self.audio_rate.setCurrentText(str(rate))
            self.audio_bitrate.setCurrentText(str(bitrate))
            self.audio_channels.setCurrentIndex(0 if channels == 2 else 1)
            self._updating = previous
        self._audio_codec_changed(self._ckey(self.audio_codec))
        self._mark_custom()

    def _audio_codec_changed(self, text):
        self.audio_codec_hint.setText(tr(AUDIO_CODEC_HINTS.get(text, "")))
        self.audio_bitrate.setEnabled(text not in LOSSLESS_AUDIO
                                      and self.audio_profile.currentIndex() == 0)
        if text == "Opus":
            previous = self._updating
            self._updating = True
            self.audio_rate.setCurrentText("48000")
            self._updating = previous
        self._mark_custom()

    def _choose_folder(self):
        folder = QFileDialog.getExistingDirectory(self, tr("OS_CHOOSE_FOLDER"),
                                                  self.folder_edit.text())
        if folder:
            self.folder_edit.setText(folder)

    def _choose_file(self):
        filters = ";;".join("{} (*{})".format(tr(i["label"]), e) for e, i in CONTAINERS.items())
        start = os.path.join(self.folder_edit.text() or os.path.expanduser("~"),
                             self.name_edit.text() or "Project.mp4")
        path, _ = QFileDialog.getSaveFileName(self, tr("OS_SAVE_AS"), start,
                                              filters + ";;Все файлы (*.*)")
        if not path:
            return
        self.folder_edit.setText(os.path.dirname(path))
        self.name_edit.setText(os.path.basename(path))
        ext = os.path.splitext(path)[1].lower()
        if ext in CONTAINERS:
            self.container_combo.setCurrentIndex(self.container_combo.findData(ext))

    def accept(self):
        if self.with_output:
            folder = self.folder_edit.text().strip()
            name = self.name_edit.text().strip()
            if not folder or not name:
                QMessageBox.warning(self, tr("OS_GROUP_OUTPUT"), tr("OS_WARN_OUTPUT"))
                return
            if os.path.splitext(name)[1].lower() not in CONTAINERS:
                name += self.container_combo.currentData()
            try:
                os.makedirs(folder, exist_ok=True)
            except OSError as error:
                QMessageBox.warning(self, tr("OS_WARN_FOLDER"), str(error))
                return
            self.output_path = os.path.join(folder, name)
            self.gpu_box.commit()
        super().accept()

    def write_log(self):
        """Whether a render log file is wanted (not saved). / Нужен ли файл лога рендера (не сохраняется)."""
        return bool(self.with_output and self.log_box.isChecked())

    def get_settings(self):
        settings = {
            "width": max(16, self.width_spin.value() // 2 * 2),
            "height": max(16, self.height_spin.value() // 2 * 2),
            "fps": min(240.0, max(1.0, parse_float_text(self.fps_combo.currentText(), 30.0))),
            "container": self.container_combo.currentData(),
            "video_codec": self._ckey(self.video_codec) or "H.264",
            "rate_mode": "cbr" if self.cbr_radio.isChecked() else "vbr",
            "video_bitrate": combo_int(self.video_bitrate, 10000),
            "video_max_bitrate": combo_int(self.video_max_bitrate, 14000),
            "audio_codec": self._ckey(self.audio_codec) or "AAC",
            "audio_sample_rate": int(self.audio_rate.currentText() or 48000),
            "audio_bitrate": combo_int(self.audio_bitrate, 192),
            "audio_channels": int(self.audio_channels.currentData() or 2),
            "encoder_preset": self.encoder_preset.currentText() or "medium",
        }
        return normalize_settings(settings)


class GifExportDialog(QDialog):
    """File -> Export -> Animation (GIF / MP4 / WEBM): width and height are linked by aspect ratio.
    Файл → Экспорт → Анимация (GIF / MP4 / WEBM): ширина и высота связаны пропорцией."""

    GIF_RATES = (20, 25, 30)
    VIDEO_RATES = (25, 30, 60)
    BITRATES = (700, 1000, 1200, 1500, 2000)
    FORMATS = (("gif", "GIF"), ("mp4", "MP4"), ("webm", "WEBM"))

    SCALES = (3.0, 2.5, 2.0, 1.75, 1.5, 1.25, 1.0, 0.75, 0.5, 0.4, 0.3, 0.2, 0.1)

    def __init__(self, settings, parent=None, output_path=None, duration=0.0, frame_image=None):
        super().__init__(parent)
        self.setWindowTitle(tr("GIF_TITLE"))
        self.setMinimumWidth(640)
        self.duration = float(duration)
        self.output_path = None
        self._syncing = False
        settings = normalize_settings(settings)
        self._project_width = int(settings["width"])
        self._project_height = int(settings["height"])
        self._ratio = self._project_width / float(self._project_height)
        self._frame_image = frame_image
        self._crop = None                    # x, y, w, h in project pixels / в пикселях проекта
        self._scale = 1.0                    # current scale factor (1x = project size) / текущий масштаб (1x = размер проекта)

        layout = QVBoxLayout(self)
        form = QFormLayout()
        form.setSpacing(6)
        form.setLabelAlignment(Qt.AlignRight | Qt.AlignVCenter)

        self.format_combo = QComboBox()
        for key, label in self.FORMATS:
            self.format_combo.addItem(label, key)
        form.addRow(tr("ANIM_FORMAT"), self.format_combo)

        self.path_edit = QLineEdit()
        browse = QPushButton(tr("BROWSE"))
        browse.setFixedWidth(80)
        browse.clicked.connect(self._choose_file)
        row = QHBoxLayout()
        row.setSpacing(5)
        row.addWidget(self.path_edit, 1)
        row.addWidget(browse)
        form.addRow(tr("FILE_LABEL"), row)

        self.width_spin = QSpinBox()
        self.width_spin.setRange(16, 8192)
        self.width_spin.setSingleStep(2)
        self.height_spin = QSpinBox()
        self.height_spin.setRange(16, 8192)
        self.height_spin.setSingleStep(2)
        size_row = QHBoxLayout()
        size_row.setSpacing(5)
        size_row.addWidget(QLabel(tr("OS_WIDTH")))
        size_row.addWidget(self.width_spin, 1)
        size_row.addWidget(QLabel(tr("OS_HEIGHT")))
        size_row.addWidget(self.height_spin, 1)
        # Scale factors: one button right of the size fields. / Масштабы: одна кнопка справа от полей размера.
        self.scale_button = QPushButton()
        size_row.addWidget(self.scale_button)
        form.addRow(tr("GIF_SIZE"), size_row)

        self.keep_ratio = QCheckBox(tr("GIF_KEEP_RATIO"))
        self.keep_ratio.setChecked(True)
        form.addRow("", self.keep_ratio)

        scale_menu = QMenu(self.scale_button)
        for factor in self.SCALES:
            scale_menu.addAction(self._scale_text(factor)).triggered.connect(
                lambda _checked=False, f=factor: self._apply_size(f))
        self.scale_button.setMenu(scale_menu)
        crop_row = QHBoxLayout()
        crop_button = QPushButton(tr("GIF_CROP"))
        crop_button.clicked.connect(self._open_crop)
        crop_row.addWidget(crop_button)
        # Separate reset button: removes the crop and restores the project size (1x).
        # Отдельная кнопка сброса: убирает обрезку и возвращает размер проекта (1x).
        reset_button = QPushButton(tr("RESET"))
        reset_button.clicked.connect(self._reset_size)
        crop_row.addWidget(reset_button)
        crop_row.addStretch(1)
        form.addRow("", crop_row)

        # Frame rate: list + manual input. / Частота кадров: список + ручной ввод.
        self.rate_combo = QComboBox()
        self.rate_spin = QSpinBox()
        self.rate_spin.setRange(1, 120)
        self.rate_spin.setValue(30)
        rate_row = QHBoxLayout()
        rate_row.addWidget(self.rate_combo, 1)
        rate_row.addWidget(self.rate_spin)
        form.addRow(tr("GIF_FPS"), rate_row)

        # GIF-only options. / Параметры только для GIF.
        self.loop = QCheckBox(tr("GIF_LOOP"))
        self.loop.setChecked(True)
        form.addRow("", self.loop)
        self.smooth = QCheckBox(tr("GIF_SMOOTH"))
        self.smooth.setChecked(True)
        form.addRow("", self.smooth)

        # MP4 / WEBM options. / Параметры MP4 и WEBM.
        # Codec list depends on the format (only encoders that this FFmpeg has).
        # Список кодеков зависит от формата (только имеющиеся в этом FFmpeg кодировщики).
        self.codec_combo = QComboBox()
        self.codec_label = QLabel(tr("ANIM_CODEC"))
        form.addRow(self.codec_label, self.codec_combo)
        self.bitrate_combo = QComboBox()
        for value in self.BITRATES:
            self.bitrate_combo.addItem(tr("ANIM_BITRATE_ITEM").format(value), value)
        self.bitrate_combo.addItem(tr("ANIM_MANUAL"), None)
        self.bitrate_combo.setCurrentIndex(self.BITRATES.index(1500))
        self.bitrate_spin = QSpinBox()
        self.bitrate_spin.setRange(50, 100000)
        self.bitrate_spin.setSuffix(" kbit/s")
        self.bitrate_spin.setValue(1500)
        bitrate_row = QHBoxLayout()
        bitrate_row.addWidget(self.bitrate_combo, 1)
        bitrate_row.addWidget(self.bitrate_spin)
        self.bitrate_label = QLabel(tr("ANIM_BITRATE"))
        form.addRow(self.bitrate_label, bitrate_row)
        self.mode_combo = QComboBox()
        self.mode_combo.addItem(tr("ANIM_MODE_VBR"), "vbr")
        self.mode_combo.addItem(tr("ANIM_MODE_CBR"), "cbr")
        self.mode_label = QLabel(tr("ANIM_MODE"))
        form.addRow(self.mode_label, self.mode_combo)
        self.quality_combo = QComboBox()
        self.quality_combo.addItem(tr("ANIM_Q_FAST"), "fast")
        self.quality_combo.addItem(tr("ANIM_Q_MEDIUM"), "medium")
        self.quality_combo.addItem(tr("ANIM_Q_SLOW"), "slow")
        self.quality_combo.setCurrentIndex(1)
        self.quality_label = QLabel(tr("ANIM_QUALITY"))
        form.addRow(self.quality_label, self.quality_combo)
        self.no_audio = QCheckBox(tr("ANIM_NO_AUDIO"))
        self.no_audio.setChecked(True)
        form.addRow("", self.no_audio)
        # GPU encoding exists for MP4 / WebM only (a GIF is never encoded by the graphics card).
        # Кодирование на GPU есть только для MP4 / WebM (GIF видеокартой не кодируется).
        self.gpu_box = GpuCheckBox()
        form.addRow("", self.gpu_box)
        # The seamless loop is offered for every format. / Бесшовная петля — для всех форматов.
        self.seamless = QCheckBox(tr("GIF_SEAMLESS"))
        form.addRow("", self.seamless)
        self._video_rows = (self.codec_label, self.codec_combo, self.bitrate_label, self.bitrate_combo, self.bitrate_spin,
                            self.mode_label, self.mode_combo, self.quality_label,
                            self.quality_combo, self.no_audio, self.gpu_box)
        self._gif_rows = (self.loop, self.smooth)
        layout.addLayout(form)

        self.hint = QLabel("")
        self.hint.setWordWrap(True)
        self.hint.setStyleSheet("color:#9aa3af; font-size:8pt;")
        layout.addWidget(self.hint)

        buttons = QHBoxLayout()
        ok = QPushButton(tr("GIF_EXPORT"))
        cancel = QPushButton(tr("CANCEL"))
        ok.clicked.connect(self.accept)
        cancel.clicked.connect(self.reject)
        buttons.addWidget(ok)
        buttons.addStretch()
        buttons.addWidget(cancel)
        layout.addLayout(buttons)

        base = output_path or os.path.join(os.path.expanduser("~"), "Videos", "Project.gif")
        self.path_edit.setText(os.path.splitext(base)[0] + ".gif")

        self._fill_rates()
        self._apply_size(1.0)
        self._format_changed()
        self.width_spin.valueChanged.connect(self._width_changed)
        self.height_spin.valueChanged.connect(self._height_changed)
        self.keep_ratio.toggled.connect(self._ratio_toggled)
        self.format_combo.currentIndexChanged.connect(self._format_changed)
        self.rate_combo.currentIndexChanged.connect(self._rate_changed)
        self.rate_spin.valueChanged.connect(self._update_hint)
        self.bitrate_combo.currentIndexChanged.connect(self._bitrate_changed)
        self.bitrate_spin.valueChanged.connect(self._update_hint)
        self.smooth.toggled.connect(self._update_hint)
        self._update_hint()

    def format_key(self):
        return self.format_combo.currentData() or "gif"

    def _fill_rates(self):
        """The rate list depends on the format. / Список частот зависит от формата."""
        gif = self.format_key() == "gif"
        rates = self.GIF_RATES if gif else self.VIDEO_RATES
        default = 30
        self.rate_combo.blockSignals(True)
        self.rate_combo.clear()
        for value in rates:
            self.rate_combo.addItem(tr("GIF_FPS_ITEM").format(value), value)
        self.rate_combo.addItem(tr("ANIM_MANUAL"), None)
        self.rate_combo.setCurrentIndex(rates.index(default))
        self.rate_combo.blockSignals(False)
        self.rate_spin.setValue(default)
        self.rate_spin.setEnabled(False)

    CODEC_KEYS = {"h264": "ANIM_CODEC_H264", "h265": "ANIM_CODEC_H265", "av1": "ANIM_CODEC_AV1",
                  "vp9": "ANIM_CODEC_VP9", "vp8": "ANIM_CODEC_VP8"}

    def _fill_codecs(self):
        """Fill the codec list for MP4 / WEBM. / Заполнить список кодеков для MP4 и WEBM."""
        from core.render import anim_codecs, ANIM_CODECS
        key = self.format_key()
        codecs = anim_codecs(key) or list(ANIM_CODECS.get(key, ()))
        self.codec_combo.clear()
        for codec in codecs:
            self.codec_combo.addItem(tr(self.CODEC_KEYS[codec]), codec)

    def codec(self):
        return self.codec_combo.currentData()

    def _format_changed(self, *_):
        key = self.format_key()
        self._fill_rates()
        self._fill_codecs()
        for widget in self._video_rows:
            widget.setVisible(key != "gif")
        for widget in self._gif_rows:
            widget.setVisible(key == "gif")
        self.bitrate_spin.setEnabled(self.bitrate_combo.currentData() is None)
        path = os.path.splitext(self.path_edit.text().strip() or "Project")[0]
        self.path_edit.setText(path + "." + key)
        self._update_hint()

    def _rate_changed(self, *_):
        manual = self.rate_combo.currentData() is None
        self.rate_spin.setEnabled(manual)
        if not manual:
            self.rate_spin.setValue(int(self.rate_combo.currentData()))
        self._update_hint()

    def _bitrate_changed(self, *_):
        manual = self.bitrate_combo.currentData() is None
        self.bitrate_spin.setEnabled(manual)
        if not manual:
            self.bitrate_spin.setValue(int(self.bitrate_combo.currentData()))
        self._update_hint()

    @staticmethod
    def _scale_text(factor):
        return "{}\u00d7".format(("%g" % factor).replace(".", tr("DEC_SEP")))

    def _base_size(self):
        """Size the scale factors refer to: the crop area or the whole frame. / Размер для масштабов: область обрезки или весь кадр."""
        if self._crop:
            return self._crop[2], self._crop[3]
        return self._project_width, self._project_height

    def _open_crop(self):
        from animcrop import AnimCropDialog
        dialog = AnimCropDialog(self._frame_image, (self._project_width, self._project_height),
                                self._crop, self)
        if dialog.exec() != QDialog.Accepted:
            return
        # Keep the chosen output size relative to the area: factor = current width / width of the old area.
        # Сохраняем выбранный размер относительно области: масштаб = текущая ширина / ширина прежней области.
        old_w = self._base_size()[0]
        factor = self.width_spin.value() / float(old_w) if old_w else self._scale
        rect = dialog.result_rect()
        full = (0, 0, self._project_width, self._project_height)
        self._crop = None if rect == full else rect
        base_w, base_h = self._base_size()
        self._ratio = base_w / float(base_h)
        self._apply_size(factor)

    def _reset_size(self):
        """Remove the crop and go back to the project size. / Убрать обрезку и вернуть размер проекта."""
        self._crop = None
        self._ratio = self._project_width / float(self._project_height)
        self._apply_size(1.0)

    @staticmethod
    def _even(value):
        return max(16, int(round(value)) // 2 * 2)

    def _apply_size(self, factor):
        self._scale = factor
        base_w, base_h = self._base_size()
        self.scale_button.setText(self._scale_text(self._scale))
        self._syncing = True
        self.width_spin.setValue(self._even(base_w * factor))
        self.height_spin.setValue(self._even(base_h * factor))
        self._syncing = False
        self._update_hint()

    def _width_changed(self, value):
        if not self._syncing and self.keep_ratio.isChecked():
            self._syncing = True
            self.height_spin.setValue(self._even(value / self._ratio))
            self._syncing = False
        self._update_hint()

    def _height_changed(self, value):
        if not self._syncing and self.keep_ratio.isChecked():
            self._syncing = True
            self.width_spin.setValue(self._even(value * self._ratio))
            self._syncing = False
        self._update_hint()

    def _ratio_toggled(self, checked):
        if checked:
            self._width_changed(self.width_spin.value())
        else:
            self._update_hint()

    def gif_width(self):
        return self._even(self.width_spin.value())

    def gif_height(self):
        return self._even(self.height_spin.value())

    def gif_fps(self):
        data = self.rate_combo.currentData()
        return int(data) if data is not None else max(1, min(120, int(self.rate_spin.value())))

    def bitrate(self):
        data = self.bitrate_combo.currentData()
        return int(data) if data is not None else int(self.bitrate_spin.value())

    def _update_hint(self, *_):
        width, height, rate = self.gif_width(), self.gif_height(), self.gif_fps()
        proportion = (tr("GIF_PROP_OK")
                      if abs(width / float(height) - self._ratio) < 0.02
                      else tr("GIF_PROP_BAD"))
        if self.format_key() == "gif":
            frames = max(1, int(self.duration * rate))
            rough = frames * width * height * (0.22 if self.smooth.isChecked() else 0.14) / 1048576.0
            self.hint.setText((tr("GIF_HINT_LINE1") + "\n" + tr("GIF_HINT_LINE2")).format(
                width, height, rate, frames, proportion, rough))
        else:
            rough = self.bitrate() * 1000.0 / 8.0 * self.duration / 1048576.0
            self.hint.setText(tr("ANIM_HINT_VIDEO").format(
                self.format_key().upper(), width, height, rate, proportion, rough))

    def _choose_file(self):
        key = self.format_key()
        path, _ = QFileDialog.getSaveFileName(self, tr("ANIM_SAVE"), self.path_edit.text(),
                                              "{} (*.{})".format(key.upper(), key))
        if path:
            self.path_edit.setText(path)

    def accept(self):
        path = self.path_edit.text().strip()
        if not path:
            QMessageBox.warning(self, tr("GIF_TITLE"), tr("GIF_WARN_NAME"))
            return
        extension = "." + self.format_key()
        if not path.lower().endswith(extension):
            path = os.path.splitext(path)[0] + extension
        try:
            os.makedirs(os.path.dirname(os.path.abspath(path)), exist_ok=True)
        except OSError as error:
            QMessageBox.warning(self, tr("OS_WARN_FOLDER"), str(error))
            return
        self.output_path = path
        if self.format_key() != "gif":
            self.gpu_box.commit()
        super().accept()

    def options(self):
        key = self.format_key()
        return {"gif_width": self.gif_width(), "gif_height": self.gif_height(),
                "gif_fps": self.gif_fps(), "loop": self.loop.isChecked(),
                "smooth": self.smooth.isChecked(), "fmt": key,
                "seamless": self.seamless.isChecked(),
                "bitrate": self.bitrate(), "mode": self.mode_combo.currentData() or "vbr",
                "quality": self.quality_combo.currentData() or "medium",
                "no_audio": self.no_audio.isChecked(), "crop": self._crop,
                "codec": self.codec()}


class ClipPropertiesDialog(QDialog):
    """Clip properties: a lost file can be relinked. / Свойства фрагмента: можно перепривязать потерянный файл."""

    def __init__(self, clip, parent=None, project_dir=None, mono=None):
        """mono: None = the clip has no sound to convert, otherwise the current mono state of its audio.
        mono: None — у клипа нет звука для преобразования, иначе текущее состояние моно его звука."""
        super().__init__(parent)
        self.setWindowTitle(tr("PROPS_TITLE"))
        self.old_turn = place_turn(clip.get("place"))
        self.setMinimumWidth(540)
        self.clip = clip
        self.project_dir = project_dir
        self._is_text = clip.get("kind") == "text"
        layout = QVBoxLayout(self)
        form = QFormLayout()
        form.setSpacing(6)

        self.name_edit = QLineEdit(str(clip.get("name", "")))
        self.name_edit.setEnabled(not self._is_text)
        form.addRow(tr("NAME_LABEL"), self.name_edit)

        # file_path is the real path; file_not_found is only a display flag:
        # when the file is not found, the field shows a message instead of the path.
        # file_path — настоящий путь; file_not_found — только флаг отображения:
        # при ненайденном файле поле показывает сообщение, а не путь.
        self.file_path = str(clip.get("path", ""))
        self.file_not_found = False
        self._editing_path = False
        self.path_edit = QLineEdit(self.file_path)
        self.path_edit.setEnabled(not self._is_text)
        browse = QPushButton(tr("BROWSE"))
        browse.setFixedWidth(80)
        browse.setEnabled(not self._is_text)
        browse.clicked.connect(self._choose_file)
        row = QHBoxLayout()
        row.setSpacing(5)
        row.addWidget(self.path_edit, 1)
        row.addWidget(browse)
        form.addRow(tr("FILE_LABEL"), row)

        self.start = QDoubleSpinBox()
        self.start.setRange(0.0, 86400.0)
        self.start.setDecimals(3)
        self.start.setValue(float(clip.get("start", 0.0)))
        form.addRow(tr("START_SEC"), self.start)

        self.duration = QDoubleSpinBox()
        self.duration.setRange(0.1, 86400.0)
        self.duration.setDecimals(3)
        self.duration.setValue(float(clip.get("duration", 1.0)))
        form.addRow(tr("DURATION_SEC"), self.duration)

        self.source_in = QDoubleSpinBox()
        self.source_in.setRange(0.0, 86400.0)
        self.source_in.setDecimals(3)
        self.source_in.setValue(float(clip.get("source_in", 0.0)))
        self.source_in.setEnabled(clip.get("kind") not in ("image", "text"))
        form.addRow(tr("SOURCE_IN_SEC"), self.source_in)

        self.level = QSpinBox()
        self.level.setRange(0, 100)
        self.level.setValue(int(round(float(clip.get("level", 1.0)) * 100)))
        form.addRow(tr("VOLUME_PCT") if clip.get("kind") == "audio"
                    else tr("OPACITY_PCT"), self.level)

        # Mono sound: the stereo channels are mixed into one (audio clips and the sound of video clips).
        # Моно-звук: стереоканалы сводятся в один (аудиоклипы и звук видеоклипов).
        self.mono = QCheckBox(tr("MONO_AUDIO"))
        self.mono.setChecked(bool(mono))
        self.mono.setEnabled(mono is not None)
        form.addRow("", self.mono)

        # Orientation: crop, size and filters then work with the turned picture.
        # Ориентация: обрезка, размер и фильтры затем работают с повёрнутой картинкой.
        self.turn_combo = QComboBox()
        for degrees in (0, 90, 180, 270):
            self.turn_combo.addItem("{}°".format(degrees), degrees)
        self.turn_combo.setCurrentIndex(max(0, self.turn_combo.findData(self.old_turn)))
        self.turn_combo.setEnabled(clip.get("kind") in ("video", "image"))
        form.addRow(tr("TURN_LABEL"), self.turn_combo)

        self.fill_background = QCheckBox(tr("FILL_BG"))
        self.fill_background.setChecked(bool(clip.get("fill_background", False)))
        self.background_color = str(clip.get("background_color", "#000000"))
        self.background_button = QPushButton()
        self.background_button.setFixedWidth(92)
        self.background_button.clicked.connect(self._choose_background_color)
        self._update_background_button()
        background_row = QHBoxLayout()
        background_row.addWidget(self.fill_background)
        background_row.addWidget(self.background_button)
        background_row.addStretch()
        if clip.get("kind") in ("video", "image"):
            form.addRow(tr("BG_LABEL"), background_row)
        else:
            self.fill_background.setEnabled(False)
            self.background_button.setEnabled(False)
        layout.addLayout(form)

        self.path_edit.installEventFilter(self)
        self.path_edit.setPlaceholderText(tr("PATH_PLACEHOLDER"))
        self.path_edit.textEdited.connect(self._on_path_edited)

        buttons = QHBoxLayout()
        ok = QPushButton(tr("APPLY"))
        cancel = QPushButton(tr("CANCEL"))
        ok.clicked.connect(self.accept)
        cancel.clicked.connect(self.reject)
        buttons.addWidget(ok)
        buttons.addStretch()
        buttons.addWidget(cancel)
        layout.addLayout(buttons)

        self._update_status()

    def _update_background_button(self):
        self.background_button.setText(self.background_color.upper())
        self.background_button.setStyleSheet(
            "QPushButton { background: %s; color: %s; border: 1px solid #657080; }" %
            (self.background_color,
             "#ffffff" if QColor(self.background_color).lightness() < 128 else "#111111"))

    def _choose_background_color(self):
        color = pick_color(QColor(self.background_color), self, tr("BG_COLOR_TITLE"))
        if color.isValid():
            self.background_color = color.name()
            self._update_background_button()

    def _on_path_edited(self, text):
        self.file_path = text.strip()
        self.file_not_found = False
        self.path_edit.setStyleSheet("")

    def _set_edit_text(self, text):
        self.path_edit.blockSignals(True)
        self.path_edit.setText(text)
        self.path_edit.blockSignals(False)

    def _update_status(self):
        """The field is a regular QLineEdit. A missing file is shown right in it
        as a message (the field then only informs); on focus the path comes back.
        Поле — обычный QLineEdit. Ненайденный файл показывается прямо в нём
        сообщением (поле тогда только информирует); при фокусе возвращается путь."""
        if self._is_text:
            self.file_not_found = False
            self._set_edit_text("")
            self.path_edit.setPlaceholderText(tr("PATH_HINT_TEXT"))
            return
        path = self.file_path.strip()
        self.file_not_found = not (path and os.path.isfile(path))
        tip = tr("PATH_TOOLTIP_ABS").format(os.path.abspath(path) if path else "")
        self.path_edit.setToolTip(tip)
        if self.file_not_found and not self._editing_path:
            self._set_edit_text(tr("FILE_NOT_FOUND"))
            self.path_edit.setStyleSheet("QLineEdit { color: #ff9a9a; border: 1px solid #a05a5a; }")
        else:
            self._set_edit_text(self.file_path)
            self.path_edit.setStyleSheet(
                "QLineEdit { border: 1px solid #a05a5a; }" if self.file_not_found else "")

    def _choose_file(self):
        start = self.file_path or self.project_dir or os.path.expanduser("~")
        path, _ = QFileDialog.getOpenFileName(self, tr("CHOOSE_SOURCE"), start,
                                              tr("ALL_FILES") + " (*.*)")
        if path:
            self.file_path = path
            self._update_status()

    def turn(self):
        return int(self.turn_combo.currentData() or 0)

    def mono_checked(self):
        """True / False, or None when the clip has no sound. / True / False или None, если у клипа нет звука."""
        return self.mono.isChecked() if self.mono.isEnabled() else None

    def apply_to(self, clip):
        clip["name"] = self.name_edit.text().strip() or clip.get("name", tr("CLIP_FALLBACK_NAME"))
        new_path = self.file_path.strip()
        if clip.get("kind") != "text":
            new_path = os.path.abspath(new_path) if new_path else ""
        changed = new_path != clip.get("path", "")
        if clip.get("kind") != "text":
            clip["path"] = new_path
        clip["start"] = self.start.value()
        clip["duration"] = self.duration.value()
        clip["source_in"] = self.source_in.value()
        clip["level"] = self.level.value() / 100.0
        if clip.get("kind") in ("video", "image"):
            clip["fill_background"] = self.fill_background.isChecked()
            clip["background_color"] = self.background_color
        return changed

    def eventFilter(self, obj, event):
        if obj is self.path_edit and not self._is_text:
            if event.type() == QEvent.FocusIn:
                self._editing_path = True
                if self.file_not_found:
                    self._set_edit_text(self.file_path)
                    self.path_edit.setStyleSheet("QLineEdit { border: 1px solid #a05a5a; }")
            elif event.type() == QEvent.FocusOut:
                self._editing_path = False
                self.file_path = self.path_edit.text().strip() \
                    if not self.file_not_found or self.path_edit.text() != tr("FILE_NOT_FOUND") \
                    else self.file_path
                self._update_status()
        return super().eventFilter(obj, event)


class MotionDialog(QDialog):
    """Parameters of the "Wackeln" (shake) or "Welle" (wave) effect. / Параметры эффекта «Wackeln» (тряска) или «Welle» (качание)."""
    REMOVE = 2

    def __init__(self, kind, motion, parent=None):
        super().__init__(parent)
        from core.model import MOTION_DEFAULTS
        base = MOTION_DEFAULTS[kind]
        current = motion if motion and motion.get("type") == kind else {}
        self.kind = kind
        self.setWindowTitle(tr("MOTION_SHAKE") if kind == "shake" else tr("MOTION_WAVE"))
        layout = QVBoxLayout(self)
        form = QFormLayout()
        self.speed = QDoubleSpinBox()
        self.speed.setRange(0.05, 20.0)
        self.speed.setDecimals(2)
        self.speed.setSingleStep(0.1)
        self.speed.setSuffix(" x")
        self.speed.setValue(float(current.get("speed", base["speed"])))
        form.addRow(tr("MOTION_SPEED"), self.speed)
        self.amount = QDoubleSpinBox()
        self.amount.setRange(0.05, 45.0)
        self.amount.setDecimals(2)
        self.amount.setSingleStep(0.5)
        self.amount.setSuffix(" %" if kind == "shake" else " °")
        self.amount.setValue(float(current.get("amount", base["amount"])))
        form.addRow(tr("MOTION_AMOUNT_SHAKE") if kind == "shake" else tr("MOTION_AMOUNT_WAVE"),
                    self.amount)
        layout.addLayout(form)
        note = QLabel(tr("MOTION_NOTE"))
        note.setWordWrap(True)
        note.setStyleSheet("color:#9aa3af; font-size:8pt;")
        layout.addWidget(note)
        buttons = QHBoxLayout()
        remove = QPushButton(tr("REMOVE_EFFECT"))
        remove.setEnabled(bool(current))
        remove.clicked.connect(lambda: self.done(self.REMOVE))
        ok = QPushButton(tr("APPLY"))
        cancel = QPushButton(tr("CANCEL"))
        ok.clicked.connect(self.accept)
        cancel.clicked.connect(self.reject)
        buttons.addWidget(remove)
        buttons.addStretch()
        buttons.addWidget(ok)
        buttons.addWidget(cancel)
        layout.addLayout(buttons)

    def result_motion(self):
        return {"type": self.kind, "speed": float(self.speed.value()),
                "amount": float(self.amount.value())}


class BlurDialog(QDialog):
    """Clip blur: value from 0 to 100 (not shown in the preview). / Размытие клипа: значение от 0 до 100 (в предпросмотре не показывается)."""
    REMOVE = 2

    def __init__(self, value, parent=None):
        super().__init__(parent)
        from core.model import BLUR_MAX
        self.setWindowTitle(tr("BLUR"))
        self.setMinimumWidth(380)
        layout = QVBoxLayout(self)
        form = QFormLayout()
        row = QHBoxLayout()
        self.slider = QSlider(Qt.Horizontal)
        self.slider.setRange(0, int(BLUR_MAX * 10))
        self.spin = QDoubleSpinBox()
        self.spin.setRange(0.0, BLUR_MAX)
        self.spin.setDecimals(1)
        self.spin.setSingleStep(0.5)
        start = float(value or 0.0) or 10.0
        self.spin.setValue(start)
        self.slider.setValue(int(round(start * 10)))
        self.slider.valueChanged.connect(lambda v: self.spin.setValue(v / 10.0))
        self.spin.valueChanged.connect(lambda v: self.slider.setValue(int(round(v * 10))))
        row.addWidget(self.slider, 1)
        row.addWidget(self.spin)
        form.addRow(tr("BLUR_AMOUNT"), row)
        layout.addLayout(form)
        note = QLabel(tr("BLUR_NOTE"))
        note.setWordWrap(True)
        note.setStyleSheet("color:#9aa3af; font-size:8pt;")
        layout.addWidget(note)
        buttons = QHBoxLayout()
        remove = QPushButton(tr("REMOVE_EFFECT"))
        remove.setEnabled(bool(value))
        remove.clicked.connect(lambda: self.done(self.REMOVE))
        ok = QPushButton(tr("APPLY"))
        cancel = QPushButton(tr("CANCEL"))
        ok.clicked.connect(self.accept)
        cancel.clicked.connect(self.reject)
        buttons.addWidget(remove)
        buttons.addStretch()
        buttons.addWidget(ok)
        buttons.addWidget(cancel)
        layout.addLayout(buttons)

    def result_blur(self):
        return float(self.spin.value())


class FadeSettingsDialog(QDialog):
    """Default durations of the soft fade in / fade out (seconds); also the magnet values of the fade handles.
    Длительности плавного появления / затухания по умолчанию (сек); они же значения магнита маркеров затухания."""

    def __init__(self, fade_in=0.333, fade_out=0.333, parent=None):
        super().__init__(parent)
        self.setWindowTitle(tr("FADE_SETTING_TITLE"))
        layout = QVBoxLayout(self)
        form = QFormLayout()
        self.fade_in = QDoubleSpinBox()
        self.fade_out = QDoubleSpinBox()
        for spin, value, label in ((self.fade_in, fade_in, "FADE_IN_DEFAULT"),
                                   (self.fade_out, fade_out, "FADE_OUT_DEFAULT")):
            spin.setRange(0.1, 600.0)
            spin.setDecimals(3)
            spin.setSingleStep(0.5)
            spin.setSuffix(" s")
            spin.setValue(float(value))
            form.addRow(tr(label), spin)
        layout.addLayout(form)
        buttons = QHBoxLayout()
        ok = QPushButton(tr("APPLY"))
        ok.setDefault(True)
        cancel = QPushButton(tr("CANCEL"))
        ok.clicked.connect(self.accept)
        cancel.clicked.connect(self.reject)
        buttons.addStretch(1)
        buttons.addWidget(ok)
        buttons.addWidget(cancel)
        layout.addLayout(buttons)

    def values(self):
        return float(self.fade_in.value()), float(self.fade_out.value())


class ImageDurationDialog(QDialog):
    """Default length of a picture put on the timeline (seconds). / Длительность картинки по умолчанию на таймлайне (сек)."""

    def __init__(self, value=1.0, parent=None, title_key="IMAGE_DURATION_TITLE", label_key="IMAGE_DURATION_LABEL"):
        super().__init__(parent)
        self.setWindowTitle(tr(title_key))
        layout = QVBoxLayout(self)
        form = QFormLayout()
        self.spin = QDoubleSpinBox()
        self.spin.setRange(0.1, 600.0)
        self.spin.setDecimals(2)
        self.spin.setSingleStep(0.5)
        self.spin.setSuffix(" s")
        self.spin.setValue(float(value))
        form.addRow(tr(label_key), self.spin)
        layout.addLayout(form)
        buttons = QHBoxLayout()
        ok = QPushButton(tr("APPLY"))
        ok.setDefault(True)
        cancel = QPushButton(tr("CANCEL"))
        ok.clicked.connect(self.accept)
        cancel.clicked.connect(self.reject)
        buttons.addStretch(1)
        buttons.addWidget(ok)
        buttons.addWidget(cancel)
        layout.addLayout(buttons)

    def value(self):
        return float(self.spin.value())


class SnapSettingsDialog(QDialog):
    """Magnetic snapping: toggle, edges / overlap, radius in ms. / Магнитное прилипание: включение, края / нахлёст, радиус в мс."""

    def __init__(self, edges, overlap, snap_ms, fps_text, frames_per_third, parent=None):
        super().__init__(parent)
        self.setWindowTitle(tr("SNAP_SETTING_TITLE"))
        layout = QVBoxLayout(self)
        # The window is exactly as large as its content (no empty space, also with a saved size).
        # Окно ровно по размеру содержимого (без пустого места, в т.ч. при сохранённом размере).
        layout.setSizeConstraint(QLayout.SetFixedSize)
        intro = QLabel(tr("SNAP_SETTING_PROMPT").replace("\\n", "\n").format(
            frames_per_third, fps_text))
        intro.setWordWrap(True)
        layout.addWidget(intro)
        self.master = QCheckBox(tr("SNAP_ENABLE"))
        self.master.setChecked(bool(edges or overlap))
        self.overlap = QCheckBox(tr("SNAP_OVERLAP"))
        self.overlap.setChecked(bool(overlap) or not (edges or overlap))
        for box in (self.master, self.overlap):
            layout.addWidget(box)
        self.master.toggled.connect(self._master_toggled)
        form = QFormLayout()
        self.ms = QSpinBox()
        self.ms.setRange(0, 5000)
        self.ms.setSingleStep(10)
        self.ms.setSuffix(" " + tr("MS_UNIT"))
        self.ms.setValue(int(snap_ms))
        form.addRow(tr("SNAP_DURATION"), self.ms)
        layout.addLayout(form)
        buttons = QHBoxLayout()
        buttons.addStretch()
        ok = QPushButton(tr("APPLY"))
        cancel = QPushButton(tr("CANCEL"))
        ok.clicked.connect(self.accept)
        cancel.clicked.connect(self.reject)
        buttons.addWidget(ok)
        buttons.addWidget(cancel)
        layout.addLayout(buttons)
        self._master_toggled(self.master.isChecked())

    def _master_toggled(self, checked):
        self.overlap.setEnabled(checked)
        self.ms.setEnabled(checked)

    def values(self):
        if not self.master.isChecked():
            return False, False, int(self.ms.value())
        # Magnet at clip edges is a basic feature and is always on.
        # Магнит у краёв клипов — базовая функция и всегда включён.
        return True, self.overlap.isChecked(), int(self.ms.value())
