"""Progress window of the export (remaining time, shutdown option) and the shutdown countdown.
Окно прогресса экспорта (оставшееся время, выключение компьютера) и обратный отсчёт выключения.
"""
import os
import subprocess
import sys
import time

from PySide6.QtCore import Qt, Signal, QTimer, QEvent
from PySide6.QtWidgets import (QDialog, QVBoxLayout, QHBoxLayout, QLabel, QProgressBar,
                               QPushButton, QCheckBox)

from i18n import tr


def format_duration(seconds):
    """H:MM:SS or M:SS. / Ч:ММ:СС или М:СС."""
    seconds = max(0, int(round(seconds)))
    hours, rest = divmod(seconds, 3600)
    minutes, secs = divmod(rest, 60)
    if hours:
        return "{}:{:02d}:{:02d}".format(hours, minutes, secs)
    return "{}:{:02d}".format(minutes, secs)


class RemainingTime:
    """Estimates the remaining time from the progress so far (smoothed). / Оценивает оставшееся время по прогрессу (со сглаживанием)."""

    def __init__(self, clock=time.monotonic):
        self.clock = clock
        self.start = None
        self.estimate = None

    def update(self, percent):
        """Returns the remaining seconds or None while there is too little data. / Возвращает оставшиеся секунды или None, пока данных мало."""
        now = self.clock()
        if self.start is None:
            self.start = now
        elapsed = now - self.start
        if percent < 2 or elapsed < 3.0:
            return None
        raw = elapsed * (100.0 - percent) / percent
        # Exponential smoothing keeps the number from jumping. / Экспоненциальное сглаживание не даёт числу «прыгать».
        self.estimate = raw if self.estimate is None else self.estimate * 0.8 + raw * 0.2
        return self.estimate


