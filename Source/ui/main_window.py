import os
import json
import time
import uuid
import traceback

from PySide6.QtCore import Qt, QTimer, QElapsedTimer, QUrl, QRectF, QMimeData, QSettings, QSize, QEvent
from PySide6.QtGui import (QAction, QActionGroup, QKeySequence, QImage, QPainter, QColor, QFont,
                           QDrag, QDesktopServices, QGuiApplication, QIcon, QTransform)
from PySide6.QtWidgets import (QApplication, QDialog, QCheckBox,
    QMainWindow, QWidget, QListWidget, QListWidgetItem, QFileDialog, QVBoxLayout,
    QHBoxLayout, QLabel, QPushButton, QSplitter, QMessageBox, QProgressDialog,
    QScrollBar, QInputDialog, QDialog, QAbstractItemView, QGridLayout, QSizePolicy
)

try:
    from PySide6.QtMultimedia import QMediaPlayer, QAudioOutput, QVideoSink
    MULTIMEDIA_AVAILABLE = True
except ImportError:
    MULTIMEDIA_AVAILABLE = False

from core.media import (kill_active_processes, app_dir, settings_path, media_type, extract_frame_cached, load_image,
                        get_duration, get_display_size)
from core.model import (fit_place_to_canvas, text_anim, TEXT_STYLE_KEYS, clip_removers, color_correction_active, clip_geometry, clip_order_key, clip_level, clip_video_fades,
                        clip_audio_fades, fade_gain, new_track, default_settings,
                        normalize_settings, fps_rational, clip_missing, missing_files,
                        format_timecode, clip_speed, TRANSITIONS, TRANSITION_LABEL_KEYS,
                        set_default_transition, default_transition,
                        clip_motion, motion_at, motion_scale,
                        is_still, clip_place, default_place, place_from_pan_crop, place_turn, turn_place,
                        to_project_path, resolve_media_path, clip_color_correction,
                        DEFAULT_IMAGE_DURATION, DROP_MODES, loop_local_time)
from core.render import build_render_command, build_gif_command, RenderWorker, RenderLog, set_gpu, render_log_path
from effects import (default_text, TextDialog, PlacementDialog, text_image,
                     apply_source_crop, norm_crop, crop_active)
from remover import ObjectRemoverDialog
from greenscreen import GreenScreenDialog
from filters import FilterDialog
from ui.progress import RenderProgressDialog, ShutdownDialog, notify_finished, stop_flash
from stabilize import StabilizeDialog
from i18n import tr, load_language, available_languages, current_language
from ui.style import apply_theme, SCROLLBAR
from ui.preview import PreviewWidget, FULL_FRAME, NO_CROP
from ui.timeline import TimelineWidget, FILTER_EFFECTS
from ui.media_list import MediaList
from ui.dialogs import (SnapSettingsDialog, FadeSettingsDialog, ImageDurationDialog, OutputSettingsDialog, GifExportDialog, ClipPropertiesDialog,
                        ColorCorrectionDialog)

FULL_RECT = (0.0, 0.0, 1.0, 1.0)
SUPPORT_URL = "https://dalink.to/r57zone"
GITHUB_URL = "https://github.com/r57zone/SimpleCut"


class ElidedLabel(QLabel):
    """Label that shortens its text with "…" instead of widening the layout. / Надпись, которая сокращает текст многоточием, а не расширяет раскладку."""

    def __init__(self, text="", parent=None):
        super().__init__(parent)
        self._full = text
        self.setMinimumWidth(0)
        self.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Preferred)

    def setText(self, text):
        self._full = text
        self.setToolTip(text)
        self.update()

    def paintEvent(self, event):
        painter = QPainter(self)
        painter.setPen(QColor("#9aa3af"))
        painter.drawText(self.rect(), Qt.AlignLeft | Qt.AlignVCenter,
                         self.fontMetrics().elidedText(self._full, Qt.ElideRight, self.width()))


