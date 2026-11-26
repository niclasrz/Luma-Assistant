"""A compact, readable result beside the orb's main window."""

import re

from PySide6.QtCore import QPoint, QRect, QSize, Qt, QUrl, Signal
from PySide6.QtGui import QDesktopServices, QGuiApplication, QPalette
from PySide6.QtWidgets import (
    QApplication,
    QHBoxLayout,
    QLabel,
    QSizePolicy,
    QToolButton,
    QVBoxLayout,
    QWidget,
)

from luma.gui.panel_position import anchored_panel
from luma.gui.panel_style import PanelColors, PanelSurface
from luma.gui.typography import RESULT_PT
from luma.knowledge import Citation, trusted_source_url


def display_number(message: str) -> str | None:
    match = re.fullmatch(r"Result: (-?[0-9]{1,120})(\.[0-9]{1,120})?", message)
    if match is None:
        return None
    whole = match[1]
    sign = "-" if whole.startswith("-") else ""
    return f"{sign}{int(whole.lstrip('-')):,}{match[2] or ''}"


class OrbReply(PanelSurface):
    details_requested = Signal()
    dismissed = Signal()

    def __init__(self, parent: QWidget, anchor: QWidget) -> None:
        super().__init__(parent)
        self.anchor = anchor
        self.setWindowFlags(Qt.WindowType.Tool | Qt.WindowType.FramelessWindowHint)
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground)
        self.setAttribute(Qt.WidgetAttribute.WA_ShowWithoutActivating)
        self.setAccessibleName("Latest Luma response")
        self.opaque = True

        layout = self.content_layout = QVBoxLayout(self)
        layout.setContentsMargins(14, 10, 14, 10)
        layout.setSpacing(6)
        row = self._text_row = QHBoxLayout()
        self.text = QLabel()
        self.text.setTextFormat(Qt.TextFormat.PlainText)
        self.text.setWordWrap(True)
        policy = self.text.sizePolicy()
        policy.setHorizontalPolicy(QSizePolicy.Policy.Ignored)
        self.text.setSizePolicy(policy)
        self.text.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        row.addWidget(self.text, 1)
        dismiss = QToolButton()
        dismiss.setText("×")
        dismiss.setAccessibleName("Dismiss response")
        dismiss.clicked.connect(self.dismissed)
        row.addWidget(dismiss, alignment=Qt.AlignmentFlag.AlignTop)
        layout.addLayout(row)
        self.details = QToolButton()
        self.details.setText("Details")
        self.details.clicked.connect(self.details_requested)
        actions = QHBoxLayout()
        actions.addWidget(self.details)
        self.source = QToolButton()
        self.source.clicked.connect(self._open_source)
        actions.addWidget(self.source)
        actions.addStretch()
        layout.addLayout(actions)
        self._source: Citation | None = None
        self._full_text = ""
        self._recoverable = False

    def _open_source(self) -> None:
        if self._source is not None:
            QDesktopServices.openUrl(QUrl(self._source.url))

    def present(
        self, message: str, *, mode: str, high_contrast: bool,
        recoverable: bool = False, citation: Citation | None = None,
    ) -> None:
        dark = mode == "Dark" or (
            mode == "System" and QApplication.palette().color(QPalette.ColorRole.Window).lightness() < 128
        )
        self.colors = PanelColors.for_theme(dark, high_contrast)
        self.colors.apply(self)
        number = display_number(message)
        font = QApplication.font()
        if number is not None:
            font.setPointSize(max(RESULT_PT, font.pointSize()))
            font.setBold(True)
        self.text.setFont(font)
        self._full_text = number or message.strip()
        self._recoverable = recoverable
        self._source = citation if citation is not None and trusted_source_url(citation.url) else None
        self.source.setText("Source")
        self.source.setToolTip(self._source.title if self._source is not None else "")
        self.source.setVisible(self._source is not None)
        self.show()
        self.reposition()
        self.raise_()

    def reposition(self) -> None:
        orb = QRect(self.anchor.mapToGlobal(QPoint()), self.anchor.size())
        screen = QGuiApplication.screenAt(orb.center()) or self.screen()
        if screen is None:
            return
        width = min(382, screen.availableGeometry().width())
        margins = self.content_layout.contentsMargins()
        text_width = max(12, width - margins.left() - margins.right() - self._text_row.minimumSize().width())
        text = self._full_text
        metrics = self.text.fontMetrics()
        max_height = 5 * metrics.lineSpacing()

        def fit_tokens(preview: str) -> str:
            return "".join(
                part if part.isspace() else metrics.elidedText(part, Qt.TextElideMode.ElideRight, text_width)
                for part in re.split(r"(\s+)", preview)
            )

        self.text.setText(fit_tokens(text[:320]))
        if len(text) > 320 or self.text.heightForWidth(text_width) > max_height:
            preview = " ".join(text[:104].split())
            self.text.setText(fit_tokens(preview + "…"))
        self.details.setVisible(self._recoverable or self.text.text() != text)
        self.content_layout.activate()
        height = min(max_height + 64, self.content_layout.heightForWidth(width))
        placement = anchored_panel(orb, screen.availableGeometry(), QSize(width, max(53, height)))
        self.setGeometry(placement)
