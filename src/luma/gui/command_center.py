"""Orb-connected desktop workspace for assistant chat and local tools."""

from __future__ import annotations

from collections.abc import Callable

from PySide6.QtCore import QEvent, QPoint, QRect, QSize, Qt, Signal
from PySide6.QtGui import (
    QCloseEvent,
    QGuiApplication,
    QKeySequence,
    QPalette,
    QScreen,
    QShortcut,
)
from PySide6.QtWidgets import (
    QApplication,
    QCheckBox,
    QComboBox,
    QFormLayout,
    QHBoxLayout,
    QLabel,
    QMainWindow,
    QScrollArea,
    QSizePolicy,
    QSlider,
    QStackedWidget,
    QStyle,
    QToolButton,
    QVBoxLayout,
    QWidget,
)

from luma.gui.automations import AutomationManager, AutomationsPanel
from luma.gui.calendar_panel import CalendarPanel
from luma.gui.chat_panel import ChatPanel
from luma.gui.cloud_settings import CloudSettings
from luma.gui.converter import ImageConverterPanel
from luma.gui.files_panel import FilesPanel
from luma.gui.media_converter import MediaConverterPanel
from luma.gui.panel_position import anchored_panel
from luma.gui.pdf_converter import PdfConverterPanel
from luma.gui.privacy_settings import PrivacySettings
from luma.memory.personal import PersonalMemory
from luma.paths import application_settings


