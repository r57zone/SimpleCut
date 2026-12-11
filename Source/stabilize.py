"""Video stabilisation window: choose the FFmpeg algorithm, each with a description and its own settings.
Окно стабилизации видео: выбор алгоритма FFmpeg, у каждого — описание и свои настройки.

The effect is applied when rendering only (see core/render.py: stabilize_filter / stab_analysis).
Эффект применяется только при рендере (см. core/render.py: stabilize_filter / stab_analysis).
"""
from PySide6.QtCore import Qt
from PySide6.QtWidgets import (QDialog, QVBoxLayout, QHBoxLayout, QFormLayout, QPushButton, QLabel,
                               QSlider, QWidget, QGroupBox, QCheckBox, QComboBox, QRadioButton)

from core.model import clip_stabilize, default_stabilize
from core.render import has_filter
from i18n import tr

# method -> (name key, description key, FFmpeg filter that must exist)
METHODS = (
    ("vidstab", "STAB_M_VIDSTAB", "STAB_D_VIDSTAB", "vidstabtransform"),
    ("deshake", "STAB_M_DESHAKE", "STAB_D_DESHAKE", "deshake"),
)


class StabilizeDialog(QDialog):
    def __init__(self, values=None, parent=None):
        super().__init__(parent)
        self.setWindowTitle(tr("STAB_TITLE"))
        self.setWindowFlags(self.windowFlags() | Qt.WindowMinimizeButtonHint
                            | Qt.WindowMaximizeButtonHint)
        self.setMinimumWidth(560)
        self.removed = False
        self.values = clip_stabilize({"stabilize": values}) if values else default_stabilize()

        layout = QVBoxLayout(self)

        # ---- algorithm / алгоритм ----
        box = QGroupBox(tr("STAB_ALGORITHM"))
        column = QVBoxLayout(box)
        self.radios = {}
        self.descriptions = {}
        for method, name, desc, needed in METHODS:
            available = has_filter(needed)
            radio = QRadioButton(tr(name) + ("" if available else "  " + tr("STAB_UNAVAILABLE")))
            radio.setEnabled(available)
            radio.setFocusPolicy(Qt.NoFocus)
            radio.toggled.connect(self._method_changed)
            column.addWidget(radio)
            label = QLabel(tr(desc))
            label.setWordWrap(True)
            label.setContentsMargins(24, 0, 0, 6)
            label.setStyleSheet("color:#9aa3af;")
            column.addWidget(label)
            self.radios[method] = radio
            self.descriptions[method] = label
        layout.addWidget(box)

        # ---- VidStab settings / настройки VidStab ----
        self.vid_box = QGroupBox(tr("STAB_M_VIDSTAB"))
        form = QFormLayout(self.vid_box)
        self.shakiness = self._slider(form, "STAB_SHAKINESS", 1, 10, "shakiness", "")
        self.accuracy = self._slider(form, "STAB_ACCURACY", 1, 15, "accuracy", "")
        self.smoothing = self._slider(form, "STAB_SMOOTHING", 0, 100, "smoothing", "")
        self.optzoom = self._combo(form, "STAB_OPTZOOM", "optzoom", (
            (0, "STAB_OPT_OFF"), (1, "STAB_OPT_STATIC"), (2, "STAB_OPT_DYNAMIC")))
        self.zoom = self._slider(form, "STAB_ZOOM", -50, 50, "zoom", " %")
        self.border = self._combo(form, "STAB_BORDER", "border", (
            ("keep", "STAB_BORDER_KEEP"), ("black", "STAB_BORDER_BLACK")))
        self.interpol = self._combo(form, "STAB_INTERPOL", "interpol", (
            ("linear", "STAB_INTERPOL_LINEAR"), ("bilinear", "STAB_INTERPOL_BILINEAR"),
            ("bicubic", "STAB_INTERPOL_BICUBIC")))
        self.tripod = QCheckBox(tr("STAB_TRIPOD"))
        self.tripod.setChecked(bool(self.values["tripod"]))
        self.tripod.setFocusPolicy(Qt.NoFocus)
        form.addRow("", self.tripod)
        layout.addWidget(self.vid_box)

        # ---- Deshake settings / настройки Deshake ----
        self.des_box = QGroupBox(tr("STAB_M_DESHAKE"))
        form = QFormLayout(self.des_box)
        # Deshake wants multiples of 16 pixels. / Deshake принимает только кратные 16 пикселям.
        self.rx = self._slider(form, "STAB_RX", 0, 4, "rx", " px", 16)
        self.ry = self._slider(form, "STAB_RY", 0, 4, "ry", " px", 16)
        self.edge = self._combo(form, "STAB_EDGE", "edge", (
            ("blank", "STAB_EDGE_BLANK"), ("original", "STAB_EDGE_ORIGINAL"),
            ("clamp", "STAB_EDGE_CLAMP"), ("mirror", "STAB_EDGE_MIRROR")))
        self.blocksize = self._slider(form, "STAB_BLOCK", 4, 128, "blocksize", " px")
        self.contrast = self._slider(form, "STAB_CONTRAST", 1, 255, "contrast", "")
        layout.addWidget(self.des_box)

        note = QLabel(tr("STAB_NOTE"))
        note.setWordWrap(True)
        layout.addWidget(note)

        row = QHBoxLayout()
        ok = QPushButton(tr("APPLY"))
        ok.setDefault(True)
        cancel = QPushButton(tr("CANCEL"))
        remove = QPushButton(tr("FILTER_REMOVE"))
        remove.setEnabled(bool(values))
        ok.clicked.connect(self.accept)
        cancel.clicked.connect(self.reject)
        remove.clicked.connect(self._remove)
        row.addWidget(ok)
        row.addWidget(cancel)
        row.addStretch(1)
        row.addWidget(remove)
        layout.addLayout(row)

        method = self.values["method"]
        if not self.radios[method].isEnabled():
            other = [m for m in self.radios if self.radios[m].isEnabled()]
            method = other[0] if other else method
        self.radios[method].setChecked(True)
        self._method_changed()

    def _slider(self, form, label, low, high, key, unit, factor=1):
        slider = QSlider(Qt.Horizontal)
        slider.setRange(low, high)
        slider.setValue(int(self.values[key]) // factor)
        slider.setFocusPolicy(Qt.NoFocus)
        text = QLabel("")
        text.setFixedWidth(text.fontMetrics().horizontalAdvance("-100 %") + 8)
        text.setAlignment(Qt.AlignRight | Qt.AlignVCenter)
        slider.valueChanged.connect(
            lambda v, lab=text, u=unit, f=factor: lab.setText("{}{}".format(v * f, u)))
        text.setText("{}{}".format(slider.value() * factor, unit))
        box = QWidget()
        line = QHBoxLayout(box)
        line.setContentsMargins(0, 0, 0, 0)
        line.addWidget(slider, 1)
        line.addWidget(text)
        form.addRow(tr(label), box)
        return slider

    def _combo(self, form, label, key, items):
        combo = QComboBox()
        for value, name in items:
            combo.addItem(tr(name), value)
        combo.setCurrentIndex(max(0, combo.findData(self.values[key])))
        form.addRow(tr(label), combo)
        return combo

    def method(self):
        for method, radio in self.radios.items():
            if radio.isChecked():
                return method
        return "vidstab"

    def _method_changed(self, *_):
        method = self.method()
        self.vid_box.setVisible(method == "vidstab")
        self.des_box.setVisible(method == "deshake")
        self.adjustSize()

    def result_values(self):
        shakiness = self.shakiness.value()
        return {"method": self.method(),
                "shakiness": shakiness, "accuracy": max(shakiness, self.accuracy.value()),
                "smoothing": self.smoothing.value(), "optzoom": self.optzoom.currentData(),
                "zoom": self.zoom.value(), "border": self.border.currentData(),
                "interpol": self.interpol.currentData(), "tripod": self.tripod.isChecked(),
                "rx": self.rx.value() * 16, "ry": self.ry.value() * 16, "edge": self.edge.currentData(),
                "blocksize": self.blocksize.value(), "contrast": self.contrast.value()}

    def _remove(self):
        self.removed = True
        self.accept()
