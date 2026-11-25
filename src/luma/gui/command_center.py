"""Separate desktop workspace for assistant chat and local tools."""

from __future__ import annotations

from collections.abc import Callable

from PySide6.QtCore import QEvent, Qt, Signal
from PySide6.QtGui import QCloseEvent, QKeySequence, QPalette, QShortcut
from PySide6.QtWidgets import (
    QApplication,
    QCheckBox,
    QComboBox,
    QFormLayout,
    QHBoxLayout,
    QLabel,
    QListWidget,
    QMainWindow,
    QSlider,
    QTabWidget,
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
from luma.gui.pdf_converter import PdfConverterPanel
from luma.gui.privacy_settings import PrivacySettings
from luma.memory.personal import PersonalMemory
from luma.paths import application_settings


class CommandCenter(QMainWindow):
    job_finished = Signal()

    def __init__(
        self, parent: QWidget | None = None, *, automations: AutomationManager | None = None,
        configure_folders: Callable[[], None] | None = None,
    ) -> None:
        super().__init__(parent, Qt.WindowType.Window)
        self.setWindowTitle("Luma Assistant — Command Center")
        self.settings = application_settings()
        self.setMinimumSize(620, 480)
        available = self.screen().availableGeometry()
        self.resize(min(980, available.width()), min(700, available.height()))
        self.move(
            available.x() + max(0, (available.width() - self.width()) // 2),
            available.y() + max(0, (available.height() - self.height()) // 2),
        )

        shell = QWidget(self)
        shell.setObjectName("commandShell")
        self.setCentralWidget(shell)
        outer = QVBoxLayout(shell)
        outer.setSpacing(14)
        outer.setContentsMargins(24, 20, 24, 20)

        header = QHBoxLayout()
        title = QLabel("Luma")
        title.setObjectName("appTitle")
        header.addWidget(title)
        header.addStretch()
        outer.addLayout(header)

        self.tabs = QTabWidget(self)
        memory = PersonalMemory()
        self.chat = ChatPanel(self, memory=memory, open_tool=self.open_tool)
        self.tabs.addTab(self.chat, "Assistant")
        self.converter = ImageConverterPanel(self)
        self.tabs.addTab(self.converter, "Converter")
        self.pdf_converter = PdfConverterPanel(self)
        self.tabs.addTab(self.pdf_converter, "PDF")
        self.media = MediaConverterPanel(self)
        self.tabs.addTab(self.media, "Media")
        self.calendar = CalendarPanel(self)
        self.tabs.addTab(self.calendar, "Calendar")
        self.automations = automations if automations is not None else AutomationManager(self)
        self.files = FilesPanel(self.automations.index, self, configure=configure_folders)
        self.tabs.insertTab(self.tabs.indexOf(self.calendar), self.files, "Files")
        self.tabs.addTab(AutomationsPanel(self.automations, self), "Automations")
        self.tabs.addTab(PrivacySettings(self.chat, memory), "Privacy")
        self.cloud = CloudSettings(self)
        self.tabs.addTab(self.cloud, "Integrations")
        self.tabs.addTab(self._appearance_settings(), "Settings")
        self.chat.job_finished.connect(self.job_finished)
        self.converter.job_finished.connect(self.job_finished)
        self.pdf_converter.job_finished.connect(self.job_finished)
        self.media.job_finished.connect(self.job_finished)
        self.calendar.job_finished.connect(self.job_finished)
        self.automations.finished.connect(self.job_finished)
        self.files.job_finished.connect(self.job_finished)
        self.cloud.job_finished.connect(self.job_finished)
        workspace = QHBoxLayout()
        workspace.setSpacing(14)
        self.navigation = QListWidget()
        self.navigation.setObjectName("sectionNavigation")
        self.navigation.setAccessibleName("Command center sections")
        self.navigation.setFixedWidth(146)
        self.navigation.setSpacing(3)
        for index in range(self.tabs.count()):
            self.navigation.addItem(self.tabs.tabText(index))
        self.tabs.tabBar().hide()
        self.navigation.currentRowChanged.connect(self.tabs.setCurrentIndex)
        self.tabs.currentChanged.connect(self.navigation.setCurrentRow)
        self.navigation.setCurrentRow(self.tabs.currentIndex())
        workspace.addWidget(self.navigation)
        workspace.addWidget(self.tabs, 1)
        outer.addLayout(workspace, 1)

        self._install_shortcuts()
        self._theme_ready = False
        self._apply_theme()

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

    def _focus_assistant(self, field: QWidget) -> None:
        self.tabs.setCurrentWidget(self.chat)
        field.setFocus(Qt.FocusReason.ShortcutFocusReason)

    def _new_conversation(self) -> None:
        self.tabs.setCurrentWidget(self.chat)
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
            self.show_converter()
        elif tool in ("calendar", "calendar-tomorrow"):
            self.tabs.setCurrentWidget(self.calendar)
            if tool == "calendar-tomorrow":
                self.calendar.days.setCurrentIndex(0)
                self.calendar.search.clear()
                self.calendar.refresh()

    def show_converter(self) -> None:
        self.tabs.setCurrentWidget(self.converter)
        self.show()
        self.raise_()
        self.activateWindow()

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
        if self.contrast.isChecked():
            background = panel = field = "#000000" if dark else "#ffffff"
            text = edge = "#ffffff" if dark else "#000000"
            focus = "#ffd45d" if dark else "#1546a2"
        self.setStyleSheet(f"""
            QWidget {{ color: {text}; }}
            QWidget#commandShell {{ background-color: {background}; }}
            QListWidget#sectionNavigation, QTabWidget::pane {{
                background: {panel}; border: 1px solid {edge}; border-radius: 18px;
            }}
            QListWidget#sectionNavigation::item {{
                border: 1px solid transparent; border-radius: 8px; padding: 7px 8px;
            }}
            QListWidget#sectionNavigation::item:selected {{
                background: {field}; color: {text}; border-color: {focus};
            }}
            QLabel#appTitle {{ font-size: 28px; font-weight: 700; }}
            QLabel#sectionHeading {{ font-size: 20px; font-weight: 600; }}
            QLabel#dropArea {{
                border: 2px dashed {edge}; border-radius: 16px;
                background: {panel}; padding: 18px;
            }}
            QLineEdit, QListWidget, QPlainTextEdit, QTextBrowser, QDoubleSpinBox, QSpinBox, QComboBox {{
                background-color: {field}; border: 1px solid {edge};
                border-radius: 9px; padding: 7px; selection-background-color: #255aa0;
                selection-color: #ffffff;
            }}
            QPushButton {{
                background-color: {field}; border: 1px solid {edge};
                border-radius: 10px; padding: 9px 14px;
            }}
            QPushButton:hover {{ border-color: {focus}; }}
            QPushButton:focus, QLineEdit:focus, QListWidget:focus, QTextBrowser:focus,
            QDoubleSpinBox:focus, QSpinBox:focus, QComboBox:focus, QCheckBox:focus {{
                border: 2px solid {focus};
            }}
            QPushButton:disabled {{ color: #888b92; }}
            QTabBar::tab {{
                background: {panel}; padding: 9px 16px;
                border-radius: 9px; margin-right: 4px;
            }}
            QTabBar::tab:selected, QTabBar::tab:focus {{ border: 1px solid {focus}; }}
        """)
        self._theme_ready = True

    def closeEvent(self, event: QCloseEvent) -> None:
        self.chat.speech.stop()
        # Keep background workers alive when users hide the command center.
        if self.busy:
            self.hide()
            event.ignore()
            return
        super().closeEvent(event)
