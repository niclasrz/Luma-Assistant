"""Shared panel materials and control colors."""

from dataclasses import dataclass

from PySide6.QtCore import QRectF
from PySide6.QtGui import (
    QColor,
    QLinearGradient,
    QPainter,
    QPainterPath,
    QPaintEvent,
    QPalette,
    QPen,
)
from PySide6.QtWidgets import QWidget

PANEL_CORNER_RADIUS = 20


@dataclass(frozen=True)
class PanelColors:
    top: str
    bottom: str
    field: str
    control: str
    border: str
    text: str
    secondary: str
    focus: str
    action: str
    action_text: str

    @classmethod
    def for_theme(cls, dark: bool, contrast: bool) -> "PanelColors":
        if contrast and dark:
            return cls("#000000", "#000000", "#000000", "#111111", "#ffffff",
                       "#ffffff", "#dddddd", "#ffd45d", "#ffd45d", "#000000")
        if contrast:
            return cls("#ffffff", "#ffffff", "#ffffff", "#f5f5f5", "#000000",
                       "#000000", "#373737", "#1546a2", "#1546a2", "#ffffff")
        if dark:
            return cls("#192638", "#101722", "#172130", "#283649", "#566579",
                       "#f4f7ff", "#b2bfd1", "#a9d7ff", "#a0d5ff", "#142130")
        return cls("#fbfdff", "#e1ebf8", "#f8fbff", "#eef4fc", "#9dacc1",
                   "#17263a", "#465871", "#175ca8", "#185da6", "#ffffff")

    def apply(self, widget: QWidget) -> None:
        palette = widget.palette()
        for role, color in (
            (QPalette.ColorRole.WindowText, self.text),
            (QPalette.ColorRole.Text, self.text),
            (QPalette.ColorRole.ButtonText, self.text),
            (QPalette.ColorRole.Base, self.field),
            (QPalette.ColorRole.Button, self.control),
            (QPalette.ColorRole.PlaceholderText, self.secondary),
            (QPalette.ColorRole.Link, self.focus),
            (QPalette.ColorRole.Highlight, self.action),
            (QPalette.ColorRole.HighlightedText, self.action_text),
        ):
            palette.setColor(role, QColor(color))
        widget.setPalette(palette)
        widget.setStyleSheet(f"""
            QWidget {{ color: {self.text}; }}
            QScrollArea#toolScroll, QScrollArea#toolScroll > QWidget > QWidget {{
                background: transparent; border: none;
            }}
            QLabel#appTitle {{ font-size: 18px; font-weight: 700; }}
            QLabel#sectionHeading {{ font-size: 16px; font-weight: 600; }}
            QLabel#voiceStatus {{ color: {self.secondary}; }}
            QLabel#dropArea {{
                border: 1px dashed {self.border}; border-radius: 12px; background: {self.field};
            }}
            QLineEdit, QListWidget, QPlainTextEdit, QTextBrowser, QDoubleSpinBox, QSpinBox, QComboBox {{
                background: {self.field}; border: 1px solid {self.border}; border-radius: 9px;
                padding: 6px; selection-background-color: {self.action}; selection-color: {self.action_text};
            }}
            QComboBox QAbstractItemView {{
                background: {self.field}; selection-background-color: {self.action};
                selection-color: {self.action_text};
            }}
            QPushButton, QToolButton {{
                background: {self.control}; border: 1px solid {self.border};
                border-radius: 8px; padding: 6px 9px;
            }}
            QPushButton:hover, QToolButton:hover, QPushButton:checked, QToolButton:checked {{
                border-color: {self.focus};
            }}
            QPushButton[primaryAction="true"]:enabled {{
                background: {self.action}; color: {self.action_text}; font-weight: 600;
            }}
            QPushButton:focus, QToolButton:focus, QLineEdit:focus, QListWidget:focus, QTextBrowser:focus,
            QPlainTextEdit:focus, QDoubleSpinBox:focus, QSpinBox:focus, QComboBox:focus, QCheckBox:focus {{
                border: 2px solid {self.focus};
            }}
            QPushButton:disabled, QToolButton:disabled {{ color: {self.secondary}; }}
            QScrollBar:vertical {{ background: transparent; width: 10px; margin: 2px; }}
            QScrollBar::handle:vertical {{ background: {self.border}; border-radius: 3px; min-height: 22px; }}
            QScrollBar::add-line:vertical, QScrollBar::sub-line:vertical {{ height: 0px; }}
            QScrollBar::add-page:vertical, QScrollBar::sub-page:vertical {{ background: transparent; }}
        """)


class PanelSurface(QWidget):
    def __init__(self, parent: QWidget) -> None:
        super().__init__(parent)
        self.colors = PanelColors.for_theme(False, False)
        self.native = False
        self.opaque = False
        self.opacity = 80

    def paintEvent(self, event: QPaintEvent) -> None:
        bounds = QRectF(self.rect()).adjusted(0.5, 0.5, -0.5, -0.5)
        painter = QPainter(self)
        try:
            painter.setRenderHint(QPainter.RenderHint.Antialiasing)
            painter.setCompositionMode(QPainter.CompositionMode.CompositionMode_Source)
            painter.fillRect(event.rect(), QColor(0, 0, 0, 0))
            surface = QPainterPath()
            surface.addRoundedRect(bounds, PANEL_CORNER_RADIUS, PANEL_CORNER_RADIUS)
            if self.native:
                # A small tint retains the opacity control while leaving the system material visible.
                tint = QColor(self.colors.top)
                tint.setAlpha(round((self.opacity - 35) * 0.55))
                painter.fillPath(surface, tint)
                return
            gradient = QLinearGradient(bounds.topLeft(), bounds.bottomLeft())
            fill_top, fill_bottom = QColor(self.colors.top), QColor(self.colors.bottom)
            alpha = 255 if self.opaque else min(255, round(206 + self.opacity * 0.49))
            fill_top.setAlpha(alpha)
            fill_bottom.setAlpha(min(255, alpha + 8))
            gradient.setColorAt(0, fill_top)
            gradient.setColorAt(1, fill_bottom)
            painter.fillPath(surface, gradient)
            painter.setCompositionMode(QPainter.CompositionMode.CompositionMode_SourceOver)
            edge = QColor(self.colors.border)
            if not self.opaque:
                edge.setAlpha(120)
            painter.setPen(QPen(edge, 1))
            painter.drawPath(surface)
        finally:
            painter.end()