class MainWindow(QMainWindow):
    SEEK_TOLERANCE_PLAY_MS = 350
    SEEK_TOLERANCE_PAUSE_MS = 40
    def __init__(self):
        super().__init__()
        self.setWindowTitle("SimpleCut")
        self.resize(1280, 800)
        self.app_settings = QSettings(
            settings_path(), QSettings.IniFormat)
        load_language(self.app_settings.value("language", None) or None)
        # Preview resolution (0.3 / 0.5 / 0.7 / 1): affects only the on-screen preview, saved globally.
        # Разрешение предпросмотра (0.3 / 0.5 / 0.7 / 1): только картинка на экране, сохраняется глобально.
        try:
            self.preview_scale = float(self.app_settings.value("view/preview_scale", 1.0))
        except (TypeError, ValueError):
            self.preview_scale = 1.0
        if self.preview_scale not in (0.3, 0.5, 0.7, 1.0):
            self.preview_scale = 1.0
        self.show_preview_filters = str(
            self.app_settings.value("view/preview_filters", "true")).lower() != "false"
        # GPU encoding is a global setting (saved in settings.ini, not in the project).
        # Кодирование на GPU — глобальная настройка (в settings.ini, не в проекте).
        set_gpu(str(self.app_settings.value("export/gpu", "false")).lower() == "true")
        self._marks = []
        self.project_path = None
        self.output_path = None
        # The output folder is global: stored only in settings.ini, not in the project.
        # Папка вывода глобальна: хранится только в settings.ini, не в проекте.
        self.output_dir = str(self.app_settings.value("output_dir", "") or "")
        self.setAcceptDrops(True)
        self.project_settings = default_settings()
        self.settings_configured = False
        self.media_files = []
        self.render_worker = None
        self.render_dialog = None
        self.audio_players = {}
        self.video_players = {}
        self._text_cache = {}
        self._missing_cache = {}
        self.preview_timer = QTimer(self)
        self.preview_timer.setInterval(30)
        self.preview_timer.timeout.connect(self._preview_tick)
        # While the playhead is dragged only the latest position is shown (decoding a frame takes time, and the
        # interface froze when every mouse move triggered one).
        # Пока тянут курсор, показывается только последняя позиция (декодирование кадра занимает время, и интерфейс
        # зависал, когда каждое движение мыши запускало его).
        self._seek_timer = QTimer(self)
        self._seek_timer.setSingleShot(True)
        self._seek_timer.setInterval(80)
        self._seek_timer.timeout.connect(self._apply_pending_seek)
        self._pending_seek = None
        self.preview_clock = QElapsedTimer()
        self.preview_start_time = 0.0
        self.preview_is_playing = False
        self._saved_signature = None
        self._autosaved_signature = None
        self._closing = False
        self.autosave_timer = QTimer(self)
        self.autosave_timer.setInterval(60000)
        self.autosave_timer.timeout.connect(self._autosave)
        self.notify_done = str(self.app_settings.value("notify_done", "true")).lower() not in ("false", "0")
        self._build_ui()
        self._build_menu()
        self._build_status_bar()
        apply_theme(self)
        self._restore_state()
        self.timeline.snap_ms = max(0, self._ini_int(self.app_settings.value("snap_ms"), 333))
        for kind in ("in", "out"):
            try:
                value = float(self.app_settings.value("fade/" + kind, 0.333))
            except (TypeError, ValueError):
                value = 0.333
            self.timeline.fade_default[kind] = min(600.0, max(0.1, value))
        try:
            self.timeline.text_duration = min(600.0, max(0.1, float(self.app_settings.value("duration/text", 3.0))))
        except (TypeError, ValueError):
            self.timeline.text_duration = 3.0
        try:
            self.timeline.image_duration = min(600.0, max(0.1, float(self.app_settings.value("duration/image", 1.0))))
        except (TypeError, ValueError):
            self.timeline.image_duration = 1.0
        mode = str(self.app_settings.value("drop/mode", "asis"))
        self.timeline.drop_mode = mode if mode in DROP_MODES else "asis"
        self.timeline.fps_provider = lambda: self.project_settings.get("fps", 30.0)
        self.preview.set_project_size(self.project_settings["width"],
                                      self.project_settings["height"])
        self.timeline.set_project_size(self.project_settings["width"],
                                       self.project_settings["height"])
        self.timeline.playhead_changed.connect(self.on_playhead_changed)
        self.timeline.track_rename_requested.connect(self.rename_track_dialog)
        self.timeline.status_message.connect(self._on_status_message)
        self.timeline.content_changed.connect(self.invalidate_preview)
        self.timeline.content_changed.connect(self.timeline.sync_scrollbar)
        self.timeline.history_changed.connect(self._sync_history_buttons)
        self.timeline.render_range_requested.connect(self.render_range)
        self.timeline.range_changed.connect(self._sync_range_action)
        self.timeline.files_dropped.connect(self.add_dropped_files)
        self.preview.text_edit_requested.connect(self.edit_text_clip)
        if not MULTIMEDIA_AVAILABLE:
            self.statusBar().showMessage(tr("NEED_MULTIMEDIA"))
        self._sync_transport()
        self._saved_signature = self._state_signature()
        if self.autosave_enabled():
            self.autosave_timer.start()
        QTimer.singleShot(0, self._offer_recovery)
        self._sync_history_buttons()
        self._sync_range_action()

    # --- window state: only size, maximized flag and splitter ----------
    # --- состояние окна: только размер, развернутость и сплиттер ----------

    @staticmethod
    def _ini_int(value, fallback):
        try:
            return int(str(value).strip())
        except (TypeError, ValueError):
            return fallback

    def _restore_state(self):
        s = self.app_settings
        maximized = str(s.value("window/maximized", "false")).lower() in ("true", "1", "yes")
        width = self._ini_int(s.value("window/width"), 1280)
        height = self._ini_int(s.value("window/height"), 800)
        width = max(720, min(7680, width))
        height = max(480, min(4320, height))
        self.resize(width, height)
        screen = QGuiApplication.primaryScreen()
        if screen is not None:
            area = screen.availableGeometry()
            self.move(max(area.x(), area.x() + (area.width() - width) // 2),
                      max(area.y(), area.y() + (area.height() - height) // 2))
        if maximized:
            self.showMaximized()
        parts = str(s.value("window/splitter", "") or "").split(",")
        if len(parts) == 2:
            top = self._ini_int(parts[0], 430)
            bottom = self._ini_int(parts[1], 320)
            if top > 40 and bottom > 40:
                self.main_splitter.setSizes([top, bottom])

    def _save_state(self):
        s = self.app_settings
        s.setValue("window/maximized", "true" if self.isMaximized() else "false")
        geo = self.normalGeometry()
        s.setValue("window/width", geo.width())
        s.setValue("window/height", geo.height())
        s.setValue("window/splitter",
                   ",".join(str(v) for v in self.main_splitter.sizes()))
        s.setValue("output_dir", self.output_dir)
        s.sync()

    def _sync_range_action(self):
        if hasattr(self, "render_range_action"):
            self.render_range_action.setVisible(self.timeline.get_range() is not None)

    # --- interface --------------------------------------------------------
    # --- интерфейс --------------------------------------------------------

    def _make_transport(self, compact=False):
        size, height = (30, 24) if compact else (42, 30)
        icon_size = QSize(18, 18) if compact else QSize(22, 22)
        specs = (("prev.png", tr("TIP_PREV"), self.timeline.goto_previous_cut, "prev"),
                 ("play.png", tr("TIP_PLAY"), self.start_playback, "play"),
                 ("pause.png", tr("TIP_PAUSE"), self.pause, "pause"),
                 ("stop.png", tr("TIP_STOP"), self.stop, "stop"),
                 ("next.png", tr("TIP_NEXT"), self.timeline.goto_next_cut, "next"))
        buttons = {}
        icon_dir = os.path.join(app_dir(), "icons")
        for icon_name, tip, slot, key in specs:
            button = QPushButton("")
            icon_path = os.path.join(icon_dir, icon_name)
            if os.path.isfile(icon_path):
                icon = QIcon(icon_path)
                if not icon.isNull():
                    button.setIcon(icon)
                    button.setIconSize(icon_size)
            button.setFixedSize(size, height)
            button.setToolTip(tip)
            button.clicked.connect(slot)
            if compact:
                button.setStyleSheet("QPushButton { padding: 0px; }")
            buttons[key] = button
        return buttons

    def _tool(self, text, tip, slot, icon_name=None):
        button = QPushButton("" if icon_name else text)
        button.setFixedSize(42, 30)
        button.setToolTip(tip)
        button.clicked.connect(slot)
        if icon_name:
            path = os.path.join(app_dir(), "icons", icon_name)
            if os.path.isfile(path):
                icon = QIcon(path)
                if not icon.isNull():
                    button.setIcon(icon)
                    button.setIconSize(QSize(18, 18))
            button.setText("")
        return button

    def _build_ui(self):
        central = QWidget()
        self.setCentralWidget(central)
        main_layout = QVBoxLayout(central)
        main_layout.setContentsMargins(8, 8, 8, 8)
        main_layout.setSpacing(7)
        self.timeline = TimelineWidget()
        self.split_button = self._tool("", tr("TIP_SPLIT"),
                                       self.timeline.split_selected, "split.png")
        self.delete_button = self._tool("", tr("TIP_DELETE"),
                                        self.timeline.delete_selected, "delete.png")
        self.copy_button = self._tool("", tr("TIP_COPY"),
                                      self.timeline.copy_selected, "copy.png")
        self.paste_button = self._tool("", tr("TIP_PASTE"),
                                       self.timeline.paste_clip, "paste.png")
        self.text_button = self._tool("", tr("TIP_TEXT"), self.text_action, "text.png")
        self.pancrop_button = self._tool("", tr("TIP_CROP"), self.edit_pan_crop, "crop.png")
        self.undo_button = self._tool("", tr("TIP_UNDO"), self.timeline.undo, "undo.png")
        self.redo_button = self._tool("", tr("TIP_REDO"), self.timeline.redo, "redo.png")
        self.add_video_button = self._tool("+", tr("ADD_VIDEO_TRACK"),
                                           lambda: self.timeline.add_track("video"),
                                           "add_video.png")
        self.add_audio_button = self._tool("+", tr("ADD_AUDIO_TRACK"),
                                           lambda: self.timeline.add_track("audio"),
                                           "add_audio.png")

        upper = QSplitter(Qt.Horizontal)
        media_panel = self.media_panel = QWidget()
        media_layout = QVBoxLayout(media_panel)
        media_layout.setContentsMargins(0, 0, 0, 0)
        media_layout.setSpacing(4)
        self.add_button = QPushButton(tr("ADD_FILES"))
        self.add_button.setFixedHeight(32)
        self.add_button.clicked.connect(self.open_media)
        self.media_list = MediaList()
        saved_view = str(self.app_settings.value("media/view", "grid"))
        self.media_list.set_view("list" if saved_view == "list" else "grid")
        self.media_list.view_changed.connect(self._save_media_view)
        self.media_list.files_dropped.connect(self.add_dropped_files)
        self.media_list.order_changed.connect(self._media_order_changed)
        self.media_list.delete_requested.connect(self.remove_media_from_library)
        self.media_list.itemDoubleClicked.connect(self.add_selected_media)
        media_layout.addWidget(self.add_button)
        media_layout.addWidget(self.media_list, 1)

        preview_panel = QWidget()
        preview_layout = QVBoxLayout(preview_panel)
        preview_layout.setContentsMargins(0, 0, 0, 0)
        preview_layout.setSpacing(4)
        self.preview = PreviewWidget()
        self.preview.setMinimumSize(400, 230)
        self.preview.set_background(str(self.app_settings.value("preview/background", "dark")))
        self.preview.background_changed.connect(self._save_preview_background)
        self.preview.resolution = self.preview_scale
        self.preview.resolution_changed.connect(self._set_preview_scale)
        preview_layout.addWidget(self.preview, 1)
        mini = self._make_transport(compact=True)
        self.mini_prev, self.mini_play = mini["prev"], mini["play"]
        self.mini_pause, self.mini_stop, self.mini_next = mini["pause"], mini["stop"], mini["next"]
        # Information label on the left; the buttons stay centred (equal stretch left and right).
        # Информационная надпись слева; кнопки остаются по центру (одинаковая растяжка слева и справа).
        row = QGridLayout()
        row.setContentsMargins(0, 2, 0, 0)
        row.setHorizontalSpacing(4)
        self.effects_label = ElidedLabel("")
        self.effects_label.setStyleSheet("color:#9aa3af;")
        row.addWidget(self.effects_label, 0, 0)
        buttons = QHBoxLayout()
        buttons.setSpacing(4)
        for key in ("prev", "play", "pause", "stop", "next"):
            buttons.addWidget(mini[key])
        row.addLayout(buttons, 0, 1)
        row.addWidget(QWidget(), 0, 2)
        row.setColumnStretch(0, 1)
        row.setColumnStretch(2, 1)
        preview_layout.addLayout(row)

        main = self._make_transport()
        self.prev_button, self.play_button = main["prev"], main["play"]
        self.pause_button, self.stop_button, self.next_button = \
            main["pause"], main["stop"], main["next"]
        self.time_label = QLabel("00:00:00")
        self.duration_label = QLabel("/ 00:00:00")
        self.time_label.hide()
        self.duration_label.hide()

        upper.addWidget(media_panel)
        upper.addWidget(preview_panel)
        upper.setSizes([270, 900])
        upper_panel = QWidget()
        upper_layout = QVBoxLayout(upper_panel)
        upper_layout.setContentsMargins(0, 0, 0, 0)
        upper_layout.addWidget(upper, 1)

        timeline_panel = QWidget()
        timeline_layout = QVBoxLayout(timeline_panel)
        timeline_layout.setContentsMargins(0, 0, 0, 0)
        timeline_layout.setSpacing(2)
        self.timeline_scrollbar = QScrollBar(Qt.Horizontal)
        self.timeline_scrollbar.setMinimumHeight(13)
        self.timeline_scrollbar.setStyleSheet(SCROLLBAR)
        self.timeline.horizontal_scrollbar = self.timeline_scrollbar
        self.timeline_scrollbar.valueChanged.connect(self.timeline.set_horizontal_offset)
        self.timeline_vscroll = QScrollBar(Qt.Vertical)
        self.timeline_vscroll.setFixedWidth(13)
        self.timeline_vscroll.setStyleSheet(SCROLLBAR)
        self.timeline.vertical_scrollbar = self.timeline_vscroll
        self.timeline_vscroll.valueChanged.connect(self.timeline.set_vertical_offset)
        timeline_row = QHBoxLayout()
        timeline_row.setContentsMargins(0, 0, 0, 0)
        timeline_row.setSpacing(2)
        timeline_row.addWidget(self.timeline, 1)
        timeline_row.addWidget(self.timeline_vscroll)
        timeline_layout.addLayout(timeline_row, 1)

        row = QHBoxLayout()
        row.setContentsMargins(0, 0, 0, 0)
        row.setSpacing(0)
        row.addSpacing(self.timeline.content_left)
        row.addWidget(self.timeline_scrollbar, 1)
        timeline_layout.addLayout(row)

        row = QHBoxLayout()
        row.setContentsMargins(0, 0, 0, 0)
        row.setSpacing(0)
        add_track_holder = QWidget()
        add_track_layout = QHBoxLayout(add_track_holder)
        add_track_layout.setContentsMargins(0, 4, 4, 0)
        add_track_layout.setSpacing(5)
        add_track_layout.addStretch()
        add_track_layout.addWidget(self.add_video_button)
        add_track_layout.addWidget(self.add_audio_button)
        add_track_holder.setFixedWidth(self.timeline.content_left)
        row.addWidget(add_track_holder)
        controls = QHBoxLayout()
        controls.setContentsMargins(0, 4, 4, 0)
        controls.setSpacing(5)
        for key in ("prev", "play", "pause", "stop", "next"):
            controls.addWidget(main[key])
        controls.addSpacing(14)
        for button in (self.split_button, self.copy_button, self.paste_button,
                       self.delete_button, self.text_button, self.pancrop_button):
            controls.addWidget(button)
        controls.addSpacing(14)
        controls.addWidget(self.undo_button)
        controls.addWidget(self.redo_button)
        controls.addStretch()
        row.addLayout(controls, 1)
        timeline_layout.addLayout(row)

        self.timeline_panel = timeline_panel
        self.main_splitter = QSplitter(Qt.Vertical)
        self.main_splitter.addWidget(upper_panel)
        self.main_splitter.addWidget(timeline_panel)
        self.main_splitter.setHandleWidth(8)
        self.main_splitter.setSizes([430, 320])
        main_layout.addWidget(self.main_splitter, 1)

    def _action(self, menu, title, shortcut, slot):
        action = QAction(title, self)
        if shortcut:
            action.setShortcut(QKeySequence(shortcut))
            action.setShortcutContext(Qt.ApplicationShortcut)
        action.triggered.connect(slot)
        menu.addAction(action)
        return action

    def _build_menu(self):
        menu = self.menuBar()
        file_menu = menu.addMenu(tr("MENU_FILE"))
        self._action(file_menu, tr("NEW"), QKeySequence.New, self.new_project)
        self._action(file_menu, tr("OPEN"), QKeySequence.Open, self.load_project)
        self._action(file_menu, tr("SAVE"), QKeySequence.Save, self.save_project)
        self._action(file_menu, tr("SAVE_AS"), "Ctrl+Shift+S", self.save_project_as)
        file_menu.addSeparator()
        self._action(file_menu, tr("RENDER"), "Ctrl+R", self.render_video)
        self.render_range_action = self._action(file_menu, tr("RENDER_RANGE"),
                                                "Ctrl+Alt+R", self.render_range)
        self.render_range_action.setVisible(False)
        export_menu = file_menu.addMenu(tr("MENU_EXPORT"))
        self._action(export_menu, tr("EXPORT_GIF"), "Ctrl+G", self.export_gif)
        file_menu.addSeparator()
        self._action(file_menu, tr("PROJECT_SETTINGS"), None, self.edit_project_settings)
        file_menu.addSeparator()
        self._action(file_menu, tr("EXIT"), QKeySequence.Quit, self.close)

        edit_menu = menu.addMenu(tr("MENU_EDIT"))
        for title, shortcut, slot in (
            (tr("UNDO"), "Ctrl+Z", self.timeline.undo),
            (tr("REDO"), "Ctrl+Shift+Z", self.timeline.redo),
            (tr("SELECT_ALL"), "Ctrl+A", self.timeline.select_all),
            (tr("SPLIT"), "S", self.timeline.split_selected),
            (tr("DELETE"), "Delete", self.timeline.delete_selected),
            (tr("COPY"), "Ctrl+C", self.timeline.copy_selected),
            (tr("PASTE"), "Ctrl+V", self.timeline.paste_clip),
            (tr("UNLINK"), "U", self.timeline.unlink_selected),
            (tr("LINK"), "G", self.timeline.link_selected),
            (tr("MAGNET_TOGGLE"), "N", self.toggle_magnet),
            (tr("TRACK_UP"), "Ctrl+Up", lambda: self.timeline.move_active_track(-1)),
            (tr("TRACK_DOWN"), "Ctrl+Down", lambda: self.timeline.move_active_track(1)),
            (tr("ADD_OR_EDIT_TEXT"), "T", self.text_action),
            (tr("CROP"), "Ctrl+P", self.edit_pan_crop),
            (tr("CLIP_PROPERTIES"), "Ctrl+E", self._properties_selected),
        ):
            self._action(edit_menu, title, shortcut, slot)

        # The filters live in the clip popup menu; only their shortcuts are registered here.
        # Фильтры находятся во всплывающем меню клипа; здесь регистрируются только их горячие клавиши.
        for shortcut, slot in (("Ctrl+B", self._color_correct_selected),
                               ("Ctrl+Shift+R", self._remover_selected)):
            hidden = QAction(self)
            hidden.setShortcut(QKeySequence(shortcut))
            hidden.setShortcutContext(Qt.ApplicationShortcut)
            hidden.triggered.connect(slot)
            self.addAction(hidden)

        view_menu = menu.addMenu(tr("MENU_VIEW"))
        self.media_toggle = view_menu.addAction(tr("VIEW_MEDIA_PANEL"))
        self.media_toggle.setCheckable(True)
        shown = str(self.app_settings.value("view/media_panel", "true")).lower() != "false"
        self.media_toggle.setChecked(shown)
        self.media_panel.setVisible(shown)
        self.media_toggle.toggled.connect(self._toggle_media_panel)
        self.timeline_toggle = view_menu.addAction(tr("VIEW_TIMELINE"))
        self.timeline_toggle.setCheckable(True)
        shown_tl = str(self.app_settings.value("view/timeline", "true")).lower() != "false"
        self.timeline_toggle.setChecked(shown_tl)
        self.timeline_panel.setVisible(shown_tl)
        self.timeline_toggle.toggled.connect(self._toggle_timeline_panel)
        self.status_toggle = view_menu.addAction(tr("VIEW_STATUSBAR"))
        self.status_toggle.setCheckable(True)
        shown_sb = str(self.app_settings.value("view/statusbar", "true")).lower() != "false"
        self.status_toggle.setChecked(shown_sb)
        self.statusBar().setVisible(shown_sb)
        self.status_toggle.toggled.connect(self._toggle_statusbar)
        self._action(view_menu, tr("VIEW_ALL_TOGGLE"), "F10", self._toggle_all_panels)
        view_menu.addSeparator()
        for title, shortcut, slot in (
            (tr("PLAY_PAUSE"), "Space", self.toggle_playback),
            (tr("STOP"), "Ctrl+Shift+Space", self.stop),
            (tr("PREV_CUT"), "Ctrl+Left", self.timeline.goto_previous_cut),
            (tr("NEXT_CUT"), "Ctrl+Right", self.timeline.goto_next_cut),
            (tr("GO_START"), "Home", self.timeline.goto_start),
            (tr("GO_END"), "End", self.timeline.goto_end),
        ):
            self._action(view_menu, title, shortcut, slot)
        settings_menu = menu.addMenu(tr("MENU_SETTINGS"))
        lang_menu = settings_menu.addMenu(tr("LANGUAGE"))
        lang_group = QActionGroup(self)
        for name in available_languages():
            action = lang_menu.addAction(name)
            action.setCheckable(True)
            action.setChecked(name == current_language())
            lang_group.addAction(action)
            action.triggered.connect(lambda checked=False, n=name: self._switch_language(n))
        duration_menu = settings_menu.addMenu(tr("MENU_DURATION"))
        self._action(duration_menu, tr("FADE_SETTING"), None, self.edit_fade_setting)
        self._action(duration_menu, tr("IMAGE_DURATION_SETTING"), None, self.edit_image_duration)
        self._action(duration_menu, tr("TEXT_DURATION_SETTING"), None, self.edit_text_duration)
        self.notify_action = QAction(tr("NOTIFY_DONE"), self)
        self.notify_action.setCheckable(True)
        self.notify_action.setChecked(self.notify_done)
        self.notify_action.toggled.connect(self._set_notify_done)
        settings_menu.addAction(self.notify_action)
        drop_menu = settings_menu.addMenu(tr("DROP_MODE"))
        self.drop_actions = {}
        drop_group = QActionGroup(self)
        for mode in DROP_MODES:
            action = QAction(tr("DROP_MODE_" + mode.upper()), self)
            action.setCheckable(True)
            action.setChecked(mode == self.timeline.drop_mode)
            action.triggered.connect(lambda _=False, m=mode: self._set_drop_mode(m))
            drop_group.addAction(action)
            drop_menu.addAction(action)
            self.drop_actions[mode] = action
        self._action(settings_menu, tr("SNAP_SETTING"), None, self.edit_snap_setting)
        transition_menu = settings_menu.addMenu(tr("DEFAULT_TRANSITION_EFFECT"))
        self.transition_actions = {}
        group = QActionGroup(self)
        saved_transition = str(self.app_settings.value("transition/default", "dissolve"))
        set_default_transition(saved_transition)
        for kind in TRANSITIONS:
            action = QAction(tr(TRANSITION_LABEL_KEYS[kind]), self)
            action.setCheckable(True)
            action.setChecked(kind == default_transition())
            action.triggered.connect(lambda _=False, k=kind: self._set_default_transition(k))
            group.addAction(action)
            transition_menu.addAction(action)
            self.transition_actions[kind] = action
        self.filters_action = QAction(tr("SHOW_PREVIEW_FILTERS"), self)
        self.filters_action.setCheckable(True)
        self.filters_action.setChecked(self.show_preview_filters)
        self.filters_action.toggled.connect(self._toggle_preview_filters)
        settings_menu.addAction(self.filters_action)
        self.autosave_action = QAction(tr("AUTOSAVE"), self)
        self.autosave_action.setCheckable(True)
        self.autosave_action.setChecked(self.autosave_enabled())
        self.autosave_action.toggled.connect(self._toggle_autosave)
        settings_menu.addAction(self.autosave_action)

        help_menu = menu.addMenu(tr("MENU_HELP"))
        self._action(help_menu, tr("SHORTCUTS"), "F1", self.show_shortcuts)
        self._action(help_menu, tr("SUPPORT"), None, self.support_app)
        help_menu.addSeparator()
        self._action(help_menu, tr("ABOUT"), None, self.show_about)

    def edit_snap_setting(self):
        fps = float(self.project_settings.get("fps", 30.0))
        dialog = SnapSettingsDialog(self.timeline.snap_enabled, self.timeline.snap_overlap,
                                    self.timeline.snap_ms, str(fps_rational(fps)),
                                    int(round(fps / 3.0)), self)
        if dialog.exec() == QDialog.Accepted:
            edges, overlap, value = dialog.values()
            self.timeline.snap_enabled, self.timeline.snap_overlap = edges, overlap
            self._sync_status_info()
            self.timeline.snap_ms = value
            self.app_settings.setValue("snap_ms", value)
            self.app_settings.sync()
            self.statusBar().showMessage(tr("SNAP_SETTING_SAVED").format(value), 3000)

    def edit_fade_setting(self):
        dialog = FadeSettingsDialog(self.timeline.fade_default["in"],
                                    self.timeline.fade_default["out"], self)
        if dialog.exec() == QDialog.Accepted:
            fade_in, fade_out = dialog.values()
            self.set_fade_default("in", fade_in)
            self.set_fade_default("out", fade_out)

    def edit_image_duration(self):
        dialog = ImageDurationDialog(self.timeline.image_duration, self)
        if dialog.exec() == QDialog.Accepted:
            self.timeline.image_duration = dialog.value()
            self.app_settings.setValue("duration/image", self.timeline.image_duration)
            self.app_settings.sync()

    def edit_text_duration(self):
        dialog = ImageDurationDialog(self.timeline.text_duration, self,
                                     "TEXT_DURATION_TITLE", "TEXT_DURATION_LABEL")
        if dialog.exec() == QDialog.Accepted:
            self.timeline.text_duration = dialog.value()
            self.app_settings.setValue("duration/text", self.timeline.text_duration)
            self.app_settings.sync()

    def _set_notify_done(self, on):
        self.notify_done = bool(on)
        self.app_settings.setValue("notify_done", "true" if on else "false")

    def _set_drop_mode(self, mode):
        self.timeline.drop_mode = mode
        self.app_settings.setValue("drop/mode", mode)
        self.app_settings.sync()

    def set_fade_default(self, kind, value):
        """Store the default fade duration (seconds) globally. / Сохранить длительность затухания по умолчанию (сек) глобально."""
        value = min(600.0, max(0.1, float(value)))
        self.timeline.fade_default[kind] = value
        self.app_settings.setValue("fade/" + kind, value)
        self.app_settings.sync()

    def set_snap_ms(self, value):
        """Store the magnet time globally. / Сохранить время магнита глобально."""
        self.timeline.snap_ms = int(value)
        self.app_settings.setValue("snap_ms", int(value))
        self.app_settings.sync()
        self._sync_status_info()

    def _switch_language(self, name):
        self.app_settings.setValue("language", name)
        self.app_settings.sync()
        for act in self.findChildren(QAction):
            if act.isCheckable() and act.text() in available_languages():
                act.setChecked(act.text() == name)
        QMessageBox.information(self, tr("LANGUAGE"), tr("RESTART_NEEDED"))

    def _properties_selected(self):
        if self.timeline.selected:
            self.edit_clip_properties(self.timeline.selected[1])

    def _color_correct_selected(self):
        if self.timeline.selected:
            self.edit_color_correction(self.timeline.selected[1])

    def _remover_selected(self):
        if self.timeline.selected:
            self.edit_object_remover(self.timeline.selected[1])
        else:
            self.statusBar().showMessage(tr("SELECT_CLIP_FIRST"), 3000)

    def edit_green_screen(self, clip_id):
        """Green screen dialog (pick colour, tolerance, softness, spill); applied at render time. / Диалог хромакея; применяется при рендере."""
        _, clip = self.timeline.find_clip(clip_id)
        if clip is None or clip.get("kind") not in ("video", "image"):
            self.statusBar().showMessage(tr("REMOVER_KINDS"), 4000)
            return
        # Background: the project picture as shown now, without this clip. Foreground: the clip picture.
        # Фон: кадр проекта в том виде, как он показан сейчас, без этого клипа. Передний план: картинка клипа.
        try:
            background = self.preview.snapshot(exclude=clip_id)
        except Exception:
            background = None
        layer = self.preview.clip_layer(clip_id)
        if layer is not None:
            sample, rect = layer
        else:
            sample, place = None, clip.get("place") or {}
            rect = (float(place.get("x", 0.0)), float(place.get("y", 0.0)),
                    float(place.get("w", 1.0)), float(place.get("h", 1.0)))
            try:
                if clip.get("kind") == "image":
                    sample = load_image(clip["path"])
                else:
                    sample = extract_frame_cached(clip["path"], float(clip.get("source_in", 0.0)))
                sample = self._turned(clip, sample)
            except Exception:
                sample = None
        project_size = (int(self.project_settings.get("width", 1920)),
                        int(self.project_settings.get("height", 1080)))
        dialog = GreenScreenDialog(sample, rect, background, project_size, clip.get("chroma"), self)
        if dialog.exec() == QDialog.Accepted:
            clip["chroma"] = dialog.result_chroma()
            self.timeline.commit_action()
            self.refresh_preview_hard()
            self.statusBar().showMessage(tr("GREENSCREEN_SAVED"), 4000)

    def _turned(self, clip, image):
        """The picture turned by the clip orientation (0/90/180/270), as crop, filters and the preview see it.
        Картинка, повёрнутая по ориентации клипа (0/90/180/270), как её видят обрезка, фильтры и предпросмотр."""
        turn = place_turn(clip.get("place"))
        if not turn or image is None or image.isNull():
            return image
        return image.transformed(QTransform().rotate(turn))

    def _filter_sample(self, clip):
        """Frame of the clip at its start for the filter windows. / Кадр клипа в его начале для окон фильтров."""
        try:
            if clip.get("kind") == "image":
                return self._turned(clip, load_image(clip["path"]))
            return self._turned(clip, extract_frame_cached(clip["path"], float(clip.get("source_in", 0.0))))
        except Exception:
            return None

    def edit_filter(self, clip_id, kind):
        """Sharpen / noise reduction window with a live preview; applied at render time. / Окно резкости / шумоподавления с предпросмотром; применяется при рендере."""
        _, clip = self.timeline.find_clip(clip_id)
        if clip is None or clip.get("kind") not in ("video", "image"):
            self.statusBar().showMessage(tr("REMOVER_KINDS"), 4000)
            return
        dialog = FilterDialog(kind, self._filter_sample(clip), clip.get(kind), self)
        if dialog.exec() != QDialog.Accepted:
            return
        if dialog.removed:
            clip.pop(kind, None)
        else:
            clip[kind] = dialog.result_values()
        self.timeline.commit_action()
        self.invalidate_preview()
        self.statusBar().showMessage(tr({"sharpen": "SHARPEN_SAVED", "oldfilm": "OLDFILM_SAVED"}.get(
            kind, "DENOISE_SAVED")), 4000)

    def edit_stabilize(self, clip_id):
        """Stabilisation window (algorithm + settings); applied at render time. / Окно стабилизации (алгоритм + настройки); применяется при рендере."""
        _, clip = self.timeline.find_clip(clip_id)
        if clip is None or clip.get("kind") != "video":
            self.statusBar().showMessage(tr("STAB_KINDS"), 4000)
            return
        dialog = StabilizeDialog(clip.get("stabilize"), self)
        if dialog.exec() != QDialog.Accepted:
            return
        if dialog.removed:
            clip.pop("stabilize", None)
        else:
            clip["stabilize"] = dialog.result_values()
        self.timeline.commit_action()
        self.invalidate_preview()
        self.statusBar().showMessage(tr("STAB_SAVED"), 4000)

    def edit_object_remover(self, clip_id):
        """Object remover window; the effect is applied at render time only. / Окно удаления объектов; эффект применяется только при рендере."""
        _, clip = self.timeline.find_clip(clip_id)
        if clip is None or clip.get("kind") not in ("video", "image"):
            self.statusBar().showMessage(tr("REMOVER_KINDS"), 4000)
            return
        sample = None
        try:
            if clip.get("kind") == "image":
                sample = load_image(clip["path"])
            else:
                sample = extract_frame_cached(clip["path"], float(clip.get("source_in", 0.0)))
            sample = self._turned(clip, sample)
        except Exception:
            sample = None
        dialog = ObjectRemoverDialog(sample, clip.get("removers", []), self)
        if dialog.exec() == QDialog.Accepted:
            items = dialog.result_items()
            if items:
                clip["removers"] = items
            else:
                clip.pop("removers", None)
            self.timeline.commit_action()
            self.statusBar().showMessage(tr("REMOVER_SAVED"), 4000)

    def show_shortcuts(self):
        rows = [
            (tr("MENU_FILE"), [("Ctrl+N / O / S", tr("NEW") + " / " + tr("OPEN") + " / " + tr("SAVE")),
                                   ("Ctrl+Shift+S", tr("SAVE_AS")),
                                   ("Ctrl+Q", tr("EXIT")),
                                   ("Ctrl+R", tr("RENDER")),
                                   ("Ctrl+Alt+R", tr("RENDER_RANGE")),
                                   ("Ctrl+G", tr("EXPORT_GIF"))]),
            (tr("MENU_VIEW"), [("Space", tr("PLAY_PAUSE")),
                                   ("Ctrl+Shift+Space", tr("STOP")),
                                   ("Ctrl+Left / Ctrl+Right", tr("PREV_CUT") + " / " + tr("NEXT_CUT")),
                                   ("Home / End", tr("GO_START") + " / " + tr("GO_END")),
                                   ("F10", tr("VIEW_ALL_TOGGLE")),
                                   ("Left / Right", tr("FRAME_STEP")),
                                   ("Shift+Left / Shift+Right", tr("SECOND_STEP"))]),
            (tr("MENU_EDIT"), [("Shift + drag", tr("RANGE_SELECT")),
                                   ("Shift + click", tr("RANGE_FROM_PLAYHEAD")),
                                   ("Esc", tr("CLEAR_RANGE")),
                                   ("Ctrl+click / Ctrl+drag", tr("MULTI_SELECT")),
                                   ("Ctrl+A", tr("SELECT_ALL")),
                                   ("Ctrl+C / Ctrl+V", tr("COPY") + " / " + tr("PASTE")),
                                   ("S / Delete", tr("SPLIT") + " / " + tr("DELETE")),
                                   ("Ctrl+Z / Ctrl+Shift+Z", tr("UNDO") + " / " + tr("REDO")),
                                   ("U / G", tr("UNLINK") + " / " + tr("LINK")),
                                   ("N", tr("MAGNET_TOGGLE")),
                                   ("Ctrl+Up / Ctrl+Down", tr("TRACK_UP") + " / " + tr("TRACK_DOWN")),
                                   ("T", tr("ADD_OR_EDIT_TEXT")),
                                   ("Ctrl+P / Ctrl+B / Ctrl+Shift+R", tr("CROP") + " / " + tr("COLOR_CC") + " / " + tr("REMOVER_EDIT")),
                                   ("Ctrl+E / Enter", tr("CLIP_PROPERTIES") + " / " + tr("EDITOR_WORD"))]),
        ]
        style = ("<style>body{font-family:'Segoe UI';font-size:9pt;color:#dce1e9;}"
                 ".sec{font-weight:bold;margin-top:10px;color:#7fd4ff;}"
                 ".key{font-family:'Consolas',monospace;font-size:9pt;color:#e0e5ed;}"
                 "table{border-collapse:collapse;}"
                 "td{padding:1px 10px 1px 0;vertical-align:top;}</style>")

        def block(sections):
            html = [style]
            for section, items in sections:
                html.append("<div class='sec'>{}</div><table>".format(section))
                for key, desc in items:
                    html.append("<tr><td class='key'>{}</td><td>{}</td></tr>".format(key, desc))
                html.append("</table>")
            return "".join(html)

        by_title = dict(rows)
        left = [(tr("MENU_FILE"), by_title[tr("MENU_FILE")]),
                (tr("MENU_EDIT"), by_title[tr("MENU_EDIT")])]
        right = [(tr("MENU_VIEW"), by_title[tr("MENU_VIEW")])]
        dialog = QDialog(self)
        dialog.setWindowTitle(tr("SHORTCUTS"))
        layout = QHBoxLayout(dialog)
        for sections in (left, right):
            label = QLabel(block(sections))
            label.setTextFormat(Qt.RichText)
            label.setAlignment(Qt.AlignTop | Qt.AlignLeft)
            layout.addWidget(label, 1)
        dialog.exec()

    def support_app(self):
        QMessageBox.information(self, tr("SUPPORT"), tr("SUPPORT_THANKS"))
        QDesktopServices.openUrl(QUrl(SUPPORT_URL))

    def show_about(self):
        app = QApplication.instance()
        version = (app.applicationVersion() if app else "") or "1.0"
        url = (app.property("github_url") if app else None) or GITHUB_URL
        box = QMessageBox(self)
        box.setWindowTitle(tr("ABOUT_TITLE"))
        box.setTextFormat(Qt.RichText)
        box.setTextInteractionFlags(Qt.TextBrowserInteraction)
        updated = (app.property("app_date") if app else None) or ""

        def link(address, label):
            return "<a href=\"{}\" style=\"color:#6e9bc8\">{}</a>".format(address, label)

        box.setText(
            "<b>SimpleCut {}</b><br>{} {}<br>GitHub: "
            "<a href=\"{}\" style=\"color:#6e9bc8\">{}</a>".format(
                version, tr("ABOUT_LAST_UPDATE"), updated, url, url)
            + "<br><br>" + tr("ABOUT_BASED_ON").format(
                link("https://ffmpeg.org", "FFmpeg"),
                link("https://doc.qt.io/qtforpython-6/", "PySide6"))
            + "<br>" + tr("ABOUT_ICONS").format(
                link("https://iconsforfree.com", "Icons for Free")))
        box.setStandardButtons(QMessageBox.Ok)
        box.exec()

    def _toggle_media_panel(self, visible):
        self.media_panel.setVisible(bool(visible))
        self.app_settings.setValue("view/media_panel", "true" if visible else "false")
        self.app_settings.sync()

    def _toggle_timeline_panel(self, visible):
        self.timeline_panel.setVisible(bool(visible))
        self.app_settings.setValue("view/timeline", "true" if visible else "false")
        self.app_settings.sync()

    def _toggle_preview_filters(self, enabled):
        """Show green screen as 75 % transparent and mark object removal in the preview. / Показывать хромакей с прозрачностью 25 % и отмечать удаление объектов в предпросмотре."""
        self.show_preview_filters = bool(enabled)
        self.app_settings.setValue("view/preview_filters", "true" if enabled else "false")
        self.app_settings.sync()
        self.invalidate_preview()

    def _filter_alpha(self, clip):
        """Preview opacity factor of a green screen clip: 25 % opacity (75 % transparent); completely
        transparent when the filters are not shown in the preview.
        Коэффициент непрозрачности клипа с хромакеем: 25 % (прозрачность 75 %); полностью
        прозрачен, если фильтры в предпросмотре не показываются."""
        if not clip.get("chroma"):
            return 1.0
        return 0.25 if self.show_preview_filters else 0.0

    def _remover_marks(self, clip, rect, crop):
        """Squares (fractions of the project frame) for the object-remover regions of a clip. / Квадраты (доли кадра проекта) для областей удаления объектов клипа."""
        if not self.show_preview_filters:
            return []
        left, top, right, bottom = crop
        span_x, span_y = max(1e-6, 1.0 - left - right), max(1e-6, 1.0 - top - bottom)
        marks = []
        for item in clip_removers(clip):
            u0, v0 = (item["x"] - left) / span_x, (item["y"] - top) / span_y
            u1, v1 = (item["x"] + item["w"] - left) / span_x, (item["y"] + item["h"] - top) / span_y
            u0, v0, u1, v1 = (max(0.0, min(1.0, v)) for v in (u0, v0, u1, v1))
            if u1 - u0 > 1e-4 and v1 - v0 > 1e-4:
                marks.append((rect[0] + u0 * rect[2], rect[1] + v0 * rect[3],
                              (u1 - u0) * rect[2], (v1 - v0) * rect[3]))
        return marks

    def _update_effects_label(self, seconds):
        """"Effects: ..., Filter: ..." for the clips under the playhead. / «Эффекты: ..., Фильтры: ...» для клипов под курсором."""
        effects, filters = [], []
        frame = self._preview_frame()
        for track in self.timeline.tracks:
            if track.get("type") != "video" or not track.get("visible", True):
                continue
            for clip in track.get("clips", []):
                start, _, end = clip_geometry(clip)
                if not (start - frame * 0.25 <= seconds < end - frame * 0.25):
                    continue
                for key, label in self.timeline.applied_effects(clip):
                    if key not in ("removers", "chroma", "sharpen", "denoise", "stabilize", "oldfilm") \
                            and label not in effects:
                        effects.append(label)
                extra = []
                if color_correction_active(clip_color_correction(clip)):
                    extra.append(tr("COLOR_CC").rstrip("."))
                if clip.get("removers"):
                    extra.append(tr("REMOVER_SHORT"))
                if clip.get("chroma"):
                    extra.append(tr("GREENSCREEN"))
                extra.extend(tr(label) for key, label in FILTER_EFFECTS if clip.get(key))
                filters.extend(x for x in extra if x not in filters)
        # A part is shown only if something is applied. / Часть показывается, только если что-то применено.
        parts = []
        if effects:
            parts.append(tr("STATUS_EFFECTS").format(" + ".join(effects)))
        if filters:
            parts.append(tr("STATUS_FILTERS").format(" + ".join(filters)))
        self.effects_label.setText(", ".join(parts))

    def _toggle_statusbar(self, visible):
        self.statusBar().setVisible(bool(visible))
        self.app_settings.setValue("view/statusbar", "true" if visible else "false")
        self.app_settings.sync()

    def _toggle_all_panels(self, *_):
        """One shortcut hides or shows media files, timeline and status bar together. / Одна комбинация скрывает или показывает медиафайлы, таймлайн и строку состояния."""
        toggles = (self.media_toggle, self.timeline_toggle, self.status_toggle)
        target = not any(t.isChecked() for t in toggles)
        for toggle in toggles:
            toggle.setChecked(target)

    def toggle_magnet(self):
        tl = self.timeline
        on = not (tl.snap_enabled or tl.snap_overlap)
        tl.snap_enabled = tl.snap_overlap = on
        self.statusBar().showMessage(
            "{}: {}".format(tr("MAGNET"), tr("ON") if on else tr("OFF")), 2000)
        self.timeline.update()
        self._sync_status_info()

    def _sync_history_buttons(self):
        self.undo_button.setEnabled(self.timeline.can_undo())
        self.redo_button.setEnabled(self.timeline.can_redo())

    def _project_dir(self):
        return os.path.dirname(os.path.abspath(self.project_path)) \
            if self.project_path else None

    def open_media(self):
        patterns = ("*.mp4 *.mkv *.avi *.mov *.wmv *.webm *.m4v *.mp3 *.wav *.aac "
                    "*.flac *.ogg *.m4a *.wma *.jpg *.jpeg *.png *.bmp *.webp *.gif")
        filters = "{} ({});;{} (*.*)".format(tr("MEDIA_FILTER"), patterns, tr("ALL_FILES"))
        paths, _ = QFileDialog.getOpenFileNames(self, tr("ADD_MEDIA_TITLE"), "", filters)
        for path in paths:
            self.add_media_to_library(path)

    def add_media_to_library(self, path):
        path = os.path.abspath(path)
        if path in self.media_files or not os.path.isfile(path):
            return
        self.media_files.append(path)
        item = QListWidgetItem(os.path.basename(path))
        item.setData(Qt.UserRole, path)
        item.setToolTip(path)
        self.media_list.addItem(item)
        self.media_list.request_thumb(path)

    def _save_media_view(self, mode):
        self.app_settings.setValue("media/view", mode)
        self.app_settings.sync()

    def prune_missing_media(self):
        """There must be no files in the media list that no longer exist on disk. / Файлов, которых больше нет на диске, в списке медиа быть не должно."""
        gone = [p for p in self.media_files if not os.path.isfile(p)]
        if gone:
            for path in gone:
                self.media_files.remove(path)
            for row in reversed(range(self.media_list.count())):
                if self.media_list.item(row).data(Qt.UserRole) in gone:
                    self.media_list.takeItem(row)

    def event(self, event):
        kind = event.type()
        if kind == QEvent.WindowActivate:
            stop_flash(self)
            self.prune_missing_media()
        elif kind in (QEvent.WindowStateChange, QEvent.MouseButtonPress):
            stop_flash(self)
        return super().event(event)

    def _media_order_changed(self, paths):
        self.media_files = list(paths)

    def add_dropped_files(self, paths):
        """Files dropped from the file explorer onto the media list or onto a track. / Файлы, брошенные из проводника на список медиа или на дорожку."""
        for path in paths:
            self.add_media_to_library(path)

    # Fallback drop handling: fires when files are dropped outside the list
    # and the tracks (e.g. onto the preview window).
    # Запасной приём перетаскивания: срабатывает, если файлы брошены мимо
    # списка и дорожек (например, на окно предпросмотра).
    def dragEnterEvent(self, event):
        if event.mimeData().hasUrls():
            event.setDropAction(Qt.CopyAction)
            event.accept()
        else:
            event.ignore()

    def dragMoveEvent(self, event):
        self.dragEnterEvent(event)

    def dropEvent(self, event):
        paths = [u.toLocalFile() for u in event.mimeData().urls() if u.isLocalFile()]
        paths = [p for p in paths if os.path.isfile(p)]
        if not paths:
            event.ignore()
            return
        event.setDropAction(Qt.CopyAction)
        event.accept()
        self.add_dropped_files(paths)

    def remove_media_from_library(self, paths):
        """Removes files from the media list. Clips on the timeline and files on disk are left untouched. / Убирает файлы из списка медиа. Клипы на таймлайне и файлы на диске не трогаем."""
        for path in paths:
            if path in self.media_files:
                self.media_files.remove(path)
            for row in range(self.media_list.count()):
                if self.media_list.item(row).data(Qt.UserRole) == path:
                    self.media_list.takeItem(row)
                    break
        self.statusBar().showMessage(tr("MEDIA_REMOVED").format(len(paths)), 3000)

    def add_selected_media(self, item):
        path = item.data(Qt.UserRole)
        if path:
            self.timeline.add_media(path)

    def rename_track_dialog(self, track_index):
        if not (0 <= track_index < len(self.timeline.tracks)):
            return
        track = self.timeline.tracks[track_index]
        name, accepted = QInputDialog.getText(self, tr("RENAME_TRACK_TITLE"), tr("NAME_LABEL"),
                                              text=track.get("name", tr("TRACK_FALLBACK_NAME")))
        if accepted:
            self.timeline.active_track = track_index
            self.timeline.rename_active_track(name)

    # --- text, cropping, color, properties ------------------------------
    # --- текст, кадрирование, цвет, свойства ------------------------------

    def text_action(self):
        _, clip = self.timeline.selected_clip()
        if clip is not None and clip.get("kind") == "text":
            self.edit_text_clip(clip["id"])
        else:
            self.add_text_at()

    def add_text_at(self, track_index=None, start=None):
        target = self.timeline.resolve_track("video", track_index)
        clip = {"id": str(uuid.uuid4()), "path": "", "name": tr("TEXT_WORD"),
                "start": float(self.timeline.playhead if start is None else start),
                "duration": self.timeline.text_duration, "source_in": 0.0,
                "source_duration": 86400.0, "kind": "text",
                "link_id": str(uuid.uuid4()), "linked": False, "level": 1.0,
                "place": default_place("text")}
        clip.update(default_text())
        clip.update(self._last_text_position())
        self.timeline.begin_action()
        self.timeline.tracks[target]["clips"].append(clip)
        self.timeline.selected = (target, clip["id"])
        self.timeline.selected_ids = {clip["id"]}
        self.timeline.content_changed.emit()
        self.edit_text_clip(clip["id"], commit=False)
        self.timeline.end_action()

    def add_text(self):
        self.add_text_at()

    TEXT_POSITION_KEYS = ("placement", "x", "y", "w", "h", "align", "snap_grid")

    def _last_text_position(self):
        """Position chosen for the previous new text (kept between sessions). / Позиция предыдущего нового текста (хранится между запусками)."""
        try:
            data = json.loads(str(self.app_settings.value("text/position", "") or "{}"))
        except (TypeError, ValueError):
            return {}
        return {k: data[k] for k in self.TEXT_POSITION_KEYS if k in data}

    def _save_text_position(self, clip):
        data = {k: clip[k] for k in self.TEXT_POSITION_KEYS if k in clip}
        self.app_settings.setValue("text/position", json.dumps(data))
        self.app_settings.sync()

    def edit_text_clip(self, clip_id, commit=True):
        _, clip = self.timeline.find_clip(clip_id)
        if clip is None or clip.get("kind") != "text":
            self.statusBar().showMessage(tr("NOT_TEXT_CLIP"), 2500)
            return
        context = None
        try:
            context = self.compose_context_frame(clip_id, float(clip.get("start", 0.0)))
            if context is not None and context.isNull():
                context = None
        except Exception:
            context = None
        try:
            dialog = TextDialog(clip, self, context=context,
                                project_size=(self.project_settings["width"],
                                              self.project_settings["height"]))
        except Exception:
            QMessageBox.critical(self, tr("TEXT_EDITOR_ERROR"), traceback.format_exc())
            return
        if dialog.exec() == QDialog.Accepted:
            clip.update(dialog.result_text())
            clip["name"] = (clip.get("text") or tr("TEXT_WORD")).split("\n")[0][:24]
            self._text_cache.pop(clip_id, None)
            if not commit:
                self._save_text_position(clip)
            if commit:
                self.timeline.commit_action()
            self.timeline.content_changed.emit()
            self.timeline.update()
            self.preview.update()

    def edit_selected_clip(self):
        _, clip = self.timeline.selected_clip()
        if clip is None:
            return
        if clip.get("kind") == "text":
            self.edit_text_clip(clip["id"])
        elif clip.get("kind") in ("video", "image"):
            self.edit_pan_crop()
        else:
            self.edit_clip_properties(clip["id"])

    def edit_pan_crop(self):
        _, clip = self.timeline.selected_clip()
        if clip is None:
            QMessageBox.information(self, tr("CROP"), tr("SELECT_CLIP_FIRST"))
            return
        kind = clip.get("kind")
        if kind not in ("video", "image", "text"):
            QMessageBox.information(self, tr("CROP"),
                                    tr("CROP_KINDS"))
            return
        width = self.project_settings["width"]
        height = self.project_settings["height"]
        ratio = width / float(height)
        context = None
        try:
            context = self.compose_context_frame(clip.get("id"), float(clip.get("start", 0.0)))
            if context is not None and context.isNull():
                context = None
        except Exception:
            context = None
        if kind == "text":
            image = text_image(clip, width, height)
        elif kind == "image":
            image = load_image(clip["path"])
        else:
            image = extract_frame_cached(clip["path"], float(clip.get("source_in", 0.0)))
        src_w, src_h = (image.width(), image.height()) if not image.isNull() else (width, height)
        place = clip_place(clip, src_w, src_h, width, height)
        fallback = default_place(kind, src_w, src_h, width, height)
        dialog = PlacementDialog(image, place, ratio, self, context=context,
                                 default=fallback, project_size=(width, height))
        if dialog.exec() == QDialog.Accepted:
            result = dialog.result_place()
            # Several selected fragments receive the same cropping.
            # Несколько выделенных фрагментов получают одно и то же кадрирование.
            targets = [c for _, c in self.timeline.selected_clips()
                       if c.get("kind") in ("video", "image", "text")]
            if not any(c["id"] == clip["id"] for c in targets):
                targets.append(clip)
            for target in targets:
                target["place"] = json.loads(json.dumps(result))
                self._text_cache.pop(target.get("id"), None)
            self.timeline.commit_action()
            self.timeline.content_changed.emit()
            self.invalidate_preview()
            if len(targets) > 1:
                self.statusBar().showMessage(tr("CROP_APPLIED").format(len(targets)), 3000)

    def _cc_sample(self, clip):
        try:
            if clip.get("kind") == "image":
                sample = load_image(clip["path"])
            else:
                local = max(0.0, min(self.timeline.playhead - float(clip.get("start", 0.0)),
                                     float(clip.get("duration", 1.0)) * 0.5))
                sample = extract_frame_cached(
                    clip["path"], float(clip.get("source_in", 0.0)) + loop_local_time(clip, local))
            sample = self._turned(clip, sample)
            if sample is not None and not sample.isNull() and sample.width() > 1280:
                sample = sample.scaledToWidth(1280, Qt.SmoothTransformation)
            return sample
        except Exception:
            return None

    def edit_color_correction(self, clip_id):
        """Color correction is viewed only in this window; the preview runs without it. / Коррекция смотрим только в этом окне; превью крутится без неё."""
        _, clip = self.timeline.find_clip(clip_id)
        if clip is None or clip.get("kind") not in ("video", "image"):
            return
        dialog = ColorCorrectionDialog(clip_color_correction(clip), self,
                                       sample=self._cc_sample(clip))
        if dialog.exec() == QDialog.Accepted:
            clip["color_correction"] = dialog.result_cc()
            self.timeline.commit_action()
            self.statusBar().showMessage(
                tr("CC_SAVED"), 4000)

    def edit_clip_properties(self, clip_id):
        _, clip = self.timeline.find_clip(clip_id)
        if clip is None:
            return
        sound = self._sound_clips(clip)
        dialog = ClipPropertiesDialog(clip, self, project_dir=self._project_dir(),
                                      mono=(any(c.get("mono") for c in sound) if sound else None))
        if dialog.exec() != QDialog.Accepted:
            return
        old_path = clip.get("path", "")
        changed = dialog.apply_to(clip)
        mono = dialog.mono_checked()
        if mono is not None:
            for target in sound:
                if mono:
                    target["mono"] = True
                else:
                    target.pop("mono", None)
        if clip.get("kind") in ("video", "image") and dialog.turn() != dialog.old_turn:
            self._set_clip_turn(clip, dialog.turn() - dialog.old_turn)
        if changed and clip.get("kind") != "text" and os.path.isfile(clip.get("path", "")):
            new_path = clip["path"]
            # The old file was missing: the file was only moved, so all clips that use the same
            # old path are re-pointed and keep their placement and cut points.
            # Старый файл не найден: файл просто перенесён, поэтому все клипы с тем же старым
            # путём переключаются на новый, сохраняя положение и точки обрезки.
            relocated = bool(old_path) and not os.path.isfile(old_path)
            if relocated:
                self._relocate_clips(old_path, new_path)
            else:
                if clip.get("kind") == "image":
                    clip["source_duration"] = 86400.0
                    clip["source_in"] = 0.0
                else:
                    probe = get_duration(new_path)
                    clip["source_duration"] = probe if probe else clip["source_in"] + clip["duration"]
                clip["name"] = os.path.basename(new_path)
                size = get_display_size(new_path)
                clip["place"] = default_place(clip["kind"], size[0], size[1],
                                              self.project_settings["width"],
                                              self.project_settings["height"])
            self.add_media_to_library(new_path)
        self._text_cache.pop(clip_id, None)
        self.timeline.commit_action()
        self.timeline.content_changed.emit()
        self.timeline.sync_scrollbar()
        self.invalidate_preview()

    def _sound_clips(self, clip):
        """The clip itself if it is audio, plus the linked audio clips of a video clip (its sound).
        Сам клип, если это аудио, и связанные аудиоклипы видеоклипа (его звук)."""
        if clip.get("kind") == "audio":
            return [clip]
        if clip.get("kind") != "video":
            return []
        from core.model import link_group
        return [c for _, c in link_group(self.timeline.tracks, clip, only_linked=True)
                if c.get("kind") == "audio"]

    def _set_clip_turn(self, clip, delta):
        """Turn the clip picture by delta degrees; the frame and the crop margins turn with it.
        Повернуть картинку клипа на delta градусов; рамка и поля обрезки поворачиваются вместе с ней."""
        width, height = self.project_settings["width"], self.project_settings["height"]
        size = (0, 0)
        if os.path.isfile(clip.get("path", "")):
            size = get_display_size(clip["path"])
        place = clip_place(clip, size[0], size[1], width, height)
        # Turning in the properties fills the whole canvas, aspect ratio kept.
        # Поворот в свойствах заполняет весь кадр проекта с сохранением пропорций.
        clip["place"] = fit_place_to_canvas(turn_place(place, delta, width, height))

    def _relocate_clips(self, old_path, new_path):
        """Point every clip that used old_path to new_path. / Переключить все клипы со старого пути на новый."""
        old_base, new_base = os.path.basename(old_path), os.path.basename(new_path)
        probe = None
        for track in self.timeline.tracks:
            for other in track.get("clips", []):
                if other.get("path") != old_path:
                    continue
                other["path"] = new_path
                if other.get("name") in (old_base, old_base + " ♪"):
                    other["name"] = new_base + (" ♪" if other.get("kind") == "audio" else "")
                if other.get("kind") == "image":
                    continue
                if probe is None:
                    probe = get_duration(new_path)
                other["source_duration"] = probe if probe else (
                    float(other.get("source_in", 0.0)) + float(other.get("duration", 0.0)))
        self.media_files = [new_path if p == old_path else p for p in self.media_files]
        for row in range(self.media_list.count()):
            item = self.media_list.item(row)
            if item.data(Qt.UserRole) == old_path:
                item.setData(Qt.UserRole, new_path)
                item.setText(new_base)
                item.setToolTip(new_path)
                self.media_list.request_thumb(new_path)

    # --- background frame and layers (no color correction) --------------------------
    # --- фоновый кадр и слои (без цветокоррекции) --------------------------

    def compose_context_frame(self, exclude_id, seconds):
        width = self.project_settings["width"]
        height = self.project_settings["height"]
        image = QImage(width, height, QImage.Format_RGBA8888)
        image.fill(QColor("#000000"))
        painter = QPainter(image)
        painter.setRenderHint(QPainter.SmoothPixmapTransform)
        tracks = self.timeline.tracks
        for index in reversed(range(len(tracks))):
            track = tracks[index]
            if track.get("type") != "video" or not track.get("visible", True):
                continue
            track_alpha = max(0.0, min(1.0, float(track.get("opacity", 1.0))))
            for clip in track.get("clips", []):
                if clip.get("id") == exclude_id or clip_missing(clip):
                    continue
                start, duration, end = clip_geometry(clip)
                if not (start <= seconds < end):
                    continue
                kind = clip.get("kind")
                if kind == "text":
                    layer = self._text_layer_image(clip, seconds - start)
                elif kind == "image":
                    layer = load_image(clip["path"])
                else:
                    layer = extract_frame_cached(
                        clip["path"], float(clip.get("source_in", 0.0))
                        + loop_local_time(clip, seconds - start))
                if layer is None or layer.isNull():
                    continue
                layer = apply_source_crop(self._turned(clip, layer), clip.get("place"))
                v_in, v_out = clip_video_fades(track, clip)
                alpha = (fade_gain(seconds - start, duration, v_in, v_out)
                         * clip_level(clip) * track_alpha)
                if alpha <= 0.002:
                    continue
                place = clip_place(clip, layer.width(), layer.height(), width, height)
                painter.setOpacity(alpha)
                painter.drawImage(QRectF(place["x"] * width, place["y"] * height,
                                         place["w"] * width, place["h"] * height), layer)
        painter.end()
        return image

    def _text_layer_image(self, clip, local=None):
        """Text picture of the clip; local = seconds since the clip start (for text animations).
        Картинка текста клипа; local — секунды от начала клипа (для анимации текста)."""
        width = self.project_settings["width"]
        height = self.project_settings["height"]
        kind, anim_len = text_anim(clip)
        moment = None
        if kind and local is not None and local < anim_len:
            # Only while the animation plays: one picture per preview frame.
            # Только пока играет анимация: одна картинка на кадр предпросмотра.
            step = 1.0 / 30.0
            moment = round(max(0.0, local) / step) * step
        keys = ("text",) + tuple(TEXT_STYLE_KEYS) + ("place",)
        signature = json.dumps({k: clip.get(k) for k in keys},
                               sort_keys=True, ensure_ascii=False) + "|{}x{}|{}".format(
                                   width, height, moment)
        cached = self._text_cache.get(clip.get("id"))
        if cached and cached[0] == signature:
            return cached[1]
        image = text_image(clip, width, height, moment)
        self._text_cache[clip["id"]] = (signature, image)
        return image

    def _missing_image(self, clip):
        width = self.project_settings["width"]
        height = self.project_settings["height"]
        key = (clip.get("name", ""), width, height)
        cached = self._missing_cache.get(key)
        if cached is not None:
            return cached
        image = QImage(width, height, QImage.Format_RGBA8888)
        image.fill(QColor("#2a1416"))
        painter = QPainter(image)
        painter.setPen(QColor("#ff9a9a"))
        painter.setFont(QFont("Segoe UI", max(18, height // 22), QFont.Bold))
        painter.drawText(QRectF(0, height * 0.34, width, height * 0.16),
                         Qt.AlignCenter, tr("FILE_NOT_FOUND"))
        painter.setPen(QColor("#e0c4c4"))
        painter.setFont(QFont("Segoe UI", max(12, height // 40)))
        painter.drawText(QRectF(width * 0.06, height * 0.52, width * 0.88, height * 0.2),
                         Qt.AlignCenter | Qt.TextWordWrap,
                         ("{}\n" + tr("RELINK_PREVIEW_HINT")).format(clip.get("name", "")))
        painter.end()
        self._missing_cache[key] = image
        return image

    def _clip_crop_tuple(self, clip):
        place = clip.get("place") or {}
        if not crop_active(place):
            return NO_CROP
        return tuple(norm_crop(place))

    def _clip_rect_tuple(self, clip, image=None):
        width = self.project_settings["width"]
        height = self.project_settings["height"]
        src_w = src_h = 0
        if image is not None and not image.isNull():
            src_w, src_h = image.width(), image.height()
        place = clip_place(clip, src_w, src_h, width, height)
        return (place["x"], place["y"], place["w"], place["h"])

    def _motion_tuple(self, clip, seconds):
        """Rotation + "Wackeln"/"Welle" for the preview (formulas as in the render). / Поворот + «Wackeln»/«Welle» для предпросмотра (формулы как в рендере)."""
        place = clip.get("place") or {}
        try:
            rotation = float(place.get("rotate", 0.0) or 0.0)
        except (TypeError, ValueError):
            rotation = 0.0
        motion = clip_motion(clip)
        if motion is None and abs(rotation) < 0.01:
            return None
        width = self.project_settings["width"]
        height = self.project_settings["height"]
        rect = self._clip_rect_tuple(clip)
        angle, dx, dy = motion_at(motion, max(0.0, seconds - float(clip.get("start", 0.0))))
        scale = motion_scale(motion, rect[2] * width, rect[3] * height)
        return (rotation + angle, dx, dy, scale)

    def _overlay_layers(self, track, seconds, visible):
        layers = []
        if not visible:
            return layers
        frame = self._preview_frame()
        for clip in track.get("clips", []):
            kind = clip.get("kind")
            if kind not in ("text", "image") and not clip_missing(clip):
                continue
            start, duration, end = clip_geometry(clip)
            eps = frame * 0.25
            if not (start - eps <= seconds < end - eps):
                continue
            v_in, v_out = clip_video_fades(track, clip)
            local = min(max(0.0, seconds - start), duration)
            opacity = fade_gain(local, duration, v_in, v_out) * clip_level(clip)
            if clip_missing(clip):
                image = self._missing_image(clip)
                rect = FULL_RECT
            elif kind == "text":
                image = apply_source_crop(self._text_layer_image(clip, local), clip.get("place"))
                rect = self._clip_rect_tuple(clip, image)
            else:
                image = apply_source_crop(self._turned(clip, load_image(clip["path"])),
                                          clip.get("place"))
                rect = self._clip_rect_tuple(clip, image)
            self.preview.set_motion(clip["id"], self._motion_tuple(clip, seconds))
            if kind == "image":
                self._marks.extend(self._remover_marks(clip, rect, self._clip_crop_tuple(clip)))
            layers.append({"clip": clip, "image": image, "z": start,
                           "opacity": opacity * self._filter_alpha(clip), "rect": rect,
                           "background": (clip.get("background_color", "#000000")
                                          if clip.get("fill_background", False) else None)})
        layers.sort(key=lambda item: item["z"])
        return layers

    def refresh_preview_hard(self):
        """Refresh the preview now and once more right after: the paused player is asked for a fresh frame, so a
        changed filter (green screen) is visible at once without moving the playhead.
        Обновить предпросмотр сейчас и ещё раз сразу после: у плеера на паузе запрашивается свежий кадр,
        и изменённый фильтр (хромакей) виден сразу, без перемещения указателя."""
        self.invalidate_preview()
        QTimer.singleShot(0, lambda: self._update_live_preview(self.timeline.playhead, False, True))
        QTimer.singleShot(150, lambda: self._update_live_preview(self.timeline.playhead, False, True))

    def invalidate_preview(self):
        self.duration_label.setText("/ " + self._format_time(self._project_duration()))
        if self.preview_is_playing:
            self.preview_start_time = self.timeline.playhead
            self.preview_clock.restart()
        self._update_live_preview(self.timeline.playhead, self.preview_is_playing, False)
        self._sync_transport()
        self._sync_status_info()

    def _create_media_state(self, track_id, slot, with_video=True):
        output = QAudioOutput(self)
        player = QMediaPlayer(self)
        player.setAudioOutput(output)
        if with_video:
            output.setVolume(0.0)
        state = {"player": player, "output": output, "sink": None, "clip_id": None,
                 "source_path": None, "target_ms": 0, "pending_seek": False,
                 "want_play": False, "track_id": track_id, "slot": slot,
                 "assigned": None, "alpha": 1.0, "z": 0.0}
        if with_video:
            self._bind_sink(state, None)
        player.mediaStatusChanged.connect(
            lambda status, pl=player, st=state: self._apply_pending_position(pl, st, status))
        player.seekableChanged.connect(
            lambda seekable, pl=player, st=state:
            self._apply_pending_position(pl, st, pl.mediaStatus()) if seekable else None)
        return state

    def _dispose_state(self, state):
        sink = state.get("sink")
        if sink is not None:
            try:
                sink.videoFrameChanged.disconnect()
            except (RuntimeError, TypeError):
                pass
            sink.deleteLater()
            state["sink"] = None
        state["player"].stop()
        state["player"].deleteLater()
        state["output"].deleteLater()

    def _apply_pending_position(self, player, state, status=None):
        if not MULTIMEDIA_AVAILABLE or not state.get("pending_seek"):
            return
        loaded = (QMediaPlayer.MediaStatus.LoadedMedia, QMediaPlayer.MediaStatus.BufferedMedia)
        if status is not None and status not in loaded:
            return
        if not player.isSeekable():
            return
        player.setPosition(int(state.get("target_ms", 0)))
        state["pending_seek"] = False
        if state.get("want_play"):
            player.play()

    def _preview_clips(self, track, seconds, preload=2.5):
        live, upcoming = [], []
        frame = self._preview_frame()
        for clip in track.get("clips", []):
            if clip.get("kind") in ("text", "image"):
                continue
            start, _, end = clip_geometry(clip)
            # A quarter-frame tolerance suppresses float errors at the junction; the clip does not
            # "creep" into the next frame, so the cut is visible where it actually sits.
            # Допуск в четверть кадра гасит ошибки float на стыке; клип не
            # «залезает» в следующий кадр, поэтому разрез виден там, где он стоит.
            eps = frame * 0.25
            if start - eps <= seconds < end - eps:
                live.append(clip)
            elif start - eps > seconds and start - seconds <= preload:
                upcoming.append(clip)
        live, upcoming = self._merge_runs(track, live), self._merge_runs(track, upcoming)
        live.sort(key=clip_order_key)
        upcoming.sort(key=clip_order_key)
        return live + upcoming[:max(0, 4 - len(live))]

    _RUN_IGNORED = {"id", "start", "duration", "source_in", "fade_in", "fade_out",
                    "link_id", "linked", "selected", "name", "waveform"}

    def _merge_runs(self, track, clips):
        """Consecutive cuts of the same file (no source change and no effects)
        Подряд идущие нарезки одного файла (без смены источника и эффектов)
        играются одним плеером как один непрерывный клип: так на стыке не
        нужен setSource/seek, из-за которых и мигал предпросмотр."""
        if len(clips) < 2:
            return list(clips)
        frame = self._preview_frame()
        ordered = sorted(clips, key=lambda c: (clip_geometry(c)[0], clip_order_key(c)))
        merged = []
        for clip in ordered:
            prev = merged[-1] if merged else None
            if prev is not None and self._continues(prev, clip, frame):
                prev = dict(prev)
                prev["duration"] = (float(clip.get("start", 0)) + float(clip.get("duration", 0))
                                    - float(prev.get("start", 0)))
                prev["fade_out"] = clip.get("fade_out", 0)
                merged[-1] = prev
            else:
                merged.append(clip)
        return merged

    def _continues(self, a, b, frame):
        if a.get("path") != b.get("path") or a.get("kind") != b.get("kind"):
            return False
        a_end = float(a.get("start", 0)) + float(a.get("duration", 0))
        if abs(float(b.get("start", 0)) - a_end) > frame:
            return False
        expected_in = float(a.get("source_in", 0)) + float(a.get("duration", 0)) * clip_speed(a)
        if abs(float(b.get("source_in", 0)) - expected_in) > frame:
            return False
        if float(a.get("fade_out", 0) or 0) > 0 or float(b.get("fade_in", 0) or 0) > 0:
            return False
        keys = (set(a) | set(b)) - self._RUN_IGNORED
        return all(a.get(k) == b.get(k) for k in keys)

    def _track_slots(self, store, track_key, clips, with_video):
        states = store.setdefault(track_key, [])
        while len(states) < len(clips):
            states.append(self._create_media_state(track_key, len(states), with_video))
        by_id = {c["id"]: c for c in clips}
        for state in states:
            assigned = state.get("assigned")
            state["assigned"] = by_id.get(assigned.get("id")) if assigned else None
        taken = {s["assigned"]["id"] for s in states if s.get("assigned")}
        for clip in clips:
            if clip["id"] in taken:
                continue
            for state in states:
                if state.get("assigned") is None:
                    state["assigned"] = clip
                    taken.add(clip["id"])
                    break
        return states

    def _sync_player(self, state, clip, seconds, should_play, force_seek=False):
        player = state["player"]
        if clip is None or not os.path.isfile(clip.get("path", "")):
            if state.get("clip_id") is not None or state.get("source_path") is not None:
                state["clip_id"] = None
                state["source_path"] = None
                state["want_play"] = False
                state["pending_seek"] = False
                if state.get("sink") is not None:
                    self._bind_sink(state, None)
                player.stop()
                player.setSource(QUrl())
            return
        clip_id = clip.get("id")
        local = max(0.0, seconds - float(clip.get("start", 0)))
        # + a quarter frame: truncating to ms while paused showed the previous frame.
        # +четверть кадра: усечение до мс при паузе показывало предыдущий кадр.
        speed = clip_speed(clip)
        target_ms = int(round((float(clip.get("source_in", 0)) + loop_local_time(clip, local)
                               + self._preview_frame() * 0.25 * speed) * 1000))
        if state.get("rate") != speed:
            state["rate"] = speed
            player.setPlaybackRate(speed)
        state["want_play"] = bool(should_play)
        source_path = os.path.abspath(clip["path"])
        if state.get("clip_id") != clip_id or state.get("source_path") != source_path:
            state["clip_id"] = None
            if state.get("sink") is not None:
                self._bind_sink(state, clip_id)
            player.stop()
            state["clip_id"] = clip_id
            state["source_path"] = source_path
            state["target_ms"] = target_ms
            state["pending_seek"] = True
            player.setSource(QUrl.fromLocalFile(source_path))
            self._apply_pending_position(player, state, player.mediaStatus())
        else:
            state["target_ms"] = target_ms
            if state.get("pending_seek"):
                self._apply_pending_position(player, state, player.mediaStatus())
            else:
                tolerance = (self.SEEK_TOLERANCE_PLAY_MS if should_play
                             else self.SEEK_TOLERANCE_PAUSE_MS)
                drifted = abs(player.position() - target_ms) > tolerance
                # During playback we do not re-seek more often than every 0.7 s:
                # each seek resets the decoder and makes the frame flicker.
                # Во время воспроизведения не пересикиваем чаще, чем раз в 0,7 с:
                # каждый seek сбрасывает декодер и даёт мигание кадра.
                recent = (time.monotonic() - state.get("last_seek", 0.0)) < 0.7
                if force_seek or (drifted and not (should_play and recent)):
                    if player.isSeekable():
                        player.setPosition(target_ms)
                        state["last_seek"] = time.monotonic()
                    else:
                        state["pending_seek"] = True
        if not should_play:
            player.pause()
        elif not state.get("pending_seek"):
            if player.playbackState() != QMediaPlayer.PlaybackState.PlayingState:
                player.play()

    def _update_live_preview(self, seconds, should_play=False, force_seek=False):
        if not MULTIMEDIA_AVAILABLE:
            return
        tracks = self.timeline.tracks
        frame = self._preview_frame()
        self._marks = []
        # The old frame may only be held over a seam during continuous playback, not after a click or jump.
        # Старый кадр можно удерживать на стыке только при непрерывном воспроизведении, не после клика или скачка.
        previous = getattr(self, "_hold_prev", None)
        hold = (should_play and not force_seek and previous is not None
                and 0.0 <= seconds - previous < 0.3)
        self._hold_prev = seconds
        active_video, order, opacity_map = set(), [], {}
        for index, track in enumerate(tracks):
            if track.get("type") != "video":
                continue
            key = track.get("id", "video_{}".format(index))
            active_video.add(key)
            order.append(key)
            visible = bool(track.get("visible", True))
            opacity_map[key] = float(track.get("opacity", 1.0)) if visible else 0.0
            clips = self._preview_clips(track, seconds) if visible else []
            states = self._track_slots(self.video_players, key, clips, True)
            eps = frame * 0.25
            live_ids = [c["id"] for c in clips
                        if clip_geometry(c)[0] - eps <= seconds < clip_geometry(c)[2] - eps]
            self.preview.set_expected_clips(key, [c["id"] for c in clips], live_ids, hold)
            self.preview.set_overlay_layers(key, self._overlay_layers(track, seconds, visible))
            for state in states:
                clip = state.get("assigned")
                alpha, live, holding = 0.0, False, False
                sync_seconds, play = seconds, should_play
                if clip is not None:
                    start, duration, end = clip_geometry(clip)
                    live = start - eps <= seconds < end - eps
                    holding = False
                    v_in, v_out = clip_video_fades(track, clip)
                    if live:
                        local = min(max(0.0, seconds - start), duration)
                        alpha = (fade_gain(local, duration, v_in, v_out) * clip_level(clip)
                                 * self._filter_alpha(clip))
                    else:
                        sync_seconds, play = start, False
                    state["z"] = start
                    state["rect"] = self._clip_rect_tuple(clip)
                    state["crop"] = self._clip_crop_tuple(clip)
                    state["turn"] = place_turn(clip.get("place"))
                    state["background"] = (clip.get("background_color", "#000000")
                                           if clip.get("fill_background", False) else None)
                    # The orientation changed (properties): show the last frame turned anew at once,
                    # a paused player would not deliver a new frame. / Ориентация изменилась (свойства):
                    # сразу показать последний кадр с новым поворотом — плеер на паузе не пришлёт новый.
                    raw = state.get("raw")
                    shown_before = state.get("turn_shown")
                    if (shown_before and shown_before[0] == clip["id"]
                            and shown_before[1] != state["turn"] and raw and raw[0] == clip["id"]):
                        shown = raw[1]
                        if state["turn"]:
                            shown = shown.transformed(QTransform().rotate(state["turn"]))
                        self.preview.set_frame(state["track_id"], shown, clip["id"], alpha,
                                               state["z"], state["rect"], state["crop"],
                                               state["background"])
                    state["turn_shown"] = (clip["id"], state["turn"])
                state["alpha"] = alpha
                state["output"].setVolume(0.0)
                preloaded = (clip is not None and not live and not force_seek
                             and state.get("clip_id") == clip.get("id")
                             and not state.get("pending_seek"))
                if holding:
                    state["player"].pause()
                elif not preloaded:
                    self._sync_player(state, clip, sync_seconds, play, force_seek)
                if clip is not None:
                    if live:
                        self._marks.extend(self._remover_marks(clip, state["rect"], state["crop"]))
                    self.preview.set_motion(clip["id"], self._motion_tuple(clip, seconds))
                    self.preview.set_frame_state(key, clip["id"], alpha, state.get("z"),
                                                 state.get("rect"), state.get("crop"),
                                                 state.get("background"))
        self.preview.set_marks(self._marks)
        self._update_effects_label(seconds)
        self.preview.set_track_order(list(reversed(order)))
        self.preview.set_track_opacity(opacity_map)
        for key in list(self.video_players):
            if key not in active_video:
                for state in self.video_players.pop(key):
                    self._dispose_state(state)
                self.preview.remove_frame(key)
        active_audio = set()
        for index, track in enumerate(tracks):
            if track.get("type") != "audio":
                continue
            key = track.get("id", track.get("name", "Audio {}".format(index + 1)))
            active_audio.add(key)
            muted = bool(track.get("muted", False))
            clips = [] if muted else self._preview_clips(track, seconds)
            states = self._track_slots(self.audio_players, key, clips, False)
            volume = max(0.0, min(1.0, float(track.get("volume", 1.0))))
            for state in states:
                clip = state.get("assigned")
                gain, live, holding = 0.0, False, False
                sync_seconds, play = seconds, should_play
                if clip is not None:
                    start, duration, end = clip_geometry(clip)
                    # Audio at clip edges is silenced by a micro fade-out, and slightly
                    # before the end it is already quiet: the player keeps playing the source
                    # until the next tick, and the 'tail' of the cut-out piece used to click.
                    # Звук на краях клипа гасится микро-затуханием, а чуть
                    # раньше конца уже тихий: плеер продолжает играть исходник
                    # до следующего тика, и «хвост» вырезанного куска щёлкал.
                    tick = 0.03
                    live = start - frame * 0.25 <= seconds < end - tick
                    holding = False
                    if live:
                        a_in, a_out = clip_audio_fades(track, clip)
                        gain = fade_gain(max(0.0, seconds - start), duration,
                                         a_in, a_out, True) * clip_level(clip)
                        edge = min(1.0, max(0.0, seconds - start) / 0.01,
                                   max(0.0, end - tick - seconds) / 0.02)
                        gain *= edge
                    elif not holding:
                        sync_seconds, play = start, False
                state["output"].setVolume(volume * gain)
                preloaded = (clip is not None and not live and not holding and not force_seek
                             and state.get("clip_id") == clip.get("id")
                             and not state.get("pending_seek"))
                if holding:
                    state["player"].pause()
                elif not preloaded:
                    self._sync_player(state, clip, sync_seconds, play, force_seek)
        for key in list(self.audio_players):
            if key not in active_audio:
                for state in self.audio_players.pop(key):
                    self._dispose_state(state)

    def _format_time(self, seconds):
        return format_timecode(seconds, self.project_settings.get("fps", 30.0))

    def on_playhead_changed(self, seconds):
        self.time_label.setText(self._format_time(seconds))
        self.duration_label.setText("/ " + self._format_time(self._project_duration()))
        if self.preview_is_playing:
            self.preview_start_time = seconds
            self.preview_clock.restart()
        if self.preview_is_playing:
            self._pending_seek = None
            self._update_live_preview(seconds, True, True)
        elif self._seek_timer.isActive():
            # Quick successive clicks/drags: only the latest position is decoded.
            self._pending_seek = seconds
        else:
            # Leading edge: the first jump is shown immediately, followers are throttled.
            self._pending_seek = None
            self._seek_timer.start()
            self._update_live_preview(seconds, False, True)
        self._sync_status_info()

    def _apply_pending_seek(self):
        seconds, self._pending_seek = self._pending_seek, None
        if seconds is None or self.preview_is_playing:
            return
        self._update_live_preview(seconds, False, True)
        self._seek_timer.start()

    def _project_duration(self):
        result = 0.0
        for track in self.timeline.tracks:
            for clip in track.get("clips", []):
                result = max(result, float(clip.get("start", 0)) + float(clip.get("duration", 0)))
        return result

    def _preview_tick(self):
        if not self.preview_is_playing:
            return
        seconds = self.preview_start_time + self.preview_clock.elapsed() / 1000.0
        duration = self._project_duration()
        if seconds >= duration:
            seconds = duration
            self.preview_is_playing = False
            self.preview_timer.stop()
            self._update_live_preview(seconds, False, True)
            self._sync_transport()
        else:
            self._update_live_preview(seconds, True, False)
        self.timeline.playhead = seconds
        self.timeline.update()
        self.time_label.setText(self._format_time(seconds))
        self._sync_status_info()

    def _sync_transport(self):
        playing = self.preview_is_playing
        has_clips = self._project_duration() > 0
        for button in (self.play_button, self.mini_play):
            button.setEnabled(MULTIMEDIA_AVAILABLE and not playing and has_clips)
        for button in (self.pause_button, self.mini_pause):
            button.setEnabled(MULTIMEDIA_AVAILABLE and playing)
        for button in (self.stop_button, self.mini_stop, self.prev_button,
                       self.mini_prev, self.next_button, self.mini_next):
            button.setEnabled(has_clips)

    def start_playback(self):
        if not MULTIMEDIA_AVAILABLE:
            QMessageBox.warning(self, tr("PREVIEW_TITLE"),
                                tr("NO_MULTIMEDIA"))
            return
        if self.preview_is_playing or self._project_duration() <= 0:
            return
        if self.timeline.playhead >= self._project_duration():
            self.timeline.playhead = 0.0
        self.preview_start_time = self.timeline.playhead
        self.preview_clock.start()
        self.preview_is_playing = True
        self._update_live_preview(self.timeline.playhead, True, True)
        self.preview_timer.start()
        self._sync_transport()

    def pause(self):
        if not self.preview_is_playing:
            return
        self.preview_is_playing = False
        self.preview_timer.stop()
        self._update_live_preview(self.timeline.playhead, False, True)
        self._sync_transport()

    def toggle_playback(self):
        self.pause() if self.preview_is_playing else self.start_playback()

    def stop(self):
        self.preview_is_playing = False
        self.preview_timer.stop()
        for store in (self.video_players, self.audio_players):
            for states in store.values():
                for state in states:
                    state["player"].pause()
                    state["player"].setPosition(0)
        self.timeline.goto_start()
        self._sync_transport()

    # --- assembly and output paths -------------------------------------------
    # --- сборка и выходные пути -------------------------------------------

    def _default_output_path(self, extension):
        # The output folder is a global application setting, not a project setting.
        # Папка вывода — глобальная настройка приложения, не настройка проекта.
        folder = self.output_dir
        if not folder or not os.path.isdir(folder):
            folder = os.path.join(os.path.expanduser("~"), "Videos")
        name = "Project" if not self.project_path else \
            os.path.splitext(os.path.basename(self.project_path))[0]
        return os.path.join(folder, name + extension)

    def _remember_output(self, path):
        self.output_path = path
        self.output_dir = os.path.dirname(os.path.abspath(path))
        self.app_settings.setValue("output_dir", self.output_dir)
        self.app_settings.sync()

    def edit_project_settings(self):
        dialog = OutputSettingsDialog(self.project_settings, self, with_output=False,
                                      duration=self._project_duration())
        if dialog.exec() == QDialog.Accepted:
            old_w = int(self.project_settings.get("width", 0) or 0)
            old_h = int(self.project_settings.get("height", 0) or 0)
            self.project_settings = dialog.get_settings()
            self.settings_configured = True
            self._rescale_clips_to_project(old_w, old_h)
            self.preview.set_project_size(self.project_settings["width"],
                                          self.project_settings["height"])
            self.timeline.set_project_size(self.project_settings["width"],
                                           self.project_settings["height"])
            self.statusBar().showMessage(tr("PROJECT_SETTINGS_MSG").format(
                self.project_settings["width"], self.project_settings["height"],
                fps_rational(self.project_settings["fps"])), 5000)
            self._sync_status_info()

    def _rescale_clips_to_project(self, old_w, old_h):
        """On resolution change all content is scaled uniformly (keeping aspect ratio) and centered in the new frame - without distortion.
        При смене разрешения всё содержимое масштабируется равномерно (с
        сохранением пропорций) и центрируется в новом кадре — без искажений."""
        new_w = int(self.project_settings["width"])
        new_h = int(self.project_settings["height"])
        if not (old_w > 0 and old_h > 0) or (old_w, old_h) == (new_w, new_h):
            return
        scale = min(new_w / float(old_w), new_h / float(old_h))
        off_x = (new_w - scale * old_w) / 2.0
        off_y = (new_h - scale * old_h) / 2.0
        for track in self.timeline.tracks:
            for clip in track.get("clips", []):
                if clip.get("kind") == "text":
                    continue
                size = (0, 0)
                if clip.get("kind") in ("video", "image") and os.path.isfile(clip.get("path", "")):
                    size = get_display_size(clip["path"])
                place = clip_place(clip, size[0], size[1], old_w, old_h)
                place["x"] = (off_x + scale * place["x"] * old_w) / new_w
                place["y"] = (off_y + scale * place["y"] * old_h) / new_h
                place["w"] = scale * place["w"] * old_w / new_w
                place["h"] = scale * place["h"] * old_h / new_h
                clip["place"] = place
        self.timeline.commit_action()
        self.invalidate_preview()

    def _open_render_dialog(self, time_range=None):
        if self._project_duration() <= 0:
            QMessageBox.information(self, tr("RENDER"), tr("NEED_CLIPS"))
            return
        default_path = self._default_output_path(".mp4")
        try:
            dialog = OutputSettingsDialog(self.project_settings, self,
                                          output_path=default_path, with_output=True,
                                          duration=(time_range[1] - time_range[0])
                                          if time_range else self._project_duration())
        except Exception:
            QMessageBox.critical(self, tr("RENDER_DIALOG_ERROR"), traceback.format_exc())
            return
        if dialog.exec() != QDialog.Accepted:
            return
        if not self._confirm_overwrite(dialog.output_path):
            return
        self.project_settings = dialog.get_settings()
        self.settings_configured = True
        self._remember_output(dialog.output_path)
        self.preview.set_project_size(self.project_settings["width"],
                                      self.project_settings["height"])
        self.timeline.set_project_size(self.project_settings["width"],
                                       self.project_settings["height"])
        self._start_render(self.output_path, time_range=time_range, write_log=dialog.write_log())

    def _confirm_overwrite(self, path):
        if not path or not os.path.exists(path):
            return True
        return self._ask_yes_no(tr("OVERWRITE_TITLE"), tr("OVERWRITE_PROMPT"), False)

    def _ask_yes_no(self, title, text, default_yes):
        """Question with translated Yes / No buttons. / Вопрос с переведёнными кнопками «Да» / «Нет»."""
        box = QMessageBox(self)
        box.setIcon(QMessageBox.Question)
        box.setWindowTitle(title)
        box.setText(text)
        yes = box.addButton(tr("YES"), QMessageBox.YesRole)
        no = box.addButton(tr("NO"), QMessageBox.NoRole)
        box.setDefaultButton(yes if default_yes else no)
        box.setEscapeButton(no)
        box.exec()
        return box.clickedButton() is yes

    def render_video(self):
        self._open_render_dialog()

    def render_range(self):
        rng = self.timeline.get_range()
        if rng is None:
            QMessageBox.information(self, tr("RENDER_RANGE"), tr("RANGE_NONE"))
            return
        self._open_render_dialog(time_range=rng)

    def export_gif(self):
        if self._project_duration() <= 0:
            QMessageBox.information(self, tr("EXPORT_GIF"), tr("NEED_CLIPS"))
            return
        rng = self.timeline.get_range()
        default_path = os.path.splitext(self._default_output_path(".gif"))[0] + ".gif"
        try:
            frame_image = self.preview.grab(self.preview.target_rect().toRect()).toImage()
        except Exception:
            frame_image = None
        dialog = GifExportDialog(self.project_settings, self,
                                 output_path=default_path, frame_image=frame_image,
                                 duration=(rng[1] - rng[0]) if rng else self._project_duration())
        if dialog.exec() == QDialog.Accepted and self._confirm_overwrite(dialog.output_path):
            self._remember_output(dialog.output_path)
            self._start_render(dialog.output_path, gif_options=dialog.options(),
                               time_range=rng)

    def _start_render(self, output_path, gif_options=None, time_range=None, write_log=False):
        if self.render_worker and self.render_worker.isRunning():
            QMessageBox.warning(self, tr("RENDER"), tr("RENDER_BUSY"))
            return
        absent = missing_files(self.timeline.tracks)
        if absent:
            QMessageBox.warning(self, tr("MISSING_TITLE"),
                                tr("MISSING_BODY") + "\n\n"
                                + "\n".join(absent[:12])
                                + "\n\n" + tr("RELINK_HINT"))
        try:
            tracks = json.loads(json.dumps(self.timeline.tracks, ensure_ascii=False))
            if gif_options:
                build_gif_command(tracks, output_path,
                                  project_settings=self.project_settings,
                                  time_range=time_range, analyze=False, **gif_options)
            else:
                build_render_command(tracks, output_path, False,
                                     self.project_settings, time_range=time_range, analyze=False)
        except Exception as error:
            if write_log:
                # The log also records a failure before ffmpeg is even started. / Лог фиксирует и сбой до запуска ffmpeg.
                log = RenderLog(render_log_path(output_path))
                log.write("SimpleCut render log")
                log.write("Output: " + output_path)
                log.write("The export could not be prepared:")
                log.write(traceback.format_exc())
                log.close()
            QMessageBox.warning(self, tr("CANNOT_RENDER"), str(error))
            return
        title = tr("EXPORT_GIF") if gif_options else tr("RENDER")
        if time_range is not None:
            title += tr("RANGE_TITLE_SUFFIX").format(time_range[0], time_range[1])
        self.render_dialog = RenderProgressDialog(title, output_path, self)
        self.render_dialog.show()
        self.render_worker = RenderWorker(tracks, output_path, False,
                                          self.project_settings, gif_options, time_range,
                                          render_log_path(output_path) if write_log else None)
        self.render_worker.progress.connect(self.render_dialog.setValue)
        self.render_worker.completed.connect(self._render_completed)
        self.render_worker.failed.connect(self._render_failed)
        self.render_dialog.canceled.connect(self.render_worker.cancel)
        self.render_worker.start()

    def _render_completed(self, path):
        """The progress window stays open and offers Open / Open folder; with the shutdown option the project is saved
        and the countdown starts. / Окно прогресса остаётся и предлагает «Открыть» / «Открыть папку»; при выключении проект сохраняется и идёт отсчёт."""
        self.statusBar().showMessage(tr("DONE_MSG") + path, 6000)
        dialog = self.render_dialog
        if dialog is None:
            QMessageBox.information(self, tr("DONE_TITLE"), tr("DONE_BODY") + "\n" + path)
            return
        dialog.finish_ok()
        if self.notify_done:
            notify_finished(self)
        if dialog.shutdown_requested():
            self._shutdown_computer()

    def _save_before_shutdown(self):
        """Saves the project; a project without a file name goes to the output folder (Project.scprj, never overwriting).
        Сохраняет проект; проект без имени — в папку вывода (Project.scprj, без перезаписи)."""
        if self.project_path:
            return self._write_project(self.project_path) if self.is_dirty() else True
        base = self._default_output_path(".scprj")
        path, number = base, 1
        while os.path.exists(path):
            number += 1
            path = "{} ({}){}".format(os.path.splitext(base)[0], number, ".scprj")
        os.makedirs(os.path.dirname(path), exist_ok=True)
        if self._write_project(path):
            self.project_path = path
            self.setWindowTitle("SimpleCut — " + os.path.basename(path))
            self._sync_status_info()
            return True
        return False

    def _shutdown_computer(self):
        """Save the project, then count down 30 s (cancellable) and shut the computer down. / Сохранить проект, затем отсчёт 30 с (можно отменить) и выключение."""
        if not self._save_before_shutdown():
            return
        dialog = ShutdownDialog(30, self)
        dialog.exec()
        if dialog.error:
            QMessageBox.warning(self, tr("SHUTDOWN_AFTER"), tr("SHUTDOWN_FAILED").format(dialog.error))

    def _render_failed(self, message):
        if self.render_dialog:
            self.render_dialog.close_now()
        if message != tr("RENDER_CANCELLED"):
            QMessageBox.critical(self, tr("RENDER_ERROR"), message)
        else:
            self.statusBar().showMessage(message, 4000)

    # --- project -----------------------------------------------------------
    # --- проект -----------------------------------------------------------

    def _confirm_discard(self):
        """Asks about saving if there are unsaved changes. False means the user cancelled the action.
        Спрашивает о сохранении, если есть несохранённые изменения.
        False — пользователь отменил действие."""
        if not self.is_dirty():
            return True
        box = QMessageBox(self)
        box.setIcon(QMessageBox.Question)
        box.setWindowTitle(tr("UNSAVED_TITLE"))
        box.setText(tr("UNSAVED_PROMPT"))
        save = box.addButton(tr("SAVE"), QMessageBox.AcceptRole)
        discard = box.addButton(tr("DONT_SAVE"), QMessageBox.DestructiveRole)
        box.addButton(tr("CANCEL"), QMessageBox.RejectRole)
        box.setDefaultButton(save)
        box.exec()
        clicked = box.clickedButton()
        if clicked is save:
            return bool(self.save_project())
        return clicked is discard

    def new_project(self):
        if not self._confirm_discard():
            return
        if self.preview_is_playing:
            self.stop()
        self.project_path = None
        self.output_path = None
        self.project_settings = default_settings()
        self.settings_configured = False
        self.media_files = []
        self.media_list.clear()
        self._text_cache.clear()
        self.timeline.tracks = [new_track("video", 1), new_track("audio", 1)]
        self.timeline.active_track = 0
        self.timeline.selected = None
        self.timeline.selected_ids.clear()
        self.timeline.clear_range()
        self.timeline.playhead = 0.0
        self.timeline.horizontal_offset = 0
        self.timeline.vertical_offset = 0
        self.timeline.sync_scrollbar()
        self.timeline.reset_history()
        self.preview.set_project_size(1920, 1080)
        self.timeline.set_project_size(1920, 1080)
        self.invalidate_preview()
        self.setWindowTitle("SimpleCut")
        self._saved_signature = self._state_signature()
        self._discard_autosave()

    def save_project(self):
        if not self.project_path:
            return self.save_project_as()
        return self._write_project(self.project_path)

    def save_project_as(self):
        path, _ = QFileDialog.getSaveFileName(self, tr("SAVE_PROJECT_TITLE"),
                                              self.project_path or "Project.scprj",
                                              "SimpleCut Project (*.scprj)")
        if not path:
            return False
        if not path.lower().endswith(".scprj"):
            path += ".scprj"
        if self._write_project(path):
            self.project_path = path
            self.setWindowTitle("SimpleCut — " + os.path.basename(path))
            self._sync_status_info()
            return True
        return False

    def _project_data(self, project_dir, autosave_of=None):
        tracks = json.loads(json.dumps(self.timeline.tracks, ensure_ascii=False))
        for track in tracks:
            for clip in track.get("clips", []):
                if clip.get("path"):
                    clip["path"] = to_project_path(clip["path"], project_dir)
        media = [to_project_path(p, project_dir) for p in self.media_files]
        data = {"media": media, "tracks": tracks,
                "playhead": self.timeline.playhead,
                "pixels_per_second": self.timeline.pixels_per_second,
                "horizontal_offset": self.timeline.horizontal_offset,
                "transition_overlap": self.timeline.transition_overlap,
                "snap_enabled": self.timeline.snap_enabled,
                "snap_overlap": self.timeline.snap_overlap,
                "project_settings": self.project_settings,
                "settings_configured": self.settings_configured}
        if autosave_of is not None:
            data["autosave_of"] = autosave_of
        return data

    def _state_signature(self):
        """What counts as a project change (excluding cursor position and zoom). / Что считается изменением проекта (без позиции курсора и масштаба)."""
        try:
            return json.dumps({"tracks": self.timeline.tracks, "media": self.media_files,
                               "settings": self.project_settings},
                              sort_keys=True, ensure_ascii=False, default=str)
        except (TypeError, ValueError):
            return None

    def is_dirty(self):
        return self._state_signature() != self._saved_signature

    def _write_project(self, path, autosave_of=None, quiet=False):
        project_dir = os.path.dirname(os.path.abspath(path))
        data = self._project_data(project_dir, autosave_of)
        try:
            with open(path, "w", encoding="utf-8") as file:
                json.dump(data, file, ensure_ascii=False, indent=2)
        except Exception as error:
            if not quiet:
                QMessageBox.critical(self, tr("SAVE_ERROR"), str(error))
            return False
        if not quiet:
            self._saved_signature = self._state_signature()
            self._discard_autosave()
            self.statusBar().showMessage(tr("PROJECT_SAVED") + path, 5000)
        return True

    # --- autosave ---------------------------------------------------
    # --- автосохранение ---------------------------------------------------

    def autosave_enabled(self):
        return str(self.app_settings.value("autosave/enabled", "true")).lower() \
            in ("true", "1", "yes")

    def _set_default_transition(self, kind):
        set_default_transition(kind)
        self.app_settings.setValue("transition/default", kind)
        self.app_settings.sync()

    def _toggle_autosave(self, checked):
        self.app_settings.setValue("autosave/enabled", "true" if checked else "false")
        self.app_settings.sync()
        if checked:
            self.autosave_timer.start()
        else:
            self.autosave_timer.stop()
            self._discard_autosave()

    def _autosave_path(self):
        if self.project_path:
            stem = os.path.splitext(os.path.basename(self.project_path))[0]
            return os.path.join(os.path.dirname(os.path.abspath(self.project_path)),
                                stem + "_last.scprj")
        return os.path.join(app_dir(), "untitled_last.scprj")

    def _autosave(self):
        """Runs at most once a minute and only if the project changed since the last autosave or save.
        Выполняется не чаще раза в минуту и только если проект изменился после последнего автосохранения или сохранения."""
        if self._closing or not self.autosave_enabled():
            return
        if self.render_worker and self.render_worker.isRunning():
            return
        signature = self._state_signature()
        if signature is None or signature == self._saved_signature \
                or signature == self._autosaved_signature:
            return
        path = self._autosave_path()
        if self._write_project(path, autosave_of=self.project_path, quiet=True):
            self._autosaved_signature = signature
            self.app_settings.setValue("autosave/pending", path)
            self.app_settings.sync()

    def _discard_autosave(self):
        self._autosaved_signature = None
        pending = str(self.app_settings.value("autosave/pending", "") or "")
        for path in {pending, self._autosave_path()}:
            if path and os.path.isfile(path) and path.lower().endswith("_last.scprj"):
                try:
                    os.remove(path)
                except OSError:
                    pass
        if pending:
            self.app_settings.remove("autosave/pending")
            self.app_settings.sync()

    def _offer_recovery(self):
        pending = str(self.app_settings.value("autosave/pending", "") or "")
        if not pending or not os.path.isfile(pending):
            if pending:
                self.app_settings.remove("autosave/pending")
            return
        if self._ask_yes_no(tr("RECOVER_TITLE"),
                            tr("RECOVER_PROMPT").format(os.path.basename(pending)), True):
            self.load_project(pending, recovered=True)
        else:
            self._discard_autosave()

    def load_project(self, path=None, recovered=False):
        # QAction.triggered passes a bool (checked) as the first argument - it is not a path.
        # QAction.triggered передаёт bool (checked) первым аргументом — это не путь.
        if isinstance(path, bool):
            path = None
        if path is None:
            if not self._confirm_discard():
                return
            path, _ = QFileDialog.getOpenFileName(self, tr("OPEN_PROJECT_TITLE"), "",
                                                  "SimpleCut Project (*.scprj)")
        if not path:
            return
        project_dir = os.path.dirname(os.path.abspath(path))
        try:
            with open(path, "r", encoding="utf-8") as file:
                data = json.load(file)
            loaded = data.get("tracks", [])
            self.project_settings = normalize_settings(data.get("project_settings", {}))
            self.settings_configured = bool(data.get("settings_configured", False))
            # Old projects might store their own export path. Ignore it:
            # the output folder is now shared by the whole app and taken from the INI.
            # Старые проекты могли хранить свой путь экспорта. Игнорируем его:
            # папка вывода теперь общая для всего приложения и берётся из INI.
            self.output_path = None
            pw, ph = self.project_settings["width"], self.project_settings["height"]
            ratio = pw / float(ph)
            for track in loaded:
                track.setdefault("id", str(uuid.uuid4()))
                track.setdefault("name", tr("TRACK_FALLBACK_NAME"))
                track.setdefault("type", "audio")
                track.setdefault("clips", [])
                track.setdefault("volume", 1.0)
                track.setdefault("opacity", 1.0)
                if track["type"] == "video":
                    track["visible"] = bool(track.get("visible",
                                                      not track.get("muted", False)))
                    track.pop("muted", None)
                else:
                    track["muted"] = bool(track.get("muted", False))
                for clip in track["clips"]:
                    clip.setdefault("id", str(uuid.uuid4()))
                    clip["path"] = resolve_media_path(clip.get("path", ""), project_dir)
                    clip.setdefault("name", os.path.basename(clip.get("path", tr("CLIP_FALLBACK_NAME"))))
                    clip.setdefault("kind", media_type(clip.get("path", "")))
                    clip.setdefault("linked", True)
                    clip.setdefault("link_id", str(uuid.uuid4()))
                    clip.setdefault("color_correction",
                                    {"brightness": 0.0, "contrast": 1.0, "saturation": 1.0})
                    clip["level"] = max(0.0, min(1.0, float(clip.get("level", 1.0))))
                    clip["start"] = max(0.0, float(clip.get("start", 0.0)))
                    clip["source_in"] = max(0.0, float(clip.get("source_in", 0.0)))
                    clip["duration"] = max(0.1, float(clip.get("duration", 0.1)))
                    # source_duration is kept as saved: a clip longer than its source is a loop.
                    # source_duration остаётся как сохранено: клип длиннее источника — это цикл.
                    clip["source_duration"] = max(
                        clip["source_in"] + 0.1,
                        float(clip.get("source_duration",
                                       clip["source_in"] + clip["duration"])))
                    speed_value = clip_speed(clip)
                    if speed_value == 1.0:
                        clip.pop("speed", None)
                    else:
                        clip["speed"] = speed_value
                    if not is_still(clip) and speed_value != 1.0:
                        clip["duration"] = min(clip["duration"],
                                               (clip["source_duration"] - clip["source_in"])
                                               / speed_value)
                    for key in ("fade_in", "fade_out"):
                        if key in clip:
                            clip[key] = max(0.0, min(float(clip[key]), clip["duration"]))
                    if "place" not in clip:
                        src_w = src_h = 0
                        if clip.get("kind") in ("video", "image") and not clip_missing(clip):
                            src_w, src_h = get_display_size(clip["path"])
                        migrated = None
                        if clip.get("pan_crop") and src_w > 0:
                            migrated = place_from_pan_crop(clip.get("pan_crop"),
                                                           src_w, src_h, ratio)
                        clip["place"] = migrated or default_place(
                            clip.get("kind"), src_w, src_h, pw, ph)
                    clip.pop("pan_crop", None)
            if not any(t.get("type") == "video" for t in loaded):
                loaded.insert(0, new_track("video", 1))
            if not any(t.get("type") == "audio" for t in loaded):
                loaded.append(new_track("audio", 1))
            self.timeline.tracks = loaded
            self.timeline.active_track = 0
            self.timeline.selected = None
            self.timeline.selected_ids.clear()
            self.timeline.clear_range()
            self.timeline.playhead = max(0.0, float(data.get("playhead", 0)))
            self.timeline.pixels_per_second = float(data.get("pixels_per_second", 35))
            self.timeline.horizontal_offset = max(0, int(data.get("horizontal_offset", 0)))
            self.timeline.transition_overlap = float(data.get("transition_overlap", 1.0))
            self.timeline.snap_enabled = bool(data.get("snap_enabled", True))
            self.timeline.snap_overlap = bool(data.get("snap_overlap", True))
            self.timeline.hold_background(2.0)
            self.media_list.hold_background(2.0)
            self.timeline.sync_scrollbar()
            self.timeline.reset_history()
            self._text_cache.clear()
            # The library is just a list of files: files missing on disk are not shown.
            # Библиотека — просто список файлов: отсутствующие на диске не показываем.
            stored = [resolve_media_path(p, project_dir) for p in data.get("media", [])]
            self.media_files = []
            self.media_list.clear()
            for media_path in stored:
                if os.path.isfile(media_path):
                    self.add_media_to_library(media_path)
                else:
                    self.statusBar().showMessage(tr("MISSING_FILE_MSG") + media_path, 8000)
            if recovered:
                original = data.get("autosave_of")
                self.project_path = original if original else None
                title_name = os.path.basename(original) if original else tr("RECOVERED_NAME")
            else:
                self.project_path = path
                title_name = os.path.basename(path)
            self.preview.set_project_size(pw, ph)
            self.timeline.set_project_size(pw, ph)
            self.invalidate_preview()
            self.timeline.update()
            self.setWindowTitle("SimpleCut — " + title_name)
            # A restored session is considered unsaved.
            # Восстановленная сессия считается несохранённой.
            self._saved_signature = None if recovered else self._state_signature()
            if not recovered:
                self._discard_autosave()
        except Exception:
            QMessageBox.critical(self, tr("OPEN_ERROR"), traceback.format_exc())

    def closeEvent(self, event):
        if not self._confirm_discard():
            event.ignore()
            return
        # From here on nothing may start new work (autosave, thumbnails, waveforms).
        # С этого момента нельзя запускать новую работу (автосохранение, миниатюры, волны).
        self._closing = True
        self.autosave_timer.stop()
        kill_active_processes()
        self._discard_autosave()
        self._save_state()
        self.preview_is_playing = False
        self.preview_timer.stop()
        for store in (self.video_players, self.audio_players):
            for states in store.values():
                for state in states:
                    state["player"].stop()
        if self.render_worker and self.render_worker.isRunning():
            self.render_worker.cancel()
            self.render_worker.wait(3000)
        self.timeline.shutdown_workers()
        self.media_list.shutdown()
        super().closeEvent(event)

    def _bind_sink(self, state, clip_id):
        """A separate frame sink per clip assignment: a frame of the old source physically cannot end up in a frame of the new one.
        Свой приёмник кадров на каждое назначение клипа: кадр старого
        источника физически не может попасть в кадр нового."""
        sink = QVideoSink(self)
        old = state.get("sink")
        state["sink"] = sink
        state["player"].setVideoSink(sink)
        if old is not None:
            try:
                old.videoFrameChanged.disconnect()
            except (RuntimeError, TypeError):
                pass
            old.deleteLater()
        sink.videoFrameChanged.connect(
            lambda frame, st=state, cid=clip_id: self._queue_frame(st, cid, frame))

    def _queue_frame(self, state, clip_id, frame):
        """Only the newest frame is converted when the interface lags behind (smoother playback).
        Если интерфейс не успевает, преобразуется только самый новый кадр (воспроизведение плавнее)."""
        state["latest"] = (clip_id, frame)
        if state.get("frame_scheduled"):
            return
        state["frame_scheduled"] = True
        QTimer.singleShot(0, lambda st=state: self._process_latest(st))

    def _process_latest(self, state):
        state["frame_scheduled"] = False
        latest = state.pop("latest", None)
        if latest is not None:
            self._on_video_frame(state, latest[0], latest[1])

    def _on_video_frame(self, state, clip_id, frame):
        if clip_id is None or state.get("clip_id") != clip_id:
            return
        # Until the seek to the required position is done, the player returns the frame from the file start.
        # It used to flash a foreign frame on screen at the junction of cuts.
        # Пока seek на нужное место не выполнен, плеер отдаёт кадр с начала файла.
        # Он попадал на экран вспышкой чужого кадра на стыке нарезок.
        if state.get("pending_seek") and state.get("target_ms", 0) > 700:
            return
        image = frame.toImage()
        if image.isNull():
            return
        scale = self.preview_scale
        if scale < 0.999:
            # Fewer pixels to turn, crop and paint. / Меньше пикселей для поворота, обрезки и отрисовки.
            image = image.scaled(max(1, int(image.width() * scale)),
                                 max(1, int(image.height() * scale)),
                                 Qt.IgnoreAspectRatio, Qt.FastTransformation)
        state["raw"] = (clip_id, image)
        if state.get("turn"):
            image = image.transformed(QTransform().rotate(state["turn"]))
        self.preview.set_frame(state["track_id"], image, clip_id,
                               state["alpha"], state["z"],
                               state.get("rect", FULL_RECT),
                               state.get("crop", NO_CROP),
                               state.get("background"))

    def _build_status_bar(self):
        bar = self.statusBar()
        bar.setSizeGripEnabled(False)
        bar.setStyleSheet("QStatusBar { background: #252a31; border: none; }"
                          "QStatusBar::item { border: none; }")
        self.status_info = QLabel("")
        self.status_info.setStyleSheet("color:#9aa3af; padding-right:6px;")
        bar.addPermanentWidget(self.status_info)
        bar.setVisible(True)
        self._sync_status_info()

    def _set_preview_scale(self, value):
        self.preview_scale = float(value)
        self.app_settings.setValue("view/preview_scale", self.preview_scale)
        self.app_settings.sync()
        # Fetch the current frame again at the new resolution. / Заново получить текущий кадр в новом разрешении.
        self._update_live_preview(self.timeline.playhead, self.preview_is_playing, True)

    def _save_preview_background(self, name):
        self.app_settings.setValue("preview/background", name)
        self.app_settings.sync()

    def _sync_status_info(self):
        if not hasattr(self, "status_info"):
            return
        s_ = self.project_settings
        name = os.path.basename(self.project_path) if self.project_path else tr("NEW_PROJECT")
        self.status_info.setText(
            "{}  ·  {}×{}  ·  {} {}  ·  {} / {}  ·  {}: {}".format(
                name, s_["width"], s_["height"], fps_rational(s_["fps"]), tr("FPS_UNIT"),
                self._format_time(self.timeline.playhead),
                self._format_time(self._project_duration()),
                tr("MAGNET"),
                tr("ON") if (self.timeline.snap_enabled or self.timeline.snap_overlap)
                else tr("OFF")))

    def _on_status_message(self, text):
        self.statusBar().showMessage(text, 2500)
        self._sync_status_info()

    def apply_clip_place(self, clip_ids, place):
        """Transfer cropping to one or several selected fragments. / Перенос кадрирования на один или несколько выбранных фрагментов."""
        applied = 0
        for clip_id in clip_ids:
            _, clip = self.timeline.find_clip(clip_id)
            if clip is None or clip.get("kind") not in ("video", "image", "text"):
                continue
            clip["place"] = json.loads(json.dumps(place))
            self._text_cache.pop(clip_id, None)
            applied += 1
        if not applied:
            return
        self.timeline.commit_action()
        self.timeline.content_changed.emit()
        self.timeline.update()
        self.invalidate_preview()
        self.statusBar().showMessage(tr("CROP_APPLIED").format(applied), 3000)

    def _preview_frame(self):
        """Project frame duration: how long we hold a frame after a junction. / Длительность кадра проекта: столько держим кадр после стыка."""
        return 1.0 / max(1.0, float(self.project_settings.get("fps", 30.0)))