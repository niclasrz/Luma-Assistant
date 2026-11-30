"""Shared panel materials and control colors."""

from dataclasses import dataclass
from pathlib import Path

from PySide6.QtCore import QRectF, QTemporaryDir
from PySide6.QtGui import (
    QColor,
    QLinearGradient,
    QPainter,
    QPaintEvent,
    QPalette,
    QPen,
)
from PySide6.QtWidgets import QWidget

from luma.gui.continuous_corners import continuous_path
from luma.gui.typography import HEADING_PT, TITLE_PT

PANEL_CORNER_RADIUS = 20
_CHEVRON = (
    '<svg xmlns="http://www.w3.org/2000/svg" width="12" height="12" viewBox="0 0 12 12">'
    '<path d="M2.5 4.5 6 8l3.5-3.5" fill="none" stroke="{color}" stroke-width="1.6" '
    'stroke-linecap="round" stroke-linejoin="round"/></svg>'
)
_chevrons: QTemporaryDir | None = None


def chevron(color: str) -> str | None:
    """Return a drop-down arrow drawn in the theme's text color."""
    global _chevrons
    if _chevrons is None:
        _chevrons = QTemporaryDir()
    if not _chevrons.isValid():
        return None
    path = Path(_chevrons.path()) / f"chevron-{color.lstrip('#')}.svg"
    try:
        if not path.exists():
            path.write_text(_CHEVRON.format(color=color), encoding="utf-8")
    except OSError:
        return None
    return path.as_posix()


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
        # Leave room for the font's full line height. Layouts and native styles
        # otherwise size some controls below the text they contain.
        line = widget.fontMetrics().height()
        arrow, disabled_arrow = chevron(self.text), chevron(self.secondary)
        arrows = (
            f"QComboBox::down-arrow, QDateTimeEdit::down-arrow {{ image: url(\"{arrow}\"); width: 12px; height: 12px; }}"
            if arrow else ""
        ) + (
            "QComboBox::down-arrow:disabled, QDateTimeEdit::down-arrow:disabled "
            f"{{ image: url(\"{disabled_arrow}\"); }}" if disabled_arrow else ""
        )
        widget.setStyleSheet(f"""
            QWidget {{ color: {self.text}; }}
            QDialog {{ background: {self.bottom}; }}
            QScrollArea#toolScroll, QScrollArea#toolScroll > QWidget > QWidget {{
                background: transparent; border: none;
            }}
            QLabel#appTitle {{ font-size: {TITLE_PT}pt; font-weight: 700; }}
            QLabel#sectionHeading {{ font-size: {HEADING_PT}pt; font-weight: 600; }}
            QLabel#voiceStatus {{ color: {self.secondary}; }}
            QLabel#dropArea {{
                border: 1px dashed {self.border}; border-radius: 12px; background: {self.field};
            }}
            QLineEdit, QListWidget, QPlainTextEdit, QTextBrowser, QAbstractSpinBox, QComboBox {{
                background: {self.field}; border: 1px solid {self.border}; border-radius: 9px;
                padding: 6px; selection-background-color: {self.action}; selection-color: {self.action_text};
            }}
            QLineEdit, QAbstractSpinBox, QComboBox, QPushButton, QToolButton {{ min-height: {line}px; }}
            QComboBox, QDateTimeEdit {{ padding-right: 28px; }}
            QComboBox {{ combobox-popup: 0; }}
            QComboBox::drop-down, QDateTimeEdit::drop-down {{
                subcontrol-origin: padding; subcontrol-position: center right;
                width: 24px; border: none; background: transparent;
            }}
            {arrows}
            QComboBoxPrivateContainer {{ background: {self.field}; border: 1px solid {self.border}; border-radius: 0; }}
            QComboBox QAbstractItemView {{
                background: {self.field}; color: {self.text}; border: none;
                selection-background-color: {self.action}; selection-color: {self.action_text}; outline: 0;
            }}
            QPushButton, QToolButton {{
                background: {self.control}; border: 1px solid {self.border};
                border-radius: 8px; padding: 6px 9px;
            }}
            QGroupBox {{
                border: 1px solid {self.border}; border-radius: 12px; margin-top: {line}px; padding: 8px 6px 6px 6px;
            }}
            QGroupBox::title {{ subcontrol-origin: margin; subcontrol-position: top left; left: 10px; padding: 0 4px; }}
            QPushButton:hover, QToolButton:hover, QPushButton:checked, QToolButton:checked {{
                border-color: {self.focus};
            }}
            QPushButton[primaryAction="true"]:enabled {{
                background: {self.action}; color: {self.action_text}; font-weight: 600;
            }}
            QPushButton:focus, QToolButton:focus, QLineEdit:focus, QListWidget:focus, QTextBrowser:focus,
            QPlainTextEdit:focus, QAbstractSpinBox:focus, QComboBox:focus, QCheckBox:focus {{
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

    def paintEvent(self, event: QPaintEvent) -> None:
        bounds = QRectF(self.rect()).adjusted(0.5, 0.5, -0.5, -0.5)
        painter = QPainter(self)
        try:
            painter.setRenderHint(QPainter.RenderHint.Antialiasing)
            painter.setCompositionMode(QPainter.CompositionMode.CompositionMode_Source)
            painter.fillRect(event.rect(), QColor(0, 0, 0, 0))
            surface = continuous_path(bounds, PANEL_CORNER_RADIUS)
            if self.native:
                tint = QColor(self.colors.top)
                tint.setAlpha(16)
                painter.fillPath(surface, tint)
                return
            gradient = QLinearGradient(bounds.topLeft(), bounds.bottomLeft())
            fill_top, fill_bottom = QColor(self.colors.top), QColor(self.colors.bottom)
            alpha = 255 if self.opaque else 245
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
