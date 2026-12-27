import os
import threading
import sys
from PySide6.QtGui import QIcon
from PySide6.QtCore import QTimer, QThreadPool
from PySide6.QtWidgets import QApplication, QMessageBox
from ui.main_window import MainWindow
import winstate
from core.media import kill_active_processes, cleanup_assets, ffmpeg_available
from i18n import tr

# Program information (shown in the "About" dialog).
# Сведения о программе (показываются в диалоге «О программе»).
APP_NAME = "SimpleCut"
APP_VERSION = "1.0.1"
APP_DATE = "27.12.26"      # date of last update / дата последнего обновления
GITHUB_URL = "https://github.com/r57zone/SimpleCut"


def main():
    app = QApplication(sys.argv)
    app.setApplicationName(APP_NAME)
    app.setApplicationVersion(APP_VERSION)
    app.setProperty("github_url", GITHUB_URL)
    app.setProperty("app_date", APP_DATE)
    # Application icon: Icon.ico next to this file (optional).
    # Значок приложения: Icon.ico рядом с этим файлом (необязателен).
    icon_path = os.path.join(os.path.dirname(os.path.abspath(sys.executable)) if getattr(sys, "frozen", False)
                             else os.path.dirname(os.path.abspath(__file__)), "Icon.ico")
    if os.path.isfile(icon_path):
        app.setWindowIcon(QIcon(icon_path))
    # Dialog sizes and maximized state are restored from the ini file.
    # Размеры диалогов и состояние «развёрнуто» восстанавливаются из ini-файла.
    winstate.install(app)
    window = MainWindow()
    window.show()
    if not ffmpeg_available():
        # Checked at start: without FFmpeg nothing can be loaded or rendered.
        # Проверка при запуске: без FFmpeg нельзя ни загружать, ни рендерить.
        QTimer.singleShot(0, lambda: QMessageBox.critical(
            window, tr("FFMPEG_MISSING_TITLE"), tr("FFMPEG_MISSING_TEXT")))
    code = app.exec()
    # Orderly exit: stop helper processes and finish the threads, then leave normally (an abrupt os._exit
    # makes Qt print "QThreadStorage: entry ... destroyed before end of thread"). Only if something hangs,
    # a watchdog thread ends the program after a few seconds.
    # Корректный выход: останавливаем процессы и потоки, затем выходим обычным способом (резкий os._exit
    # вызывает сообщение Qt "QThreadStorage: entry ... destroyed before end of thread"). Только если что-то
    # зависло, через несколько секунд программу завершает сторожевой поток.
    def hard_exit():
        try:
            sys.stdout.flush()
            sys.stderr.flush()
        except Exception:
            pass
        os._exit(code)
    watchdog = threading.Timer(6.0, hard_exit)
    watchdog.daemon = True
    watchdog.start()
    try:
        kill_active_processes()
        worker = getattr(window, "render_worker", None)
        if worker is not None and worker.isRunning():
            worker.cancel()
            worker.wait(3000)
        QThreadPool.globalInstance().waitForDone(3000)
        window.app_settings.sync()
        cleanup_assets()
    except Exception:
        pass
    window.deleteLater()
    app.processEvents()
    del window
    del app
    sys.exit(code)


if __name__ == "__main__":
    main()