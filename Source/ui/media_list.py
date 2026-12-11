"""Media files panel: thumbnails, two views (grid / list), reordering by drag and drop. / Панель «Медиафайлы»: превью, два вида (сетка / список), перестановка перетаскиванием."""
import os
import threading
import time

from PySide6.QtCore import (Qt, QSize, QRectF, QUrl, QMimeData, Signal, QObject,
                            QRunnable, QThreadPool, QTimer)
from PySide6.QtGui import QPixmap, QImage, QPainter, QColor, QDrag, QFontMetrics, QTextOption
from PySide6.QtWidgets import (QListWidget, QListView, QStyledItemDelegate, QStyle,
                               QMenu, QAbstractItemView, QApplication)

from core.media import media_type, extract_frame, app_dir
from i18n import tr

THUMB_W, THUMB_H = 192, 108
MODES = ("grid", "list")
PAD = 8


class _ThumbSignals(QObject):
    ready = Signal(str, object)


class _ThumbTask(QRunnable):
    """Thumbnails are computed in the background: FFmpeg per file is slow for the GUI thread. / Превью считается в фоне: FFmpeg на каждый файл — долго для GUI-потока."""

    def __init__(self, path, signals, stop_event):
        super().__init__()
        self.path = path
        self.signals = signals
        self.stop_event = stop_event

    def run(self):
        image = QImage()
        try:
            kind = media_type(self.path)
            if kind == "image":
                image = QImage(self.path)
            elif kind == "video":
                image = extract_frame(self.path, 1.0, low_priority=True)
                if image.isNull():
                    image = extract_frame(self.path, 0.0, low_priority=True)
            if not image.isNull():
                image = image.scaled(THUMB_W, THUMB_H, Qt.KeepAspectRatio,
                                     Qt.SmoothTransformation)
        except Exception:
            image = QImage()
        if self.stop_event.is_set():
            return
        try:
            self.signals.ready.emit(self.path, image)
        except RuntimeError:
            pass


class MediaDelegate(QStyledItemDelegate):
    def __init__(self, view):
        super().__init__(view)
        self.view = view

    def thumb_size(self):
        return (48, 27) if self.view.mode == "list" else (112, 63)

    def sizeHint(self, option, index):
        view = self.view
        tw, th = self.thumb_size()
        if view.mode == "list":
            return QSize(max(120, view.viewport().width() - 10), th + 2 * PAD)
        return QSize(tw + 2 * PAD + 16, th + 36 + 2 * PAD)

    def _layout(self, rect):
        tw, th = self.thumb_size()
        if self.view.mode == "list":
            thumb = QRectF(rect.left() + PAD, rect.center().y() - th / 2.0, tw, th)
            text = QRectF(thumb.right() + PAD, rect.top(),
                          rect.right() - thumb.right() - 2 * PAD, rect.height())
            return thumb, text, Qt.AlignVCenter | Qt.AlignLeft
        thumb = QRectF(rect.center().x() - tw / 2.0, rect.top() + PAD, tw, th)
        text = QRectF(rect.left() + PAD, thumb.bottom() + 4, rect.width() - 2 * PAD, 34)
        return thumb, text, Qt.AlignHCenter | Qt.AlignTop

    def paint(self, painter, option, index):
        rect = QRectF(option.rect).adjusted(2, 2, -2, -2)
        painter.save()
        painter.setRenderHint(QPainter.Antialiasing)
        painter.setRenderHint(QPainter.SmoothPixmapTransform)
        painter.setPen(Qt.NoPen)
        if option.state & QStyle.State_Selected:
            painter.setBrush(QColor("#354b68"))
        elif option.state & QStyle.State_MouseOver:
            painter.setBrush(QColor("#303640"))
        else:
            painter.setBrush(Qt.NoBrush)
        painter.drawRoundedRect(rect, 5, 5)

        path = index.data(Qt.UserRole) or ""
        thumb_rect, text_rect, flags = self._layout(rect)
        painter.setBrush(QColor("#0d1015"))
        painter.drawRoundedRect(thumb_rect, 3, 3)
        pixmap = self.view.thumbs.get(path)
        if pixmap is not None and not pixmap.isNull():
            scaled = pixmap.scaled(int(thumb_rect.width()), int(thumb_rect.height()),
                                   Qt.KeepAspectRatio, Qt.SmoothTransformation)
            painter.drawPixmap(int(thumb_rect.center().x() - scaled.width() / 2.0),
                               int(thumb_rect.center().y() - scaled.height() / 2.0), scaled)
        elif path and media_type(path) == "audio":
            icon = self.view.audio_icon
            if icon is not None and not icon.isNull():
                side = int(min(thumb_rect.width(), thumb_rect.height()) * 0.6)
                icon = icon.scaled(side, side, Qt.KeepAspectRatio, Qt.SmoothTransformation)
                painter.drawPixmap(int(thumb_rect.center().x() - icon.width() / 2.0),
                                   int(thumb_rect.center().y() - icon.height() / 2.0), icon)

        painter.setPen(QColor("#dedede"))
        text = index.data(Qt.DisplayRole) or ""
        if self.view.mode == "list":
            text = QFontMetrics(painter.font()).elidedText(
                text, Qt.ElideMiddle, int(text_rect.width()))
            painter.drawText(text_rect, flags, text)
        else:
            option_text = QTextOption(flags)
            option_text.setWrapMode(QTextOption.WrapAtWordBoundaryOrAnywhere)
            painter.drawText(text_rect, text, option_text)
        painter.restore()


