ACCENT = "#7fd4ff"

SCROLLBAR = """
QScrollBar:horizontal { background: #1b1f25; height: 13px; border: none; }
QScrollBar::handle:horizontal { background: #46515f; min-width: 32px;
    border-radius: 5px; margin: 2px 1px; }
QScrollBar::handle:horizontal:hover { background: #6e9bc8; }
QScrollBar::add-line:horizontal, QScrollBar::sub-line:horizontal {
    width: 0px; border: none; background: transparent; }
QScrollBar::add-page:horizontal, QScrollBar::sub-page:horizontal { background: transparent; }
QScrollBar:vertical { background: #1b1f25; width: 13px; border: none; }
QScrollBar::handle:vertical { background: #46515f; min-height: 28px;
    border-radius: 5px; margin: 1px 2px; }
QScrollBar::handle:vertical:hover { background: #6e9bc8; }
QScrollBar::add-line:vertical, QScrollBar::sub-line:vertical { height: 0px; border: none; }
QScrollBar::add-page:vertical, QScrollBar::sub-page:vertical { background: transparent; }
"""

THEME = """
QMainWindow, QWidget { background: #252a31; color: #e0e4eb;
    font-family: "Segoe UI"; font-size: 10pt; }
QPushButton { background: #343c47; border: 1px solid #454e5b;
    border-radius: 4px; padding: 7px 12px; }
QPushButton:hover { background: #43546a; border-color: #6e9bc8; }
QPushButton:pressed { background: #2e4056; }
QPushButton:disabled { background: #2a3038; color: #6b7480; border-color: #363d47; }
QGroupBox { border: 1px solid #3d4552; border-radius: 5px; margin-top: 10px;
    padding-top: 8px; font-weight: bold; }
QGroupBox::title { subcontrol-origin: margin; left: 10px; padding: 0 4px; }
QLineEdit, QComboBox, QSpinBox, QDoubleSpinBox, QPlainTextEdit, QFontComboBox {
    background: #1e232a; border: 1px solid #454e5b; border-radius: 3px;
    padding: 4px; selection-background-color: #405570; }
QComboBox QAbstractItemView { background: #22272e; border: 1px solid #454e5b;
    selection-background-color: #405570; }
QComboBox:disabled, QSpinBox:disabled, QDoubleSpinBox:disabled,
QLineEdit:disabled { color: #7b8492; }
QScrollArea { background: #252a31; }
QMenuBar { background: #20242a; }
QMenuBar::item { padding: 6px 10px; }
QMenuBar::item:selected { background: #405570; }
QMenu { background: #292f38; border: 1px solid #454e5b; }
QMenu::item { padding: 6px 25px; }
QMenu::item:selected { background: #405570; }
QMenu::item:disabled { color: #9aa3af; }
QLabel { color: #dce1e9; }
QRadioButton, QCheckBox { spacing: 6px; }
QToolTip { background: #1b2027; color: #eaf6ff; border: 1px solid #454e5b; padding: 3px; }
"""


def apply_theme(widget):
    widget.setStyleSheet(THEME + SCROLLBAR)