"""Orb-connected desktop workspace for assistant chat and local tools."""

from __future__ import annotations

from collections.abc import Callable
from pathlib import Path
from typing import TYPE_CHECKING, cast

from PySide6.QtCore import (
    QEvent,
    QPoint,
    QRect,
    QSize,
    Qt,
    Signal,
)
from PySide6.QtGui import (
    QCloseEvent,
    QGuiApplication,
    QHideEvent,
    QKeySequence,
    QMouseEvent,
    QPalette,
    QResizeEvent,
    QScreen,
    QShortcut,
    QShowEvent,
)
from PySide6.QtWidgets import (
    QApplication,
    QCheckBox,
    QComboBox,
    QFormLayout,
    QHBoxLayout,
    QLabel,
    QLayout,
    QMainWindow,
    QPushButton,
    QScrollArea,
    QSizeGrip,
    QSizePolicy,
    QSlider,
    QStackedWidget,
    QToolButton,
    QVBoxLayout,
    QWidget,
)

from luma.audio.speech_to_text import TRANSCRIPTION_LANGUAGE_KEY
from luma.converter.detect import CATEGORY_NAMES, Category, UnsupportedFile, detect
from luma.converter.images import ClipboardImage
from luma.core.clarification import PendingRequest
from luma.gui.automations import AutomationManager
from luma.gui.calendar_panel import CalendarPanel
from luma.gui.chat_panel import ChatPanel
from luma.gui.converter import ImageConverterPanel
from luma.gui.display_options import system_display_options, watch_display_options
from luma.gui.feedback import CUE_LABELS, Cue, InteractionFeedback
from luma.gui.files_panel import FilesPanel
from luma.gui.floating import FloatingPanel
from luma.gui.media_converter import MediaConverterPanel
from luma.gui.model_setup import ModelSetupDialog
from luma.gui.now_playing import (
    BROWSER,
    CONTROLS,
    MEDIA,
    PAUSE_OPTIONS,
    PAUSE_SECONDS,
    SPOTIFY,
    TASKS,
    pairing_code,
)
from luma.gui.panel_position import anchored_panel
from luma.gui.panel_style import PANEL_CORNER_RADIUS, PanelColors, PanelSurface
from luma.gui.pdf_converter import PdfConverterPanel
from luma.gui.power_settings import PowerSettings
from luma.gui.privacy_settings import PrivacySettings
from luma.gui.status_pill import (
    PILL_ENABLED,
    PILL_PUBLIC_RESULTS,
    PILL_WITHOUT_NOTCH,
    island_enabled,
    island_without_notch,
)
from luma.gui.storage_panel import StoragePanel
from luma.gui.update_settings import Updates, add_update_settings
from luma.knowledge import Citation
from luma.maintenance import COMMANDS
from luma.memory.personal import PersonalMemory
from luma.paths import application_settings
from luma.selection import SHORTCUT_KEY
from luma.selection.shortcut import KEYS, PANEL_KEYS, PANEL_SHORTCUT

if TYPE_CHECKING:
    from luma.gui.clipboard_history import ClipboardHistoryPanel
    from luma.gui.macos_glass import MacGlass
    from luma.gui.maintenance_panel import MaintenancePanel
    from luma.gui.screen_panel import ScreenPanel
    from luma.gui.windows_backdrop import WindowsBackdrop
    from luma.maintenance import Mode as MaintenanceMode
    from luma.maintenance.plans import Plan
    from luma.screen import Mode


class ResizeGrip(QSizeGrip):
    finished = Signal()

    def mouseReleaseEvent(self, event: QMouseEvent) -> None:
        super().mouseReleaseEvent(event)
        if event.button() == Qt.MouseButton.LeftButton:
            self.finished.emit()


def _scroll_page(panel: QWidget) -> QScrollArea:
    scroll = QScrollArea()
    scroll.setObjectName("toolScroll")
    scroll.setFrameShape(QScrollArea.Shape.NoFrame)
    scroll.setWidgetResizable(True)
    scroll.setWidget(panel)
    for form in panel.findChildren(QFormLayout):
        form.setRowWrapPolicy(QFormLayout.RowWrapPolicy.WrapLongRows)
    return scroll


class PanelGroup(QWidget):
    def __init__(self, label: str, panels: tuple[tuple[str, QWidget], ...]) -> None:
        super().__init__()
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        self.navigation = QComboBox()
        self.navigation.setAccessibleName(label)
        layout.addWidget(self.navigation)
        self.pages = QStackedWidget()
        self.pages.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Ignored)
        self.indices: dict[QWidget, int] = {}
        for name, panel in panels:
            self.indices[panel] = self.pages.addWidget(_scroll_page(panel))
            self.navigation.addItem(name)
        self.navigation.currentIndexChanged.connect(self.pages.setCurrentIndex)
        layout.addWidget(self.pages, 1)

    def select(self, panel: QWidget) -> None:
        self.navigation.setCurrentIndex(self.indices[panel])

    def is_selected(self, panel: QWidget) -> bool:
        return self.pages.currentIndex() == self.indices[panel]