class RenderProgressDialog(QDialog):
    """Export window: file name, bar with percentage, remaining and elapsed time, "shut down when finished",
    buttons Open / Open folder / Cancel. After a successful export it stays open (Cancel becomes Close).
    Окно экспорта: имя файла, полоса с процентами, оставшееся и прошедшее время, «выключить после завершения»,
    кнопки «Открыть» / «Открыть папку» / «Отмена». После успешного экспорта окно остаётся (Отмена -> Закрыть)."""
    canceled = Signal()

    def __init__(self, title, output_path, parent=None):
        super().__init__(parent)
        self.output_path = output_path
        self.setWindowTitle(title)
        self.setWindowModality(Qt.WindowModal)
        self.setWindowFlags((self.windowFlags() & ~Qt.WindowContextHelpButtonHint)
                            | Qt.WindowMinimizeButtonHint)
        self.setMinimumWidth(460)
        self.estimator = RemainingTime()
        self.started = time.monotonic()
        self.finished_ok = False
        self._closing = False
        self._cancelled = False
        self._elapsed_text = None
        layout = QVBoxLayout(self)
        self.name_label = QLabel(tr("RENDER_EXPORT_OF").format(os.path.basename(output_path)))
        font = self.name_label.font()
        font.setBold(True)
        self.name_label.setFont(font)
        layout.addWidget(self.name_label)
        line = QHBoxLayout()
        self.bar = QProgressBar()
        self.bar.setRange(0, 100)
        self.bar.setTextVisible(False)
        line.addWidget(self.bar, 1)
        self.percent = QLabel("0 %")
        self.percent.setFixedWidth(self.percent.fontMetrics().horizontalAdvance("100 %") + 8)
        self.percent.setAlignment(Qt.AlignRight | Qt.AlignVCenter)
        line.addWidget(self.percent)
        layout.addLayout(line)
        self.remaining = QLabel(tr("RENDER_REMAINING_CALC"))
        layout.addWidget(self.remaining)
        self.elapsed = QLabel("")
        layout.addWidget(self.elapsed)
        # Not saved on purpose: switched off at every export. / Намеренно не сохраняется: при каждом экспорте выключено.
        self.shutdown = QCheckBox(tr("SHUTDOWN_AFTER"))
        self.shutdown.setChecked(False)
        layout.addWidget(self.shutdown)
        row = QHBoxLayout()
        self.open_button = QPushButton(tr("RENDER_OPEN"))
        self.folder_button = QPushButton(tr("RENDER_OPEN_FOLDER"))
        self.open_button.setEnabled(False)
        self.folder_button.setEnabled(False)
        self.open_button.clicked.connect(lambda: open_file(self.output_path))
        self.folder_button.clicked.connect(lambda: show_in_folder(self.output_path))
        row.addWidget(self.open_button)
        row.addWidget(self.folder_button)
        row.addStretch(1)
        self.cancel_button = QPushButton(tr("CANCEL"))
        self.cancel_button.clicked.connect(self._cancel)
        row.addWidget(self.cancel_button)
        layout.addLayout(row)
        self.timer = QTimer(self)
        self.timer.timeout.connect(self._tick)
        self.timer.start(1000)
        self._tick()

    def changeEvent(self, event):
        """Minimize button: the whole program goes to the taskbar (the export keeps running); a click on its
        taskbar button brings everything back. / Кнопка «Свернуть»: вся программа уходит на панель задач (экспорт идёт),
        щелчок по её значку возвращает всё."""
        super().changeEvent(event)
        if event.type() == QEvent.WindowStateChange and self.windowState() & Qt.WindowMinimized:
            QTimer.singleShot(0, self._minimize_program)

    def _minimize_program(self):
        self.setWindowState(self.windowState() & ~Qt.WindowMinimized)
        parent = self.parentWidget()
        if parent is not None:
            parent.showMinimized()

    def shutdown_requested(self):
        return self.shutdown.isChecked()

    def _tick(self):
        """Once a second: elapsed time and a fresh estimate. / Раз в секунду: прошедшее время и новая оценка."""
        if self.finished_ok:
            return
        self.elapsed.setText(tr("RENDER_ELAPSED").format(
            format_duration(time.monotonic() - self.started)))
        self._show_remaining()

    def _show_remaining(self):
        seconds = self.estimator.update(self.bar.value())
        self.remaining.setText(tr("RENDER_REMAINING").format(format_duration(seconds))
                               if seconds is not None else tr("RENDER_REMAINING_CALC"))

    def setValue(self, value):
        value = max(0, min(100, int(value)))
        if value > self.bar.value() or value == 0:
            self.bar.setValue(value)
        self.percent.setText("{} %".format(self.bar.value()))
        if not self.finished_ok:
            self._show_remaining()

    def finish_ok(self):
        """Export finished: show the result and offer the file; the window stays open. / Экспорт завершён: показать результат и файл; окно остаётся."""
        self.finished_ok = True
        self.timer.stop()
        self.bar.setValue(100)
        self.percent.setText("100 %")
        self.name_label.setText("{}: {}".format(tr("DONE_TITLE"), os.path.basename(self.output_path)))
        # Stays visible (the window must not change its size); at the end it shows 0:00.
        # Остаётся видимым (размер окна не должен меняться); в конце показывает 0:00.
        self.remaining.setText(tr("RENDER_REMAINING").format(format_duration(0)))
        self.elapsed.setText(tr("RENDER_ELAPSED").format(
            format_duration(time.monotonic() - self.started)))
        self.open_button.setEnabled(True)
        self.folder_button.setEnabled(True)
        self.cancel_button.setText(tr("RENDER_CLOSE"))
        self.cancel_button.setEnabled(True)
        self._cancelled = False

    def close_now(self):
        """Closes the window without being treated as a cancel. / Закрывает окно, не считая это отменой."""
        self._closing = True
        self.timer.stop()
        self.accept()

    def _cancel(self):
        if self.finished_ok:
            self.close_now()
            return
        if not self._cancelled:
            self._cancelled = True
            self.cancel_button.setEnabled(False)
            self.canceled.emit()

    def reject(self):
        # Esc or [x]: cancel while the export runs, otherwise just close.
        # Esc или [x]: пока идёт экспорт — отмена, иначе просто закрыть.
        if self.finished_ok or self._closing:
            self._closing = True
            self.timer.stop()
            super().reject()
        else:
            self._cancel()


def open_file(path):
    """Open a file with its default program. / Открыть файл программой по умолчанию."""
    from PySide6.QtCore import QUrl
    from PySide6.QtGui import QDesktopServices
    QDesktopServices.openUrl(QUrl.fromLocalFile(path))