class MediaList(QListWidget):
    view_changed = Signal(str)
    delete_requested = Signal(list)
    files_dropped = Signal(list)       # files dropped from the file manager / файлы, перетащенные из проводника
    order_changed = Signal(list)       # new path order after reordering / новый порядок путей после перестановки

    def __init__(self):
        super().__init__()
        self.mode = "grid"
        self.thumbs = {}
        self._pending = set()
        self._stop = threading.Event()
        self._signals = _ThumbSignals()
        self._signals.ready.connect(self._on_thumb)
        self._pool = QThreadPool(self)
        self._pool.setMaxThreadCount(1)
        self._hold_until = 0.0
        icon_path = os.path.join(app_dir(), "icons", "sound.png")
        self.audio_icon = QPixmap(icon_path) if os.path.isfile(icon_path) else None
        # We handle dragging ourselves (mouse*Event) and disable the built-in
        # QListView state machine: in icon mode it did not start a drag.
        # Перетаскивание ведём сами (mouse*Event), встроенную машину состояний
        # QListView выключаем: в режиме значков она не начинала drag.
        self.setDragDropMode(QAbstractItemView.NoDragDrop)
        self.setDragEnabled(False)
        self.setAcceptDrops(True)
        self.viewport().setAcceptDrops(True)
        self._press_pos = None
        self._press_path = None
        self.setDropIndicatorShown(False)
        self.setSelectionMode(QAbstractItemView.SingleSelection)
        self.setMouseTracking(True)
        self.setItemDelegate(MediaDelegate(self))
        self.setStyleSheet("""
            QListWidget { background: #202329; border: none; color: #dedede; padding: 5px; }
        """)
        self.apply_view()

    # --- view ---------------------------------------------------------------
    # --- вид ----------------------------------------------------------------

    def set_view(self, mode=None):
        if mode in MODES:
            self.mode = mode
        self.apply_view()

    def apply_view(self):
        if self.mode == "grid":
            self.setViewMode(QListView.IconMode)
            self.setFlow(QListView.LeftToRight)
            self.setWrapping(True)
            self.setSpacing(4)
        else:
            self.setViewMode(QListView.ListMode)
            self.setFlow(QListView.TopToBottom)
            self.setWrapping(False)
            self.setSpacing(2)
        # we reorder items ourselves (dropEvent), so built-in movement is disabled
        # элементы переставляем сами (dropEvent), поэтому встроенное движение выключено
        self.setMovement(QListView.Static)
        self.setResizeMode(QListView.Adjust)
        self.setUniformItemSizes(True)
        self.scheduleDelayedItemsLayout()
        self.viewport().update()

    def resizeEvent(self, event):
        super().resizeEvent(event)
        if self.mode != "grid":
            self.scheduleDelayedItemsLayout()

    def contextMenuEvent(self, event):
        item = self.itemAt(event.pos())
        menu = QMenu(self)
        delete_action = None
        if item is not None:
            self.setCurrentItem(item)
            delete_action = menu.addAction(tr("DELETE"))
            menu.addSeparator()
        view_menu = menu.addMenu(tr("MEDIA_VIEW"))
        mode_actions = {}
        for mode, key in (("grid", "MEDIA_VIEW_GRID"), ("list", "MEDIA_VIEW_LIST")):
            action = view_menu.addAction(tr(key))
            action.setCheckable(True)
            action.setChecked(self.mode == mode)
            mode_actions[action] = mode
        chosen = menu.exec(event.globalPos())
        if chosen is None:
            return
        if delete_action is not None and chosen == delete_action:
            path = item.data(Qt.UserRole)
            if path:
                self.delete_requested.emit([path])
        elif chosen in mode_actions:
            self.set_view(mode=mode_actions[chosen])
            self.view_changed.emit(self.mode)

    # --- thumbnails ---------------------------------------------------------
    # --- превью -------------------------------------------------------------

    def request_thumb(self, path):
        if path in self.thumbs or path in self._pending:
            return
        if media_type(path) == "audio":
            return
        self._pending.add(path)
        remaining = self._hold_until - time.monotonic()
        if remaining > 0:
            QTimer.singleShot(int(remaining * 1000) + 50, lambda p=path: self._start_thumb(p))
        else:
            self._start_thumb(path)

    def hold_background(self, seconds=2.0):
        """Right after opening a project thumbnails start a little later: the GUI has priority. / Сразу после открытия проекта превью стартуют чуть позже: приоритет у интерфейса."""
        self._hold_until = time.monotonic() + seconds

    def _start_thumb(self, path):
        if not self._stop.is_set():
            self._pool.start(_ThumbTask(path, self._signals, self._stop))

    def _on_thumb(self, path, image):
        self._pending.discard(path)
        if image is not None and not image.isNull():
            self.thumbs[path] = QPixmap.fromImage(image)
            self.viewport().update()

    def shutdown(self):
        self._stop.set()
        self._pool.clear()
        self._pool.waitForDone(3000)

    def paths(self):
        return [self.item(i).data(Qt.UserRole) for i in range(self.count())]

    # --- drag and drop --------------------------------------------------------
    # --- перетаскивание -------------------------------------------------------

    def mousePressEvent(self, event):
        self._press_pos = None
        self._press_path = None
        if event.button() == Qt.LeftButton:
            item = self.itemAt(event.position().toPoint())
            if item is not None:
                self._press_pos = event.position().toPoint()
                self._press_path = item.data(Qt.UserRole)
        super().mousePressEvent(event)

    def mouseMoveEvent(self, event):
        if (self._press_pos is not None and self._press_path
                and event.buttons() & Qt.LeftButton):
            distance = (event.position().toPoint() - self._press_pos).manhattanLength()
            if distance >= QApplication.startDragDistance():
                path = self._press_path
                self._press_pos = None
                self._press_path = None
                self._begin_drag(path)
                return
        super().mouseMoveEvent(event)

    def mouseReleaseEvent(self, event):
        self._press_pos = None
        self._press_path = None
        super().mouseReleaseEvent(event)

    def _begin_drag(self, path):
        mime = QMimeData()
        mime.setUrls([QUrl.fromLocalFile(path)])
        mime.setText(path)
        drag = QDrag(self)
        drag.setMimeData(mime)
        pixmap = self.thumbs.get(path)
        if pixmap is not None and not pixmap.isNull():
            drag.setPixmap(pixmap.scaledToWidth(96, Qt.SmoothTransformation))
        drag.exec(Qt.CopyAction | Qt.MoveAction, Qt.CopyAction)

    @staticmethod
    def _dropped_paths(mime):
        paths = [u.toLocalFile() for u in mime.urls() if u.isLocalFile()] \
            if mime.hasUrls() else []
        return [p for p in paths if os.path.isfile(p)]

    def dragEnterEvent(self, event):
        if event.mimeData().hasUrls():
            event.setDropAction(Qt.CopyAction)
            event.accept()
        else:
            event.ignore()

    def dragMoveEvent(self, event):
        if event.mimeData().hasUrls():
            event.setDropAction(Qt.CopyAction)
            event.accept()
        else:
            event.ignore()

    def _insert_row(self, pos):
        item = self.itemAt(pos)
        if item is None:
            return self.count()
        rect = self.visualItemRect(item)
        row = self.row(item)
        before = (pos.x() < rect.center().x()) if self.mode == "grid" \
            else (pos.y() < rect.center().y())
        return row if before else row + 1

    def dropEvent(self, event):
        pos = event.position().toPoint()
        if event.source() is self:
            item = self.currentItem()
            if item is None:
                event.ignore()
                return
            row = self.row(item)
            target = self._insert_row(pos)
            if target > row:
                target -= 1
            if target != row:
                taken = self.takeItem(row)
                self.insertItem(target, taken)
                self.setCurrentItem(taken)
                self.order_changed.emit(self.paths())
            event.setDropAction(Qt.MoveAction)
            event.accept()
            return
        paths = self._dropped_paths(event.mimeData())
        if not paths:
            event.ignore()
            return
        event.setDropAction(Qt.CopyAction)
        event.accept()
        self.files_dropped.emit(paths)
