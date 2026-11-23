"""Separate full-size desktop command center.

The converter is functional here. Conversation and calendar panels will be
implemented in later milestones, rather than simulating unsupported actions.
"""

from __future__ import annotations

from PySide6.QtCore import QEvent, Qt, QSettings
from PySide6.QtGui import QCloseEvent, QPalette
from PySide6.QtWidgets import (
    QComboBox,
    QFrame,
    QHBoxLayout,
    QLabel,
    QMainWindow,
    QTabWidget,
    QVBoxLayout,
    QWidget,
)

from luma.gui.converter import ImageConverterPanel
from luma.paths import APPLICATION_NAME


class CommandCenter(QMainWindow):
    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent, Qt.WindowType.Window)
        self.setWindowTitle("Luma Assistant — Command Center")
        self.resize(980, 700)
        self.setMinimumSize(620, 480)

        shell = QWidget(self)
        self.setCentralWidget(shell)
        outer = QVBoxLayout(shell)
        outer.setSpacing(14)
        outer.setContentsMargins(24, 20, 24, 20)

        header = QHBoxLayout()
        title = QLabel("Luma")
        title.setObjectName("appTitle")
        header.addWidget(title)
        header.addStretch()
        header.addWidget(QLabel("Appearance"))
        self.theme = QComboBox()
        self.theme.addItems(["System", "Light", "Dark"])
        header.addWidget(self.theme)
        outer.addLayout(header)

        self.tabs = QTabWidget(self)
        intro = QFrame()
        intro.setObjectName("glassPanel")
        overview = QVBoxLayout(intro)
        heading = QLabel("Your local desktop assistant")
        heading.setObjectName("sectionHeading")
        overview.addWidget(heading)
        explanation = QLabel(
            "Use the animated orb for voice commands, calculations, file search, "
            "and weather. Choose Converter to process images entirely on this machine. "
            "Conversational AI and calendar integrations are coming in later milestones."
        )
        explanation.setWordWrap(True)
        explanation.setAlignment(Qt.AlignmentFlag.AlignTop)
        overview.addWidget(explanation)
        overview.addStretch()
        self.tabs.addTab(intro, "Overview")
        self.converter = ImageConverterPanel(self)
        self.tabs.addTab(self.converter, "Converter")
        outer.addWidget(self.tabs)

        self.settings = QSettings(APPLICATION_NAME, APPLICATION_NAME)
        chosen = str(self.settings.value("command_center_theme", "System"))
        self.theme.setCurrentText(chosen if chosen in ("System", "Light", "Dark") else "System")
        self.theme.currentTextChanged.connect(self._set_theme)
        self._theme_ready = False
        self._apply_theme()

    @property
    def busy(self) -> bool:
        return self.converter.busy

    def show_converter(self) -> None:
        self.tabs.setCurrentWidget(self.converter)
        self.show()
        self.raise_()
        self.activateWindow()

    def _set_theme(self, theme: str) -> None:
        self.settings.setValue("command_center_theme", theme)
        self._apply_theme()

    def changeEvent(self, event: QEvent) -> None:
        super().changeEvent(event)
        if (event.type() == QEvent.Type.PaletteChange
                and getattr(self, "_theme_ready", False)
                and self.theme.currentText() == "System"):
            self._apply_theme()

    def _apply_theme(self) -> None:
        self._theme_ready = False
        mode = self.theme.currentText()
        dark = mode == "Dark" or (
            mode == "System" and self.palette().color(QPalette.ColorRole.Window).lightness() < 128
        )
        background = "#151821" if dark else "#f0f3f9"
        panel = "rgba(255,255,255,18)" if dark else "rgba(255,255,255,210)"
        text = "#f5f6fc" if dark else "#171a24"
        edge = "rgba(255,255,255,42)" if dark else "rgba(44,55,75,35)"
        field = "#2a2e39" if dark else "#ffffff"
        self.setStyleSheet(f"""
            QMainWindow, QWidget {{ background-color: {background}; color: {text}; }}
            QFrame#glassPanel, QTabWidget::pane {{
                background: {panel}; border: 1px solid {edge}; border-radius: 18px;
            }}
            QLabel#appTitle {{ font-size: 28px; font-weight: 700; }}
            QLabel#sectionHeading {{ font-size: 20px; font-weight: 600; }}
            QLabel#dropArea {{
                border: 2px dashed {edge}; border-radius: 16px;
                background: {panel}; padding: 18px;
            }}
            QLineEdit, QListWidget, QPlainTextEdit, QDoubleSpinBox, QComboBox {{
                background-color: {field}; border: 1px solid {edge};
                border-radius: 9px; padding: 7px;
            }}
            QPushButton {{
                background-color: {field}; border: 1px solid {edge};
                border-radius: 10px; padding: 9px 14px;
            }}
            QPushButton:hover {{ border-color: #6899d8; }}
            QPushButton:disabled {{ color: #888b92; }}
            QTabBar::tab {{
                background: {panel}; padding: 9px 16px;
                border-radius: 9px; margin-right: 4px;
            }}
            QTabBar::tab:selected {{ border: 1px solid #6899d8; }}
        """)
        self._theme_ready = True

    def closeEvent(self, event: QCloseEvent) -> None:
        # Keep the conversion worker alive when users hide the command center.
        if self.converter.busy:
            self.hide()
            event.ignore()
            return
        super().closeEvent(event)