def show_in_folder(path):
    """File manager with the file selected (Windows: Explorer /select). / Файловый менеджер с выделенным файлом (Windows: Explorer /select)."""
    path = os.path.normpath(os.path.abspath(path))
    try:
        if sys.platform.startswith("win"):
            subprocess.Popen(["explorer", "/select,", path])
        elif sys.platform == "darwin":
            subprocess.Popen(["open", "-R", path])
        else:
            from PySide6.QtCore import QUrl
            from PySide6.QtGui import QDesktopServices
            QDesktopServices.openUrl(QUrl.fromLocalFile(os.path.dirname(path)))
    except Exception:
        pass


def shutdown_command():
    """Command that shuts the computer down on this system. / Команда выключения компьютера в этой системе."""
    if sys.platform.startswith("win"):
        return ["shutdown", "/s", "/t", "0"]
    if sys.platform == "darwin":
        return ["osascript", "-e", 'tell application "System Events" to shut down']
    return ["systemctl", "poweroff"]


class ShutdownDialog(QDialog):
    """Countdown with a cancel button before the computer is shut down. / Обратный отсчёт с кнопкой отмены перед выключением."""

    def __init__(self, seconds=30, parent=None):
        super().__init__(parent)
        self.setWindowTitle(tr("SHUTDOWN_AFTER"))
        self.left = int(seconds)
        layout = QVBoxLayout(self)
        self.label = QLabel("")
        layout.addWidget(self.label)
        button = QPushButton(tr("SHUTDOWN_CANCEL"))
        button.setDefault(True)
        button.clicked.connect(self.reject)
        layout.addWidget(button)
        self.error = None
        self.timer = QTimer(self)
        self.timer.timeout.connect(self._tick)
        self.timer.start(1000)
        self._show()

    def _show(self):
        self.label.setText(tr("SHUTDOWN_COUNTDOWN").format(self.left))

    def _tick(self):
        self.left -= 1
        if self.left > 0:
            self._show()
            return
        self.timer.stop()
        try:
            subprocess.Popen(shutdown_command())
        except Exception as error:
            self.error = str(error)
        self.accept()

    def done(self, code):
        self.timer.stop()
        super().done(code)


def _flash_window(window, start):
    """Windows: start or stop the taskbar flashing of the window (FlashWindowEx). Returns True if it worked.
    Windows: запустить или остановить мигание кнопки окна в панели задач (FlashWindowEx)."""
    if not sys.platform.startswith("win"):
        return False
    try:
        import ctypes
        from ctypes import wintypes

        class FLASHWINFO(ctypes.Structure):
            _fields_ = [("cbSize", wintypes.UINT), ("hwnd", wintypes.HWND), ("dwFlags", wintypes.DWORD),
                        ("uCount", wintypes.UINT), ("dwTimeout", wintypes.DWORD)]

        info = FLASHWINFO(ctypes.sizeof(FLASHWINFO), wintypes.HWND(int(window.winId())),
                          0x0000000F if start else 0, 0, 0)     # ALL | TIMERNOFG until the window is in front / STOP
        ctypes.windll.user32.FlashWindowEx(ctypes.byref(info))
        return True
    except Exception:
        return False


def stop_flash(window):
    """Ends the taskbar flashing (the window was activated, maximized or clicked). / Останавливает мигание в панели задач."""
    if getattr(window, "_flashing", False):
        window._flashing = False
        if not _flash_window(window, False):
            try:
                from PySide6.QtWidgets import QApplication
                QApplication.alert(window, 1)
            except Exception:
                pass


def notify_finished(window):
    """Export finished: the taskbar button flashes until the window is used and the system sound plays.
    Экспорт завершён: кнопка в панели задач мигает, пока окно не активируют, и играет системный звук."""
    from PySide6.QtWidgets import QApplication
    if not window.isActiveWindow():
        window._flashing = True
        if not _flash_window(window, True):
            try:
                QApplication.alert(window, 0)
            except Exception:
                pass
    try:
        if sys.platform.startswith("win"):
            import winsound
            # "Windows Exclamation.wav" (German: Ausrufezeichen)
            sound = os.path.join(os.environ.get("WINDIR", r"C:\Windows"), "Media", "Windows Exclamation.wav")
            if os.path.isfile(sound):
                winsound.PlaySound(sound, winsound.SND_FILENAME | winsound.SND_ASYNC)
            else:
                winsound.PlaySound("SystemExclamation", winsound.SND_ALIAS | winsound.SND_ASYNC)
        else:
            QApplication.beep()
    except Exception:
        pass
