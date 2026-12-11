"""Color picking: a dialog with brightness 255 by default and a global eyedropper. / Выбор цвета: диалог с яркостью 255 по умолчанию и глобальной пипеткой."""
from PySide6.QtCore import Qt, QRect, QPoint, QTimer, Signal
from PySide6.QtGui import QColor, QPainter, QPixmap, QPen, QFont, QGuiApplication, QCursor
from PySide6.QtWidgets import QColorDialog, QPushButton, QWidget

from i18n import tr


class ScreenPicker(QWidget):
    """Full-screen eyedropper: a snapshot of all screens; a click picks the color immediately,
    Esc or right button cancels.
    Полноэкранная «пипетка»: снимок всех экранов; клик сразу берёт цвет,
    Esc или правая кнопка — отмена."""
    colorPicked = Signal(QColor)
    cancelled = Signal()

    def __init__(self):
        super().__init__(None, Qt.FramelessWindowHint | Qt.WindowStaysOnTopHint | Qt.Tool)
        self.setCursor(Qt.CrossCursor)
        self.setMouseTracking(True)
        screens = QGuiApplication.screens()
        self.area = QRect()
        for screen in screens:
            self.area = self.area.united(screen.geometry())
        pixmap = QPixmap(self.area.size())
        pixmap.fill(Qt.black)
        painter = QPainter(pixmap)
        for screen in screens:
            shot = screen.grabWindow(0)
            target = QRect(screen.geometry().topLeft() - self.area.topLeft(),
                           screen.geometry().size())
            painter.drawPixmap(target, shot)
        painter.end()
        self.shot = pixmap
        self.image = pixmap.toImage()
        self.pos_now = QPoint(0, 0)
        self.locked = None
        self.setGeometry(self.area)

    def _color_at(self, pos):
        x = max(0, min(self.image.width() - 1, pos.x()))
        y = max(0, min(self.image.height() - 1, pos.y()))
        return QColor(self.image.pixelColor(x, y))

    def start(self):
        self.pos_now = self.mapFromGlobal(QCursor.pos())
        self.show()
        self.raise_()
        self.activateWindow()
        self.setFocus()

    def paintEvent(self, event):
        painter = QPainter(self)
        painter.drawPixmap(0, 0, self.shot)
        pos = self.locked if self.locked is not None else self.pos_now
        color = self._color_at(pos)
        grid, cell = 11, 12
        size = grid * cell
        box = QRect(pos.x() + 22, pos.y() + 22, size, size + 36)
        if box.right() > self.width():
            box.moveRight(pos.x() - 22)
        if box.bottom() > self.height():
            box.moveBottom(pos.y() - 22)
        painter.fillRect(box.adjusted(-3, -3, 3, 3), QColor("#10131a"))
        for gy in range(grid):
            for gx in range(grid):
                c = self._color_at(QPoint(pos.x() + gx - grid // 2, pos.y() + gy - grid // 2))
                painter.fillRect(box.left() + gx * cell, box.top() + gy * cell,
                                 cell, cell, c)
        mid = box.left() + (grid // 2) * cell
        painter.setPen(QPen(QColor("#ffffff"), 1))
        painter.drawRect(mid, box.top() + (grid // 2) * cell, cell, cell)
        painter.fillRect(box.left(), box.top() + size + 4, 28, 28, color)
        painter.setPen(QColor("#e8eef6"))
        painter.setFont(QFont("Segoe UI", 9, QFont.Bold))
        painter.drawText(box.left() + 36, box.top() + size + 4, size - 36, 28,
                         Qt.AlignVCenter | Qt.AlignLeft, color.name().upper())

    def mouseMoveEvent(self, event):
        if self.locked is None:
            self.pos_now = event.position().toPoint()
            self.update()

    def mousePressEvent(self, event):
        if event.button() == Qt.RightButton:
            self._finish(None)
            return
        self._finish(self._color_at(event.position().toPoint()))

    def keyPressEvent(self, event):
        if event.key() == Qt.Key_Escape:
            self._finish(None)

    def _finish(self, color):
        self.close()
        if color is None:
            self.cancelled.emit()
        else:
            self.colorPicked.emit(color)


def pick_color(initial, parent=None, title="", alpha=False):
    """Returns the chosen QColor, or an invalid QColor on cancel. / Возвращает выбранный QColor или недействительный QColor при отмене."""
    dialog = QColorDialog(parent)
    dialog.setWindowTitle(title or tr("COLOR_PICK_TITLE"))
    dialog.setOption(QColorDialog.DontUseNativeDialog, True)
    if alpha:
        dialog.setOption(QColorDialog.ShowAlphaChannel, True)
    start = QColor(initial)
    if start.value() < 255 and start.value() == 0:
        # Black opens the palette at zero brightness, leaving nothing to choose from.
        # Чёрный цвет открывает палитру с нулевой яркостью — выбирать в ней нечего.
        start = QColor.fromHsv(max(0, start.hue()), start.saturation(), 255, start.alpha())
    dialog.setCurrentColor(start)
    state = {"picker": None}

    def run_picker():
        # hide() would end exec(), so the window is only made invisible.
        # hide() завершил бы exec(), поэтому окно лишь делается невидимым.
        origin = dialog.pos()
        dialog.setWindowOpacity(0.0)
        dialog.move(-20000, -20000)

        def begin():
            picker = ScreenPicker()
            picker.setWindowModality(Qt.ApplicationModal)
            state["picker"] = picker

            def done(color=None):
                if color is not None and color.isValid():
                    dialog.setCurrentColor(color)
                dialog.move(origin)
                dialog.setWindowOpacity(1.0)
                dialog.raise_()
                dialog.activateWindow()
            picker.colorPicked.connect(done)
            picker.cancelled.connect(done)
            picker.start()
        QTimer.singleShot(200, begin)

    try:
        button = QPushButton(tr("COLOR_PIPETTE"))
        button.setAutoDefault(False)
        button.clicked.connect(run_picker)
        dialog.layout().addWidget(button)
    except Exception:
        pass
    if dialog.exec():
        return dialog.currentColor()
    return QColor()