class CommandCenter(QMainWindow):
    job_finished = Signal()
    # Source, stage and count of an operation, relayed for the status island.
    activity = Signal(str, str, int)
    appearance_changed = Signal()
    desktop_action_requested = Signal(str)
    dismissed = Signal()
    recover_file = Signal()
    files_requested = Signal(object)
    index_tool_requested = Signal(str)
    desktop_organize_requested = Signal()
    voice_cancel_requested = Signal()
    selection_shortcut_requested = Signal(str)
    selection_requested = Signal(str)
    panel_shortcut_requested = Signal(str)

    def __init__(
        self, parent: QWidget | None = None, *, automations: AutomationManager | None = None,
        configure_folders: Callable[[], None] | None = None, anchor: QWidget | None = None,
        feedback: InteractionFeedback | None = None,
        updates: Updates | None = None,
    ) -> None:
        windows_flags = None
        if QGuiApplication.platformName() == "windows":
            from luma.gui.windows_backdrop import windows_backdrop_flags

            windows_flags = windows_backdrop_flags()
        flags = windows_flags or Qt.WindowType.FramelessWindowHint
        super().__init__(parent, Qt.WindowType.Tool | flags)
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground)
        self.setAttribute(Qt.WidgetAttribute.WA_MacAlwaysShowToolWindow)
        self.floating = FloatingPanel(self)
        application = QApplication.instance()
        if isinstance(application, QApplication):
            # Cocoa resets Qt tool windows to normal level at the end of
            # deactivation. Restore only their level after Qt has finished.
            application.applicationStateChanged.connect(self._apply_floating, Qt.ConnectionType.QueuedConnection)
        self.setWindowTitle("Luma Assistant")
        self.setAccessibleName("Luma Assistant panel")
        self.settings = application_settings()
        self.panel_shortcut: QComboBox | None = None
        self.panel_shortcut_status: QLabel | None = None
        self.feedback = feedback
        self.updates = updates
        self.anchor = anchor
        self._layout_screen: QScreen | None = None
        self._focus_before: QWidget | None = None
        saved_size = self.settings.value("command_center_size")
        self._preferred_size = saved_size if isinstance(saved_size, QSize) and saved_size.isValid() else None
        self._backdrop: MacGlass | WindowsBackdrop | None = None
        self._stop_display_observer: Callable[[], None] | None = None
        self._display_options = system_display_options()
        self._dark = False

        self.surface = PanelSurface(self)
        if windows_flags is not None:
            # The expanded client area reports a title-bar inset even with our custom header.
            self.setAttribute(Qt.WidgetAttribute.WA_ContentsMarginsRespectsSafeArea, False)
            self.surface.setAttribute(Qt.WidgetAttribute.WA_ContentsMarginsRespectsSafeArea, False)
        self.surface.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Ignored)
        self.setCentralWidget(self.surface)
        outer = QVBoxLayout(self.surface)
        outer.setSizeConstraint(QLayout.SizeConstraint.SetNoConstraint)
        outer.setSpacing(10)
        outer.setContentsMargins(14, 10, 14, 14)

        header = QHBoxLayout()
        title = QLabel("Luma")
        title.setObjectName("appTitle")
        header.addWidget(title)
        self.navigation = QComboBox()
        self.navigation.setAccessibleName("Choose a Luma tool")
        self.navigation.setSizeAdjustPolicy(QComboBox.SizeAdjustPolicy.AdjustToMinimumContentsLengthWithIcon)
        self.navigation.setMinimumContentsLength(10)
        header.addWidget(self.navigation)
        header.addStretch()
        close_button = QToolButton()
        close_button.setText("Done")
        close_button.setAccessibleName("Dismiss panel")
        close_button.setToolTip("Dismiss (Esc)")
        close_button.clicked.connect(self.close)
        header.addWidget(close_button)
        outer.addLayout(header)

        self.voice_status = QLabel()
        self.voice_status.setTextFormat(Qt.TextFormat.PlainText)
        self.voice_status.setWordWrap(True)
        self.voice_status.setObjectName("voiceStatus")
        self.voice_status.hide()
        status_row = QHBoxLayout()
        status_row.addWidget(self.voice_status, 1)
        self.status_action = QToolButton()
        self.status_action.hide()
        self.status_action.clicked.connect(self._run_status_action)
        self._status_callback: Callable[[], None] | None = None
        status_row.addWidget(self.status_action)
        outer.addLayout(status_row)

        self.question_banner = QWidget(self.surface)
        question_layout = QVBoxLayout(self.question_banner)
        question_layout.setContentsMargins(0, 0, 0, 0)
        question_layout.setSpacing(4)
        self.question_prompt = QLabel()
        self.question_prompt.setTextFormat(Qt.TextFormat.PlainText)
        self.question_prompt.setWordWrap(True)
        question_layout.addWidget(self.question_prompt)
        self.question_buttons = QHBoxLayout()
        question_layout.addLayout(self.question_buttons)
        self.question_banner.hide()
        outer.addWidget(self.question_banner)

        self.pages = QStackedWidget()
        self.pages.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Ignored)
        self.clipboard_history: ClipboardHistoryPanel | None = None
        self.screen_panel: ScreenPanel | None = None
        self.maintenance: MaintenancePanel | None = None
        self._clipboard_heic = False
        self._page_ids: dict[QWidget, int] = {}
        memory = PersonalMemory()
        self.chat = ChatPanel(self, memory=memory, open_tool=self.open_tool)
        self.converter = ImageConverterPanel(self)
        self.converter.paste_image_requested.connect(lambda: self._import_clipboard_image(explicit=True))
        self.pdf_converter = PdfConverterPanel(self)
        self.media = MediaConverterPanel(self)
        self.calendar = CalendarPanel(self)
        self.automations = automations if automations is not None else AutomationManager(self)
        self.files = FilesPanel(self.automations.index, self, configure=configure_folders)
        self.storage = StoragePanel()
        self.storage.job_finished.connect(self.job_finished)
        self.privacy = PrivacySettings(self.chat, memory)
        self.privacy.clipboard_requested.connect(self.show_clipboard_history)
        for panel in (self.converter, self.pdf_converter, self.media, self.files):
            panel.router = lambda paths, origin=panel: self.route_files(paths, origin)
        self.converters = PanelGroup("Conversion category", (
            ("Images", self.converter), ("PDF", self.pdf_converter),
            ("Files and documents", self.files), ("Audio and video", self.media),
        ))
        model_settings = QWidget()
        models_layout = QVBoxLayout(model_settings)
        models = QToolButton()
        models.setText("Model setup…")
        models.clicked.connect(lambda: ModelSetupDialog(self).exec())
        models_layout.addWidget(models)
        models_layout.addStretch()
        self.power_settings = PowerSettings(self.settings)
        update_page = QWidget()
        if updates is not None:
            add_update_settings(QFormLayout(update_page), updates, update_page)
        self.settings_group = PanelGroup("Settings category", (
            ("Appearance", self._appearance_settings()),
            *((("Dynamic Island" if QGuiApplication.platformName() == "cocoa" else "Status overlay",
                self._island_settings()),) if QGuiApplication.platformName() in ("cocoa", "windows") else ()),
            ("Voice input", self._transcription_settings()),
            ("Models", model_settings), ("Privacy", self.privacy),
            ("Sounds and haptics", self._sound_settings()),
            ("Keep Awake", self.power_settings),
            *((("Updates", update_page),) if updates is not None else ()),
        ))
        for name, panel in (
            ("Assistant", self.chat), ("Converter", self.converters),
            ("Calendar", self.calendar), ("Storage", self.storage), ("Settings", self.settings_group),
        ):
            self._add_page(name, panel)
        self.navigation.currentIndexChanged.connect(self.pages.setCurrentIndex)
        self.navigation.activated.connect(lambda _index: self.dismiss_screen())
        self.navigation.activated.connect(lambda _index: self.dismiss_maintenance())
        self.navigation.activated.connect(lambda _index: self.dismiss_clipboard_history())
        self.navigation.activated.connect(lambda _index: self.show_status(""))
        self.converters.navigation.activated.connect(lambda _index: self.show_status(""))
        saved_category = self.settings.value("converter/category", 0, type=int)
        if isinstance(saved_category, int) and 0 <= saved_category < self.converters.navigation.count():
            self.converters.navigation.setCurrentIndex(saved_category)
        self.converters.navigation.currentIndexChanged.connect(
            lambda index: self.settings.setValue("converter/category", index)
        )
        self.pages.currentChanged.connect(self._page_changed)
        outer.addWidget(self.pages, 1)
        self.resize_grip = ResizeGrip(self.surface)
        self.resize_grip.setAccessibleName("Resize Luma panel")
        self.resize_grip.finished.connect(self._remember_size)
        self.chat.recover_file.connect(self.recover_file)
        self.chat.files_requested.connect(self.files_requested)
        self.chat.reading_changed.connect(self.reposition)
        self.chat.options_button.toggled.connect(self.reposition)
        self.chat.history_button.toggled.connect(self.reposition)
        self.chat.job_finished.connect(self.job_finished)
        for source, panel in (("chat", self.chat), ("calendar", self.calendar), ("files", self.files)):
            panel.activity.connect(lambda stage, count, source=source: self.activity.emit(source, stage, count))
        self.converter.job_finished.connect(self.job_finished)
        self.pdf_converter.job_finished.connect(self.job_finished)
        self.media.job_finished.connect(self.job_finished)
        self.calendar.job_finished.connect(self.job_finished)
        self.automations.finished.connect(self.job_finished)
        self.files.job_finished.connect(self.job_finished)
        self.privacy.job_finished.connect(self.job_finished)
        self._install_shortcuts()
        self._theme_ready = False
        self._apply_theme()
        self.reposition()

    def _add_page(self, name: str, panel: QWidget) -> None:
        self._page_ids[panel] = self.pages.addWidget(_scroll_page(panel) if panel in (self.calendar, self.storage) else panel)
        self.navigation.addItem(name)

    def select(self, panel: QWidget) -> None:
        self.dismiss_clipboard_history()
        self.dismiss_screen()
        self.dismiss_maintenance()
        if panel is not self.converter:
            self._clipboard_heic = False
            if self.clipboard_history is not None:
                self.clipboard_history.cancel_image_import()
        for group in (self.converters, self.settings_group):
            if panel in group.indices:
                group.select(panel)
                panel = group
                break
        self.pages.setCurrentIndex(self._page_ids[panel])

    def _page_changed(self, index: int) -> None:
        self.navigation.setCurrentIndex(index)
        self._apply_floating()
        self.reposition()

    def is_selected(self, panel: QWidget) -> bool:
        for group in (self.converters, self.settings_group):
            if panel in group.indices:
                return self.pages.currentIndex() == self._page_ids[group] and group.is_selected(panel)
        return self.pages.currentIndex() == self._page_ids[panel]

    def present(self, *, activate: bool = True) -> None:
        if activate and not self.isVisible():
            focused = QApplication.focusWidget()
            parent = self.parentWidget()
            self._focus_before = focused if parent is not None and focused is not None and focused.window() is parent else None
        self.setAttribute(Qt.WidgetAttribute.WA_ShowWithoutActivating, not activate)
        self.reposition()
        self.show()
        self._apply_floating()
        if activate:
            self.raise_()
            self.activateWindow()
            if self.clipboard_history is not None and not self.clipboard_history.isHidden():
                self.clipboard_history.query.setFocus(Qt.FocusReason.ShortcutFocusReason)
            elif self.screen_panel is not None and not self.screen_panel.isHidden():
                self.screen_panel.capture.setFocus(Qt.FocusReason.ShortcutFocusReason)
            elif self.maintenance is not None and not self.maintenance.isHidden():
                self.maintenance.focus_input()
            elif self.is_selected(self.chat):
                self.chat.question.setFocus(Qt.FocusReason.ShortcutFocusReason)
            else:
                current = next((panel for panel in (
                    self.converter, self.pdf_converter, self.media, self.files, self.calendar,
                ) if self.is_selected(panel)), None)
                if current is not None:
                    self._focus_panel(current)

    def reposition(self) -> None:
        anchor = self.anchor
        target = QRect(anchor.mapToGlobal(QPoint()), anchor.size()) if anchor is not None else None
        screen = (QGuiApplication.screenAt(target.center()) if target is not None else None) or self.screen()
        if screen is None:
            return
        if self._layout_screen != screen:
            if self._layout_screen is not None:
                self._layout_screen.availableGeometryChanged.disconnect(self.reposition)
            self._layout_screen = screen
            screen.availableGeometryChanged.connect(self.reposition)
        area = screen.availableGeometry()
        chat_selected = self.is_selected(self.chat)
        showing_transient = (
            (self.clipboard_history is not None and not self.clipboard_history.isHidden())
            or (self.screen_panel is not None and not self.screen_panel.isHidden())
            or (self.maintenance is not None and not self.maintenance.isHidden())
        )
        compact_chat = chat_selected and not self.chat.reading_open and not showing_transient
        minimum = QSize(368, max(166 if compact_chat else 252, self._content_height(chat_selected))).boundedTo(area.size())
        self.setMinimumSize(minimum)
        height = 390 if showing_transient else 184 if compact_chat else 316 if chat_selected else 378
        size = (self._preferred_size or QSize(424, height)).expandedTo(minimum)
        storage = self.is_selected(self.storage)
        if storage:
            saved = self.settings.value("storage/size")
            size = saved if isinstance(saved, QSize) and saved.isValid() else QSize(660, 728)
        if target is None or storage:
            size = size.boundedTo(area.size())
            placement = QRect(area.center() - QPoint(size.width() // 2, size.height() // 2), size)
        else:
            placement = anchored_panel(target, area, size)
        if placement.height() < minimum.height():
            self.setMinimumHeight(placement.height())
        if self.geometry() != placement:
            self.setGeometry(placement)

    def _content_height(self, chat_selected: bool) -> int:
        """Return the height the visible controls need without being compressed."""
        layout = self.surface.layout()
        if layout is None:
            return 0
        # Pages ignore their size hints so scrollable tools stay compact. The
        # chat page is not scrollable and must not be squeezed below its minimum.
        needed = layout.minimumSize().height()
        if chat_selected and not self.pages.isHidden():
            needed += self.chat.minimumSizeHint().height()
        return needed

    def _remember_size(self) -> None:
        if self.is_selected(self.storage):
            self.settings.setValue("storage/size", self.size())
            return
        self._preferred_size = self.size()
        self.settings.setValue("command_center_size", self._preferred_size)
        self.reposition()

    def resizeEvent(self, event: QResizeEvent) -> None:
        super().resizeEvent(event)
        if hasattr(self, "resize_grip"):
            grip = self.resize_grip
            grip.resize(grip.sizeHint())
            grip.move(self.width() - grip.width() - 3, self.height() - grip.height() - 3)
            grip.raise_()

    def _run_status_action(self) -> None:
        if self._status_callback is not None:
            self._status_callback()

    def show_status(self, message: str, *, action: tuple[str, Callable[[], None]] | None = None) -> None:
        self.voice_status.setText(message)
        self.voice_status.setVisible(bool(message))
        label, self._status_callback = action if action is not None else ("", None)
        self.status_action.setText(label)
        self.status_action.setVisible(self._status_callback is not None)

    def show_clarification(
        self, pending: PendingRequest | None, choose: Callable[[str, str], None],
    ) -> None:
        while self.question_buttons.count():
            item = self.question_buttons.takeAt(0)
            button = item.widget() if item is not None else None
            if button is not None:
                button.hide()
                button.deleteLater()
        self.question_banner.setVisible(pending is not None)
        if pending is None:
            self._refit_clarification()
            return
        self.question_prompt.setText("\n".join((pending.question, *pending.detail)))
        for label in pending.actions:
            option = QPushButton(label, self.question_banner)
            option.clicked.connect(lambda _checked=False, action=label, token=pending.token: choose(token, action))
            self.question_buttons.addWidget(option)
            option.show()
        self.question_buttons.addStretch()
        self._refit_clarification()

    def _refit_clarification(self) -> None:
        if self.isVisible() and self.pages.currentWidget() is self.chat:
            self.reposition()

    def show_result(self, response: str, *, recoverable: bool, citation: Citation | None = None) -> None:
        self.select(self.chat)
        self.show_status("")
        self.chat.show_orb_result(response, recoverable=recoverable, citation=citation)

    def show_screen(self, mode: Mode, source: str = "", question: str = "") -> None:
        target = None
        if source == "window":
            from luma.screen import front_window
            try:
                target = front_window()
            except (ImportError, AttributeError, RuntimeError, OSError):
                pass
        self.select(self.chat)
        if self.screen_panel is None:
            from luma.gui.screen_panel import ScreenPanel

            self.screen_panel = ScreenPanel(self.settings, self.surface)
            self.screen_panel.back_requested.connect(lambda: self.select(self.chat))
            self.screen_panel.job_finished.connect(self.job_finished.emit)
            self.screen_panel.activity.connect(lambda stage, count: self.activity.emit("screen", stage, count))
            layout = self.surface.layout()
            assert isinstance(layout, QVBoxLayout)
            layout.addWidget(self.screen_panel, 1)
        self.pages.hide()
        self._apply_floating()
        self.show_status("")
        self.screen_panel.show()
        self.screen_panel.begin(mode, question=question)
        self.present()
        self.screen_panel.use_source(source, target)

    def show_maintenance(self, mode: MaintenanceMode) -> None:
        panel = self.maintenance
        if mode == "preview" and panel is not None and not panel.isHidden() and panel.mode != "updates":
            if panel.plan is None and not panel.busy:
                panel.review_selection()
            self.present()
            return
        self.select(self.chat)
        if panel is None:
            from luma.gui.maintenance_panel import MaintenancePanel

            panel = self.maintenance = MaintenancePanel(self.surface)
            panel.back_requested.connect(lambda: self.select(self.chat))
            panel.job_finished.connect(self.job_finished.emit)
            layout = self.surface.layout()
            assert isinstance(layout, QVBoxLayout)
            layout.addWidget(panel, 1)
        self.pages.hide()
        self._apply_floating()
        self.show_status("")
        panel.show()
        panel.begin(mode)
        self.present()

    def review_desktop(self, plan: Plan) -> None:
        """Open the full list of a proposed Desktop plan; approving here asks once more."""
        self.show_maintenance("desktop")
        if self.maintenance is not None:
            self.maintenance.review_plan(plan)

    def dismiss_maintenance(self) -> None:
        if self.maintenance is not None and not self.maintenance.isHidden():
            self.maintenance.clear()
            self.maintenance.hide()
            self.pages.show()
            self._apply_floating()
            self.reposition()

    def dismiss_screen(self) -> None:
        if self.screen_panel is not None and not self.screen_panel.isHidden():
            self.screen_panel.clear()
            self.screen_panel.hide()
            self.pages.show()
            self._apply_floating()
            self.reposition()

    def _ensure_clipboard_history(self) -> ClipboardHistoryPanel:
        if self.clipboard_history is None:
            from luma.gui.clipboard_history import ClipboardHistoryPanel

            panel = ClipboardHistoryPanel(self.settings, self.surface)
            panel.hide()
            panel.back_requested.connect(lambda: self.select(self.chat))
            panel.job_finished.connect(self.job_finished.emit)
            panel.image_requested.connect(self._use_history_image)
            panel.import_finished.connect(self._clipboard_image_ready)
            layout = self.surface.layout()
            assert isinstance(layout, QVBoxLayout)
            layout.addWidget(panel, 1)
            self.clipboard_history = panel
        return self.clipboard_history

    def show_clipboard_history(self, query: str = "") -> None:
        panel = self._ensure_clipboard_history()
        if panel.isHidden():
            self.select(self.chat)
            self.pages.hide()
            self._apply_floating()
            panel.show()
        self.show_status("")
        self.present()
        panel.show_history(query)

    def dismiss_clipboard_history(self) -> None:
        panel = self.clipboard_history
        if panel is not None and not panel.isHidden():
            panel.dismiss()
            panel.hide()
            self.pages.show()
            self._apply_floating()
            self.reposition()

    def _use_history_image(self, image: ClipboardImage) -> None:
        self.select(self.converter)
        self._clipboard_heic = False
        self._clipboard_image_ready(image, "")

    def _import_clipboard_image(self, *, explicit: bool) -> None:
        if self._clipboard_heic and self.converter.format.findText("HEIC") < 0:
            self._clipboard_heic = False
            self.show_status("A working local HEIC encoder is unavailable. Choose another format in Converter.")
            return
        if self._clipboard_heic and self.converter.files.count():
            self.show_status("Finish or remove the existing queue before importing a clipboard image for HEIC.")
            return
        if self.converter.busy or not self._ensure_clipboard_history().import_image(explicit=explicit):
            self.show_status("Wait for the current job before importing a clipboard image.")
            return
        self.show_status("Reading the current clipboard image…")

    def _clipboard_image_ready(self, image: ClipboardImage | None, error: str) -> None:
        if not self.isVisible() or not self.is_selected(self.converter):
            self._clipboard_heic = False
            return
        if image is None:
            self.show_status(error or "The clipboard has no supported image.")
        elif self._clipboard_heic and self.converter.files.count():
            self.show_status("The queue changed. Remove its items and paste the clipboard image again.")
        elif self.converter.add_clipboard_image(image, heic=self._clipboard_heic):
            self._clipboard_heic = False
            self.show_status("Clipboard image added. Review the destination and select Convert.")
        else:
            self.show_status("The Converter is busy or the requested format is unavailable.")

    def _appearance_settings(self) -> QWidget:
        page = QWidget()
        layout = QVBoxLayout(page)
        form = QFormLayout()
        self.theme = QComboBox()
        self.theme.addItems(["System", "Light", "Dark"])
        self.theme.setAccessibleName("Color theme")
        chosen = str(self.settings.value("command_center_theme", "System"))
        self.theme.setCurrentText(chosen if chosen in ("System", "Light", "Dark") else "System")
        self.theme.currentTextChanged.connect(self._save_theme)
        form.addRow("Color theme", self.theme)
        for key, title, default in (
            ("assistant_on_top", "Keep Assistant on top", True),
            ("tools_on_top", "Keep other tools on top", False),
            ("dismiss_outside", "Dismiss Assistant on outside click", False),
        ):
            option = QCheckBox(title)
            option.setObjectName(key)
            option.setChecked(self.settings.value(key, default, type=bool) is True)
            option.toggled.connect(lambda checked, name=key: self._save_floating(name, checked))
            form.addRow(option)
        platform = QGuiApplication.platformName()
        if platform in {"cocoa", "windows"}:
            shortcut = self.panel_shortcut = QComboBox()
            shortcut.setAccessibleName("Global Open Luma shortcut")
            shortcut.addItem("Off", "")
            prefix = "⌘⇧" if platform == "cocoa" else "Ctrl+Shift+"
            for key in PANEL_KEYS:
                shortcut.addItem(prefix + key, key)
            saved = self.settings.value(PANEL_SHORTCUT, "", type=str)
            shortcut.setCurrentIndex(max(0, shortcut.findData(saved)))
            shortcut.activated.connect(lambda _index: self.panel_shortcut_requested.emit(shortcut.currentData()))
            form.addRow("Open Luma globally", shortcut)
            self.panel_shortcut_status = QLabel("That shortcut is unavailable. Choose another.")
            self.panel_shortcut_status.setWordWrap(True)
            self.panel_shortcut_status.hide()
            form.addRow(self.panel_shortcut_status)
            selection = QComboBox()
            selection.setAccessibleName("Summarize selection shortcut")
            selection.addItem("Off", "")
            for key in KEYS:
                selection.addItem(prefix + key, key)
            selected = self.settings.value(SHORTCUT_KEY, "", type=str)
            selection.setCurrentIndex(max(0, selection.findData(selected)))
            selection.activated.connect(lambda _index: self.selection_shortcut_requested.emit(selection.currentData()))
            form.addRow("Summarize selection", selection)
        layout.addLayout(form)
        layout.addStretch()
        return page

    def _island_settings(self) -> QWidget:
        """The Dynamic Island on a Mac, or the status overlay at the top edge on Windows."""
        page = QWidget()
        form = QFormLayout(page)
        mac = QGuiApplication.platformName() == "cocoa"
        overlay = self.island_toggle = QCheckBox("Show the Dynamic Island" if mac else "Show the status overlay")
        enabled = island_enabled(self.settings)
        overlay.setChecked(enabled)
        overlay.setToolTip("Shows what Luma is doing, short results, and questions that need your approval.")
        overlay.toggled.connect(lambda value: self._save_overlay_option(PILL_ENABLED, value))
        form.addRow(overlay)
        options = []
        activity = QCheckBox("Show Luma task activity")
        activity.setChecked(self.settings.value(TASKS, True, type=bool) is True)
        activity.toggled.connect(lambda value: self._save_overlay_option(TASKS, value))
        media = QCheckBox("Show Now Playing")
        media.setChecked(self.settings.value(MEDIA, True, type=bool) is True)
        media.toggled.connect(lambda value: self._save_overlay_option(MEDIA, value))
        options.extend((activity, media))
        fallback = QCheckBox("Also on displays without a notch" if mac else "Follow Luma to external displays")
        fallback.setChecked(island_without_notch(self.settings))
        fallback.toggled.connect(lambda value: self._save_overlay_option(PILL_WITHOUT_NOTCH, value))
        options.append(fallback)
        previews = QCheckBox("Show answers in the island")
        previews.setToolTip("Up to three lines of each answer. The island stays visible over other apps and "
                            "during screen sharing.")
        previews.setChecked(self.settings.value(PILL_PUBLIC_RESULTS, False, type=bool) is True)
        previews.toggled.connect(lambda value: self._save_overlay_option(PILL_PUBLIC_RESULTS, value))
        options.append(previews)
        for option in options:
            option.setEnabled(enabled)
            overlay.toggled.connect(option.setEnabled)
            form.addRow(option)
        controls = QCheckBox("Show playback controls")
        controls.setChecked(self.settings.value(CONTROLS, True, type=bool) is True)
        controls.toggled.connect(lambda value: self._save_overlay_option(CONTROLS, value))
        form.addRow(controls)
        pause = QComboBox()
        for duration in PAUSE_OPTIONS:
            pause.addItem(f"{duration} seconds" if duration else "Hide immediately", duration)
        pause.setCurrentIndex(max(0, pause.findData(self.settings.value(PAUSE_SECONDS, 10, type=int))))
        pause.currentIndexChanged.connect(lambda _index: self._save_overlay_option(PAUSE_SECONDS, pause.currentData()))
        form.addRow("When paused", pause)
        playback_options = [controls, pause]
        if mac:
            spotify = QCheckBox("Connect Spotify desktop")
            spotify.setChecked(self.settings.value(SPOTIFY, False, type=bool) is True)
            spotify.setToolTip("macOS asks for Automation access so Luma can read and control Spotify playback.")
            spotify.toggled.connect(lambda value: self._save_overlay_option(SPOTIFY, value))
            form.addRow(spotify)
            playback_options.append(spotify)
        browser = QCheckBox("Connect browser playback")
        browser.setChecked(self.settings.value(BROWSER, False, type=bool) is True)
        browser.setToolTip("Pair the optional browser extension to show playback from supported sites on this device.")
        browser.toggled.connect(lambda value: self._save_overlay_option(BROWSER, value))
        form.addRow(browser)
        playback_options.append(browser)
        copy = QPushButton("Copy browser pairing code")
        copy.clicked.connect(lambda: QApplication.clipboard().setText(pairing_code(self.settings)))
        form.addRow(copy)

        def update_playback_settings() -> None:
            availability = overlay.isChecked() and media.isChecked()
            for option in playback_options:
                option.setEnabled(availability)
            copy.setEnabled(availability and browser.isChecked())
            previews.setEnabled(overlay.isChecked() and activity.isChecked())

        for option in (overlay, media, browser, activity):
            option.toggled.connect(update_playback_settings)
        update_playback_settings()
        note = QLabel("Playback stays on this device. Expand the island to see a track or to use the available controls.")
        note.setWordWrap(True)
        form.addRow(note)
        return page

    def set_panel_shortcut(self, key: str, failed: bool) -> None:
        if self.panel_shortcut is not None and self.panel_shortcut_status is not None:
            self.panel_shortcut.setCurrentIndex(max(0, self.panel_shortcut.findData(key)))
            self.panel_shortcut_status.setVisible(failed)

    def _save_overlay_option(self, key: str, value: bool | int) -> None:
        self.settings.setValue(key, value)
        self.appearance_changed.emit()

    def _transcription_settings(self) -> QWidget:
        page = QWidget()
        form = QFormLayout(page)
        transcription_language = QComboBox()
        transcription_language.setAccessibleName("Transcription language")
        for name, code in (("Automatic", ""), ("English", "en"), ("Deutsch", "de")):
            transcription_language.addItem(name, code)
        available_language = transcription_language.findData(self.settings.value(TRANSCRIPTION_LANGUAGE_KEY, ""))
        transcription_language.setCurrentIndex(max(0, available_language))
        transcription_language.currentIndexChanged.connect(
            lambda _index: self.settings.setValue(TRANSCRIPTION_LANGUAGE_KEY, transcription_language.currentData())
        )
        form.addRow("Transcription language", transcription_language)
        return page

    def _sound_settings(self) -> QWidget:
        page = QWidget()
        form = QFormLayout(page)
        if self.feedback is not None:
            self._add_feedback_settings(form, self.feedback)
        return page

    def _add_feedback_settings(self, form: QFormLayout, feedback: InteractionFeedback) -> None:
        def save(key: str, value: int | bool) -> None:
            feedback.settings.setValue(f"feedback/{key}", value)
            feedback.settings_changed()

        options = {}
        for key, label, default in (
            ("sounds", "Interaction sounds", True), ("quiet", "Quiet mode (mute sounds)", False),
            ("haptics", "Trackpad haptics", True),
        ):
            option = QCheckBox(label)
            option.setChecked(feedback.enabled(key, default))
            option.toggled.connect(lambda checked, setting=key: save(setting, checked))
            if key == "haptics":
                option.setEnabled(QGuiApplication.platformName() == "cocoa")
            options[key] = (option, default)
            form.addRow(option)

        volume = QSlider(Qt.Orientation.Horizontal)
        volume.setAccessibleName("Interaction sound volume")
        volume.setRange(0, 100)
        volume.setValue(feedback.volume)
        volume.valueChanged.connect(lambda level: save("volume", level))
        form.addRow("Sound volume", volume)

        events = QComboBox()
        events.setAccessibleName("Sound event")
        for cue, label in CUE_LABELS.items():
            events.addItem(label, cue.value)
        enabled = QCheckBox("Enabled")
        preview = QPushButton("Preview")
        message = QLabel()
        message.setWordWrap(True)
        message.setVisible(False)

        def selected() -> Cue:
            return Cue(events.currentData())

        def show_message(text: str) -> None:
            message.setText(text)
            message.setVisible(bool(text))

        def refresh_event() -> None:
            blocked = enabled.blockSignals(True)
            enabled.setChecked(feedback.cue_enabled(selected()))
            enabled.blockSignals(blocked)

        def refresh_preview(cue: Cue | None) -> None:
            preview.setText("Stop" if cue is selected() else "Preview")

        def change_event(_index: int) -> None:
            feedback.stop()
            show_message("")
            refresh_event()

        def restore() -> None:
            feedback.restore_sound_defaults()
            for key, (box, default) in options.items():
                blocked = box.blockSignals(True)
                box.setChecked(feedback.enabled(key, default))
                box.blockSignals(blocked)
            blocked = volume.blockSignals(True)
            volume.setValue(feedback.volume)
            volume.blockSignals(blocked)
            refresh_event()

        events.currentIndexChanged.connect(change_event)
        enabled.toggled.connect(lambda checked: save(f"events/{selected().value}", checked))
        preview.clicked.connect(lambda: (show_message(""), feedback.preview(selected())))
        feedback.preview_changed.connect(refresh_preview)
        feedback.preview_message.connect(show_message)
        feedback.preferences_changed.connect(message.hide)
        actions = QHBoxLayout()
        actions.addWidget(events, 1)
        actions.addWidget(enabled)
        actions.addWidget(preview)
        form.addRow("Sound event", actions)
        form.addRow(message)
        reset = QPushButton("Restore default sounds")
        reset.clicked.connect(restore)
        form.addRow(reset)
        refresh_event()

    def _install_shortcuts(self) -> None:
        QShortcut(QKeySequence(QKeySequence.StandardKey.Find), self).activated.connect(
            lambda: self._focus_assistant(self.chat.search)
        )
        QShortcut(QKeySequence("Ctrl+L"), self).activated.connect(
            lambda: self._focus_assistant(self.chat.question)
        )
        QShortcut(QKeySequence(QKeySequence.StandardKey.New), self).activated.connect(self._new_conversation)
        QShortcut(QKeySequence("Ctrl+."), self).activated.connect(self.cancel_jobs)
        QShortcut(QKeySequence("Escape"), self).activated.connect(self.close)

    def _focus_assistant(self, field: QWidget) -> None:
        self.select(self.chat)
        if field is self.chat.search:
            self.chat.show_history()
        field.setFocus(Qt.FocusReason.ShortcutFocusReason)

    def _new_conversation(self) -> None:
        self.select(self.chat)
        self.chat.new_button.click()

    @property
    def busy(self) -> bool:
        if self.storage.busy:
            return True
        if self.maintenance is not None and self.maintenance.busy:
            return True
        if self.screen_panel is not None and self.screen_panel.busy:
            return True
        if self.clipboard_history is not None and self.clipboard_history.busy:
            return True
        return any(panel.busy for panel in (
            self.converter, self.chat, self.pdf_converter, self.media, self.calendar, self.automations,
            self.files, self.privacy,
        ))

    def cancel_jobs(self) -> None:
        self.storage.cancel()
        self.dismiss_maintenance()
        self.dismiss_screen()
        self.dismiss_clipboard_history()
        if self.clipboard_history is not None:
            self.clipboard_history.shutdown()
        self.chat.talk_button.setDown(False)
        self.voice_cancel_requested.emit()
        self.chat.cancel()
        self.converter.cancel()
        self.pdf_converter.cancel()
        self.media.cancel()
        self.calendar.cancel()
        self.automations.cancel()
        self.files.cancel()
        self.privacy.cancel()

    def open_tool(self, tool: str) -> None:
        if tool.startswith(("window:", "diagnostics:")):
            self.desktop_action_requested.emit(tool)
        elif tool.startswith("selection:"):
            self.selection_requested.emit(tool.removeprefix("selection:"))
        elif tool == "converter":
            self.select(self.converter)
            self._clipboard_heic = False
        elif tool == "clipboard-heic":
            self.select(self.converter)
            self._clipboard_heic = True
            self.present()
            self._import_clipboard_image(explicit=False)
        elif tool == "clipboard-pause":
            self.show_clipboard_history()
            self._ensure_clipboard_history().pause()
        elif tool == "clipboard-resume":
            self.show_clipboard_history()
            self._ensure_clipboard_history().resume()
        elif tool.startswith("clipboard-search:"):
            self.show_clipboard_history(tool.removeprefix("clipboard-search:"))
        elif tool == "maintenance-storage" or tool.startswith("maintenance-storage:"):
            self.storage.request(tool.partition(":")[2] or "all")
            self.select(self.storage)
        elif tool == "maintenance-desktop":
            self.desktop_organize_requested.emit()
        elif tool.startswith("maintenance-"):
            mode = tool.removeprefix("maintenance-")
            for supported in COMMANDS.values():
                if mode == supported:
                    self.show_maintenance(supported)
                    break
        elif tool.startswith("screen-"):
            mode, _, arguments = tool.removeprefix("screen-").partition(":")
            source, _, question = arguments.partition(":")
            if mode in {"extract", "summarize", "visual"}:
                self.show_screen(cast("Mode", mode), source, question)
        elif tool == "calendar-connect":
            self.select(self.calendar)
            self.calendar.start_connect()
        elif tool in ("calendar", "calendar-today", "calendar-tomorrow"):
            self.select(self.calendar)
            if tool != "calendar":
                self.calendar.days.setCurrentIndex(self.calendar.days.findText(tool.removeprefix("calendar-").title()))
                self.calendar.search.clear()
                self.calendar.refresh()
        elif tool.startswith("files:"):
            self.select(self.files)
            self.files.search_for(tool.removeprefix("files:"))
        elif tool in ("index-setup", "index-updated") or tool.startswith(("calendar-add:", "calendar-answer:", "clarification:", "clarification-clear:")):
            # The main window owns the island, so approvals and index changes go through it.
            self.index_tool_requested.emit(tool)
        elif tool.startswith("convert:"):
            _prefix, category, output, raw = tool.split(":", 3)
            self.prepare_conversion(category, output, Path(raw) if raw else None)

    def route_files(self, paths: list[Path], origin: QWidget | None = None) -> None:
        """Send each chosen or dropped file to the Converter category that accepts its content."""
        groups: dict[Category, list[Path]] = {}
        problems: list[str] = []
        for path in paths[:200]:
            try:
                kind = detect(path)
            except UnsupportedFile as error:
                problems.append(str(error))
                continue
            category: Category = "document" if kind.category == "pdf" and origin is self.files else kind.category
            groups.setdefault(category, []).append(path)
        notes: list[str] = []
        targets: list[QWidget] = []
        for category, found in groups.items():
            panel = {"image": self.converter, "pdf": self.pdf_converter, "media": self.media, "document": self.files}[category]
            if panel.busy:
                notes.append(f"{CATEGORY_NAMES[category]} is busy. Add {found[0].name} when it finishes.")
                continue
            targets.append(panel)
            if panel is self.converter:
                self.converter.add_files(found)
            elif panel is self.pdf_converter:
                self.pdf_converter.set_source(found[0])
            elif panel is self.media:
                self.media.set_source(found[0])
            else:
                self.files.open_document(found[0])
            if len(found) > 1 and panel is not self.converter:
                notes.append(f"{CATEGORY_NAMES[category]} takes one file at a time; {found[0].name} is ready.")
        if targets:
            self.select(origin if origin in targets else targets[0])
        if problems:
            more = len(problems) - 1
            notes.insert(0, problems[0] + (f" ({more} more {'file was' if more == 1 else 'files were'} skipped.)" if more else ""))
        elif targets and origin not in targets:
            notes.append(f"Opened {CATEGORY_NAMES[self._category(targets[0])]} for {paths[0].name}.")
        self.show_status(" ".join(notes))

    def _category(self, panel: QWidget) -> Category:
        categories: dict[QWidget, Category] = {self.converter: "image", self.pdf_converter: "pdf", self.media: "media"}
        return categories.get(panel, "document")

    def prepare_conversion(self, category: str, output: str, path: Path | None) -> None:
        """Open the matching Converter category with a requested output, as asked in chat or by voice."""
        from luma.gui.pdf_converter import PdfOperation

        panel: QWidget
        message = ""
        if category == "pdf":
            panel = self.pdf_converter
            self.pdf_converter.operation.setCurrentIndex(self.pdf_converter.operation.findData(PdfOperation.PAGES))
            if output != "PNG":
                message = f"PDF pages are exported as PNG. Convert those images to {output} in Images afterwards."
        elif category == "media":
            panel = self.media
            if not self.media.request_format(output) and self.media.format.count():
                available = ", ".join(self.media.format.itemText(index) for index in range(self.media.format.count()))
                message = f"{output} is not an audio or video output here. Available: {available}."
        elif category == "document":
            panel = self.files
            if output != "TXT":
                message = "Documents can be read and exported as text. Choose Export text after reading."
        else:
            panel = self.converter
            if not self.converter.request_format(output):
                message = f"{output} export is unavailable on this computer. Choose another format."
        self.select(panel)
        if path is not None:
            self.route_files([path], panel)
            if message:
                self.show_status(message)
            return
        if not message:
            message = f"{output} is selected. Drop the file here or choose it with Add files or Browse."
        self.show_status(message)
        self._focus_panel(panel)

    def _focus_panel(self, panel: QWidget) -> None:
        field = {
            self.converter: self.converter.add_button, self.pdf_converter: self.pdf_converter.source,
            self.media: self.media.source, self.files: self.files.query, self.calendar: self.calendar.search,
            self.chat: self.chat.question,
        }.get(panel)
        if field is not None and field.isEnabled():
            field.setFocus(Qt.FocusReason.OtherFocusReason)

    def show_converter(self) -> None:
        self.select(self.converter)
        self.present()

    def _save_theme(self, value: str) -> None:
        self.settings.setValue("command_center_theme", value)
        self._apply_theme()
        self.appearance_changed.emit()

    def changeEvent(self, event: QEvent) -> None:
        super().changeEvent(event)
        if event.type() == QEvent.Type.ActivationChange and self.isVisible() and not self.isActiveWindow():
            self._cancel_held_voice()
            self._apply_floating()
        if getattr(self, "_theme_ready", False):
            if event.type() == QEvent.Type.ApplicationPaletteChange and self.theme.currentText() == "System":
                self._apply_theme()
            elif event.type() == QEvent.Type.ActivationChange:
                self._refresh_display_options()

    def _apply_theme(self) -> None:
        self._theme_ready = False
        mode = self.theme.currentText()
        self._dark = mode == "Dark" or (
            mode == "System" and QApplication.palette().color(QPalette.ColorRole.Window).lightness() < 128
        )
        colors = PanelColors.for_theme(self._dark, self._display_options.high_contrast)
        self.surface.colors = colors
        colors.apply(self)
        self.storage.set_colors(colors)
        self._apply_material()
        self._theme_ready = True

    def _apply_material(self) -> None:
        self.surface.opaque = self._display_options.reduce_transparency or self._display_options.high_contrast
        if self.surface.opaque:
            self._release_backdrop()
        elif self.isVisible():
            if self._backdrop is not None:
                self._backdrop.set_dark(self._dark)
            else:
                self._backdrop = self._attach_backdrop()
        self.surface.native = self._backdrop is not None
        self.surface.update()

    def _attach_backdrop(self) -> MacGlass | WindowsBackdrop | None:
        platform = QGuiApplication.platformName()
        if platform == "cocoa":
            from luma.gui.macos_glass import MacGlass

            return MacGlass.attach(self, PANEL_CORNER_RADIUS, dark=self._dark)
        if platform == "windows":
            from luma.gui.windows_backdrop import WindowsBackdrop

            return WindowsBackdrop.attach(self, dark=self._dark)
        return None

    @property
    def material_backend(self) -> str:
        if self._backdrop is not None:
            return self._backdrop.backend
        return "Qt opaque" if self.surface.opaque else "Qt translucent"

    def _release_backdrop(self) -> None:
        if self._backdrop is not None:
            self._backdrop.detach()
            self._backdrop = None
        self.surface.native = False

    def _refresh_display_options(self) -> None:
        options = system_display_options()
        if options != self._display_options:
            self._display_options = options
            self._apply_theme()
            self.reposition()

    def _save_floating(self, key: str, checked: bool) -> None:
        self.settings.setValue(key, checked)
        self._apply_floating()

    def _apply_floating(self) -> None:
        if not self.isVisible():
            return
        assistant = self.is_selected(self.chat) and not self.pages.isHidden()
        key = "assistant_on_top" if assistant else "tools_on_top"
        pinned = self.settings.value(key, assistant, type=bool) is True
        dismiss = assistant and self.settings.value("dismiss_outside", False, type=bool) is True
        self.floating.apply(pinned, dismiss)
        sync = getattr(self._backdrop, "sync_level", None)
        if sync is not None:
            sync()

    def showEvent(self, event: QShowEvent) -> None:
        super().showEvent(event)
        self._apply_floating()
        if self._stop_display_observer is not None:
            self._stop_display_observer()
        self._stop_display_observer = watch_display_options(self._refresh_display_options)
        self._refresh_display_options()
        self._apply_material()

    def _cancel_held_voice(self) -> None:
        if self.chat.talk_button.isDown():
            self.chat.talk_button.setDown(False)
            self.voice_cancel_requested.emit()

    def hideEvent(self, event: QHideEvent) -> None:
        self.floating.stop()
        self.dismiss_clipboard_history()
        self.dismiss_screen()
        self.dismiss_maintenance()
        if self.chat.result_heading.text() == "Selected content":
            self.chat.orb_result.clear()
            self.chat.clear_orb_result()
        self._clipboard_heic = False
        if self.clipboard_history is not None:
            self.clipboard_history.cancel_image_import()
        self._cancel_held_voice()
        if self._stop_display_observer is not None:
            self._stop_display_observer()
            self._stop_display_observer = None
        self._release_backdrop()
        super().hideEvent(event)

    def closeEvent(self, event: QCloseEvent) -> None:
        restore_focus = self.isActiveWindow()
        super().closeEvent(event)
        self.dismissed.emit()
        parent = self.parentWidget()
        if restore_focus and self.isEnabled() and parent is not None and parent.isVisible():
            parent.activateWindow()
            (self._focus_before or parent).setFocus(Qt.FocusReason.ShortcutFocusReason)
        self._focus_before = None