class CommandCenter(QMainWindow):
    job_finished = Signal()
    dismissed = Signal()
    recover_file = Signal()

    def __init__(
        self, parent: QWidget | None = None, *, automations: AutomationManager | None = None,
        configure_folders: Callable[[], None] | None = None, anchor: QWidget | None = None,
    ) -> None:
        super().__init__(parent, Qt.WindowType.Tool | Qt.WindowType.FramelessWindowHint)
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground)
        self.setWindowTitle("Luma Assistant")
        self.setAccessibleName("Luma Assistant panel")
        self.settings = application_settings()
        self.anchor = anchor
        self._layout_screen: QScreen | None = None
        self._focus_before: QWidget | None = None
        self.expanded = False

        shell = QWidget(self)
        shell.setObjectName("commandShell")
        self.setCentralWidget(shell)
        outer = QVBoxLayout(shell)
        outer.setSpacing(10)
        outer.setContentsMargins(14, 10, 14, 14)

        header = QHBoxLayout()
        title = QLabel("Luma")
        title.setObjectName("appTitle")
        header.addWidget(title)
        self.navigation = QComboBox()
        self.navigation.setAccessibleName("Choose a Luma tool")
        header.addWidget(self.navigation)
        header.addStretch()
        self.expand_button = QToolButton()
        self.expand_button.clicked.connect(self.toggle_expanded)
        header.addWidget(self.expand_button)
        close_button = QToolButton()
        close_button.setIcon(self.style().standardIcon(QStyle.StandardPixmap.SP_TitleBarCloseButton))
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
        outer.addWidget(self.voice_status)

        self.pages = QStackedWidget()
        self.pages.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Ignored)
        self._page_ids: dict[QWidget, int] = {}
        memory = PersonalMemory()
        self.chat = ChatPanel(self, memory=memory, open_tool=self.open_tool)
        self.converter = ImageConverterPanel(self)
        self.pdf_converter = PdfConverterPanel(self)
        self.media = MediaConverterPanel(self)
        self.calendar = CalendarPanel(self)
        self.automations = automations if automations is not None else AutomationManager(self)
        self.files = FilesPanel(self.automations.index, self, configure=configure_folders)
        self.cloud = CloudSettings(self)
        for name, panel in (
            ("Assistant", self.chat), ("Converter", self.converter), ("PDF", self.pdf_converter),
            ("Media", self.media), ("Files", self.files), ("Calendar", self.calendar),
            ("Automations", AutomationsPanel(self.automations, self)), ("Privacy", PrivacySettings(self.chat, memory)),
            ("Integrations", self.cloud), ("Settings", self._appearance_settings()),
        ):
            self._add_page(name, panel)
        self.navigation.currentIndexChanged.connect(self.pages.setCurrentIndex)
        self.pages.currentChanged.connect(self._page_changed)
        outer.addWidget(self.pages, 1)
        self.chat.recover_file.connect(self.recover_file)
        self.chat.job_finished.connect(self.job_finished)
        self.converter.job_finished.connect(self.job_finished)
        self.pdf_converter.job_finished.connect(self.job_finished)
        self.media.job_finished.connect(self.job_finished)
        self.calendar.job_finished.connect(self.job_finished)
        self.automations.finished.connect(self.job_finished)
        self.files.job_finished.connect(self.job_finished)
        self.cloud.job_finished.connect(self.job_finished)
        self._install_shortcuts()
        self._theme_ready = False
        self._apply_theme()
        self._update_expand_button()
        self.reposition()

    def _add_page(self, name: str, panel: QWidget) -> None:
        widget = panel
        if panel is not self.chat:
            # Longer tools can scroll without forcing the compact panel to grow.
            scroll = QScrollArea()
            scroll.setObjectName("toolScroll")
            scroll.setFrameShape(QScrollArea.Shape.NoFrame)
            scroll.setWidgetResizable(True)
            scroll.setWidget(panel)
            for form in panel.findChildren(QFormLayout):
                form.setRowWrapPolicy(QFormLayout.RowWrapPolicy.WrapLongRows)
            widget = scroll
        self._page_ids[panel] = self.pages.addWidget(widget)
        self.navigation.addItem(name)

    def select(self, panel: QWidget) -> None:
        self.pages.setCurrentIndex(self._page_ids[panel])

    def _page_changed(self, index: int) -> None:
        self.navigation.setCurrentIndex(index)
        self.reposition()

    def is_selected(self, panel: QWidget) -> bool:
        return self.pages.currentIndex() == self._page_ids[panel]

    def present(self, *, activate: bool = True) -> None:
        if activate and not self.isVisible():
            focused = QApplication.focusWidget()
            parent = self.parentWidget()
            self._focus_before = focused if parent is not None and focused is not None and focused.window() is parent else None
        self.setAttribute(Qt.WidgetAttribute.WA_ShowWithoutActivating, not activate)
        self.reposition()
        self.show()
        self.raise_()
        if activate:
            self.activateWindow()
            if self.is_selected(self.chat):
                self.chat.question.setFocus(Qt.FocusReason.ShortcutFocusReason)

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
        if self.expanded:
            size = QSize(708, 540)
        else:
            size = QSize(424, 316 if self.is_selected(self.chat) else 368)
        if target is None:
            size = size.boundedTo(area.size())
            self.setGeometry(QRect(area.center() - QPoint(size.width() // 2, size.height() // 2), size))
        else:
            self.setGeometry(anchored_panel(target, area, size))

    def toggle_expanded(self) -> None:
        self.expanded = not self.expanded
        self.chat.set_expanded(self.expanded)
        self._update_expand_button()
        self.reposition()

    def _update_expand_button(self) -> None:
        self.expand_button.setIcon(self.style().standardIcon(
            QStyle.StandardPixmap.SP_TitleBarNormalButton if self.expanded else QStyle.StandardPixmap.SP_TitleBarMaxButton
        ))
        label = "Collapse panel" if self.expanded else "Expand panel"
        self.expand_button.setToolTip(label)
        self.expand_button.setAccessibleName(label)

    def show_status(self, message: str) -> None:
        self.voice_status.setText(message)
        self.voice_status.setVisible(bool(message))

    def show_result(self, response: str, *, recoverable: bool) -> None:
        self.select(self.chat)
        self.show_status("")
        self.chat.show_orb_result(response, recoverable=recoverable)

    def _appearance_settings(self) -> QWidget:
        page = QWidget()
        layout = QVBoxLayout(page)
        form = QFormLayout()
        self.theme = QComboBox()
        self.theme.addItems(["System", "Light", "Dark"])
        self.theme.setAccessibleName("Color theme")
        chosen = str(self.settings.value("command_center_theme", "System"))
        self.theme.setCurrentText(chosen if chosen in ("System", "Light", "Dark") else "System")
        self.theme.currentTextChanged.connect(lambda value: self._save_appearance("command_center_theme", value))
        form.addRow("Color theme", self.theme)
        self.opaque = QCheckBox("Use opaque panels")
        self.contrast = QCheckBox("High contrast")
        for key, box in (("command_center_opaque", self.opaque), ("command_center_contrast", self.contrast)):
            box.setChecked(self.settings.value(key, False, type=bool) is True)
            box.toggled.connect(lambda checked, setting=key: self._save_appearance(setting, checked))
            form.addRow(box)
        self.surface_opacity = QSlider(Qt.Orientation.Horizontal)
        self.surface_opacity.setAccessibleName("Panel opacity")
        self.surface_opacity.setRange(35, 100)
        opacity = self.settings.value("command_center_opacity", 80, type=int)
        self.surface_opacity.setValue(opacity if isinstance(opacity, int) else 80)
        self.surface_opacity.valueChanged.connect(
            lambda value: self._save_appearance("command_center_opacity", value)
        )
        form.addRow("Panel opacity", self.surface_opacity)
        speech_language = QComboBox()
        speech_language.setAccessibleName("Read-aloud language")
        for name, locale in (("System", ""), ("English", "en_US"), ("Deutsch", "de_DE")):
            speech_language.addItem(name, locale)
        speech_language.setCurrentIndex(max(0, speech_language.findData(self.settings.value("speech/language", ""))))
        speech_language.currentIndexChanged.connect(
            lambda _index: self.settings.setValue("speech/language", speech_language.currentData())
        )
        form.addRow("Read-aloud language", speech_language)
        layout.addLayout(form)
        layout.addStretch()
        return page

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
        return any(panel.busy for panel in (
            self.converter, self.chat, self.pdf_converter, self.media, self.cloud, self.calendar, self.automations,
            self.files,
        ))

    def cancel_jobs(self) -> None:
        self.chat.speech.stop()
        self.chat.cancel()
        self.converter.cancel()
        self.pdf_converter.cancel()
        self.media.cancel()
        self.calendar.cancel()
        self.automations.cancel()
        self.files.cancel()

    def open_tool(self, tool: str) -> None:
        if tool == "converter":
            self.select(self.converter)
        elif tool in ("calendar", "calendar-tomorrow"):
            self.select(self.calendar)
            if tool == "calendar-tomorrow":
                self.calendar.days.setCurrentIndex(0)
                self.calendar.search.clear()
                self.calendar.refresh()

    def show_converter(self) -> None:
        self.select(self.converter)
        self.present()

    def _save_appearance(self, key: str, value: str | bool | int) -> None:
        self.settings.setValue(key, value)
        self._apply_theme()

    def changeEvent(self, event: QEvent) -> None:
        super().changeEvent(event)
        if (event.type() == QEvent.Type.ApplicationPaletteChange
                and getattr(self, "_theme_ready", False)
                and self.theme.currentText() == "System"):
            self._apply_theme()

    def _apply_theme(self) -> None:
        self._theme_ready = False
        mode = self.theme.currentText()
        dark = mode == "Dark" or (
            mode == "System" and QApplication.palette().color(QPalette.ColorRole.Window).lightness() < 128
        )
        background = "#151821" if dark else "#f0f3f9"
        solid = "#222630" if dark else "#ffffff"
        alpha = round(self.surface_opacity.value() * 2.55)
        panel_rgb = "34,38,48" if dark else "255,255,255"
        panel = solid if self.opaque.isChecked() else f"rgba({panel_rgb},{alpha})"
        text = "#f5f6fc" if dark else "#171a24"
        edge = "rgba(255,255,255,42)" if dark else "rgba(44,55,75,35)"
        field = "#2a2e39" if dark else "#ffffff"
        focus = "#a6d0ff" if dark else "#175ca8"
        accent = "#8fc6ff" if dark else "#175ca8"
        accent_text = "#111d31" if dark else "#ffffff"
        if self.contrast.isChecked():
            background = panel = field = "#000000" if dark else "#ffffff"
            text = edge = "#ffffff" if dark else "#000000"
            focus = "#ffd45d" if dark else "#1546a2"
            accent = focus
        self.setStyleSheet(f"""
            QWidget {{ color: {text}; }}
            QWidget#commandShell {{
                background: {background}; border: 1px solid {edge}; border-radius: 18px;
            }}
            QScrollArea#toolScroll, QScrollArea#toolScroll > QWidget > QWidget {{
                background: transparent; border: none;
            }}
            QLabel#appTitle {{ font-size: 18px; font-weight: 700; }}
            QLabel#sectionHeading {{ font-size: 17px; font-weight: 600; }}
            QLabel#dropArea {{
                border: 2px dashed {edge}; border-radius: 16px;
                background: {panel}; padding: 18px;
            }}
            QLineEdit, QListWidget, QPlainTextEdit, QTextBrowser, QDoubleSpinBox, QSpinBox, QComboBox {{
                background-color: {field}; border: 1px solid {edge};
                border-radius: 9px; padding: 7px; selection-background-color: #255aa0;
                selection-color: #ffffff;
            }}
            QPushButton, QToolButton {{
                background-color: {field}; border: 1px solid {edge};
                border-radius: 8px; padding: 6px 9px;
            }}
            QPushButton:hover {{ border-color: {focus}; }}
            QPushButton[primaryAction="true"]:enabled {{
                background: {accent}; color: {accent_text}; font-weight: 600;
            }}
            QPushButton:focus, QToolButton:focus, QLineEdit:focus, QListWidget:focus, QTextBrowser:focus,
            QDoubleSpinBox:focus, QSpinBox:focus, QComboBox:focus, QCheckBox:focus {{
                border: 2px solid {focus};
            }}
            QPushButton:disabled {{ color: #888b92; }}
        """)
        self._theme_ready = True

    def closeEvent(self, event: QCloseEvent) -> None:
        self.chat.speech.stop()
        restore_focus = self.isActiveWindow()
        super().closeEvent(event)
        self.dismissed.emit()
        parent = self.parentWidget()
        if restore_focus and self.isEnabled() and parent is not None and parent.isVisible():
            parent.activateWindow()
            (self._focus_before or parent).setFocus(Qt.FocusReason.ShortcutFocusReason)
        self._focus_before = None
