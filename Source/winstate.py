"""Remembers size and maximized state of the program's dialogs. / Запоминает размер и состояние «развёрнуто» диалогов программы.

One application-wide event filter: when one of our dialogs is shown for the first time it gets
its saved size / state back; when it is hidden the current ones are stored in the ini file.
Один фильтр событий на всё приложение: при первом показе диалог получает сохранённые размер и
состояние, при скрытии текущие значения записываются в ini-файл.
"""
import os

from PySide6.QtCore import QObject, QEvent, QTimer, Qt, QSettings
from PySide6.QtWidgets import QDialog

from core.media import settings_path

OUR_MODULES = ("ui.dialogs", "effects", "remover", "animcrop", "greenscreen","filters","stabilize")


class WindowStateKeeper(QObject):
    def __init__(self, parent=None):
        super().__init__(parent)
        self.settings = QSettings(settings_path(),
                                  QSettings.IniFormat)

    @staticmethod
    def _ours(obj):
        return isinstance(obj, QDialog) and type(obj).__module__ in OUR_MODULES

    def eventFilter(self, obj, event):
        try:
            kind = event.type()
            if kind == QEvent.Show and self._ours(obj) and not obj.property("_ws_done"):
                obj.setProperty("_ws_done", True)
                self._restore(obj)
            elif kind == QEvent.Hide and self._ours(obj) and not event.spontaneous():
                self._save(obj)
        except Exception:
            pass
        return False

    @staticmethod
    def _key(obj):
        return "dialogs/" + type(obj).__name__

    def _read(self, key, name, default):
        """New flat key (e.g. dialogs/ObjectRemoverDialogWidth); the old nested one
        (dialogs/ObjectRemoverDialog/width) is still read. / Новый «плоский» ключ; старый вложенный ещё читается."""
        new = self.settings.value(key + name.capitalize(), None)
        if new is None:
            new = self.settings.value(key + "/" + name, default)
        return new

    def _restore(self, dialog):
        key = self._key(dialog)
        try:
            width = int(self._read(key, "width", 0) or 0)
            height = int(self._read(key, "height", 0) or 0)
        except (TypeError, ValueError):
            return
        if width >= 200 and height >= 150:
            dialog.resize(width, height)
        if str(self._read(key, "maximized", "false")).lower() == "true":
            QTimer.singleShot(0, lambda: dialog.setWindowState(
                dialog.windowState() | Qt.WindowMaximized))

    def _save(self, dialog):
        if dialog.isMinimized():
            return
        key = self._key(dialog)
        size = dialog.normalGeometry().size() if dialog.isMaximized() else dialog.size()
        if size.width() < 200 or size.height() < 150:
            return
        self.settings.setValue(key + "Width", size.width())
        self.settings.setValue(key + "Height", size.height())
        self.settings.setValue(key + "Maximized", "true" if dialog.isMaximized() else "false")
        # Remove the old nested keys. / Удалить старые вложенные ключи.
        self.settings.remove(key)
        self.settings.sync()


def install(app):
    keeper = WindowStateKeeper(app)
    app.installEventFilter(keeper)
    return keeper
