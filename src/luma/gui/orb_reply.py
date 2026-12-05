"""The latest result beneath the orb, drawn as text alone over whatever lies behind it.

There is no card, fill or border. Legibility over unknown light, dark or mixed backgrounds
comes from the theme's text color and an outline in the opposite tone around every glyph;
Luma never captures the screen to choose colors.
"""

import re
from collections.abc import Callable
from math import ceil, cos, pi, sin

from PySide6.QtCore import QPoint, QRect, QRectF, QSize, Qt, QUrl, Signal
from PySide6.QtGui import (
    QColor,
    QDesktopServices,
    QGuiApplication,
    QPainter,
    QPaintEvent,
    QPalette,
    QPixmap,
    QTransform,
)
from PySide6.QtWidgets import (
    QApplication,
    QGraphicsEffect,
    QHBoxLayout,
    QLabel,
    QSizePolicy,
    QSpacerItem,
    QToolButton,
    QVBoxLayout,
    QWidget,
)

from luma.gui.display_options import system_display_options
from luma.gui.panel_position import anchored_panel
from luma.knowledge import Citation, openable_source

# A complete weather report or a short paragraph fits; longer answers continue in Details.
MAX_LINES = 12
MAX_CHARACTERS = 900


def display_number(message: str) -> str | None:
    match = re.fullmatch(r"Result: (-?[0-9]{1,120})(\.[0-9]{1,120})?", message)
    if match is None:
        return None
    whole = match[1]
    sign = "-" if whole.startswith("-") else ""
    return f"{sign}{int(whole.lstrip('-')):,}{match[2] or ''}"


def is_dark(mode: str) -> bool:
    return mode == "Dark" or (
        mode == "System" and QApplication.palette().color(QPalette.ColorRole.Window).lightness() < 128
    )


def floating_text_colors(*, dark: bool, high_contrast: bool, reduce_transparency: bool) -> tuple[QColor, QColor, float]:
    """Text color, outline color and outline width in logical pixels for text without a background.

    Light text keeps a dark outline that stays readable over bright content, and dark text a
    light one over dark content, so the theme choice is never the only source of contrast.
    """
    if high_contrast:
        text, halo = (QColor("#ffffff"), QColor("#000000")) if dark else (QColor("#000000"), QColor("#ffffff"))
        return text, halo, 2.0
    text, halo = (QColor("#f6f8ff"), QColor(8, 12, 20, 205)) if dark else (QColor("#101826"), QColor(255, 255, 255, 215))
    if reduce_transparency:
        # A solid outline replaces see-through softness; the surface still gains no card.
        halo.setAlpha(255)
        return text, halo, 2.0
    return text, halo, 1.6


class OutlineEffect(QGraphicsEffect):
    """Surround everything a widget draws with a contrasting outline, like subtitles.

    The widget paints normally, so text selection, focus rings and hover states keep working;
    the effect adds a dilated silhouette of those pixels in the outline color behind them.
    """

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.color = QColor(0, 0, 0, 200)
        self.width = 1.6

    def configure(self, color: QColor, width: float) -> None:
        self.color, self.width = QColor(color), width
        self.updateBoundingRect()
        self.update()

    def boundingRectFor(self, rect: QRectF) -> QRectF:
        margin = ceil(self.width) + 1
        return rect.adjusted(-margin, -margin, margin, margin)

    def draw(self, painter: QPainter) -> None:
        offset = QPoint()
        pixmap = self.sourcePixmap(
            Qt.CoordinateSystem.DeviceCoordinates, offset, QGraphicsEffect.PixmapPadMode.PadToEffectiveBoundingRect,
        )
        if pixmap.isNull():
            return
        silhouette = QPixmap(pixmap.size())
        silhouette.setDevicePixelRatio(pixmap.devicePixelRatio())
        silhouette.fill(Qt.GlobalColor.transparent)
        tint = QPainter(silhouette)
        try:
            tint.drawPixmap(0, 0, pixmap)
            tint.setCompositionMode(QPainter.CompositionMode.CompositionMode_SourceIn)
            tint.fillRect(silhouette.rect(), self.color)
        finally:
            tint.end()
        transform = painter.worldTransform()
        painter.setWorldTransform(QTransform())
        try:
            for dx, dy in _ring(self.width * pixmap.devicePixelRatio()):
                painter.drawPixmap(offset + QPoint(dx, dy), silhouette)
            painter.drawPixmap(offset, pixmap)
        finally:
            painter.setWorldTransform(transform)


def _ring(radius: float) -> tuple[tuple[int, int], ...]:
    """Device-pixel offsets that grow a silhouette into an even outline of the given radius."""
    points = {
        (round(step * cos(angle * pi / 8)), round(step * sin(angle * pi / 8)))
        for step in (radius / 2, radius) for angle in range(16)
    }
    points.discard((0, 0))
    return tuple(sorted(points))


def style_floating_text(widget: QWidget, *, dark: bool, high_contrast: bool, reduce_transparency: bool) -> None:
    text, halo, width = floating_text_colors(
        dark=dark, high_contrast=high_contrast, reduce_transparency=reduce_transparency,
    )
    widget.setStyleSheet(f"color: {text.name()}; background: transparent;")
    effect = widget.graphicsEffect()
    if not isinstance(effect, OutlineEffect):
        effect = OutlineEffect(widget)
        widget.setGraphicsEffect(effect)
    effect.configure(halo, width)


class _TextButton(QToolButton):
    """A flat text control; the keyboard focus ring is its only outline."""

    def apply(self, *, dark: bool, high_contrast: bool, reduce_transparency: bool) -> None:
        style_floating_text(self, dark=dark, high_contrast=high_contrast, reduce_transparency=reduce_transparency)
        color = floating_text_colors(
            dark=dark, high_contrast=high_contrast, reduce_transparency=reduce_transparency,
        )[0].name()
        self.setStyleSheet(
            f"QToolButton {{ color: {color}; background: transparent; border: none; padding: 2px 4px; "
            "font-weight: 600; }"
            f"QToolButton:hover {{ text-decoration: underline; }}"
            f"QToolButton:focus {{ border: 2px solid {color}; border-radius: 6px; }}"
        )


class OrbReply(QWidget):
    details_requested = Signal()
    dismissed = Signal()

    def __init__(self, parent: QWidget, anchor: QWidget) -> None:
        super().__init__(parent)
        self.anchor = anchor
        self.setWindowFlags(Qt.WindowType.Tool | Qt.WindowType.FramelessWindowHint)
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground)
        self.setAttribute(Qt.WidgetAttribute.WA_NoSystemBackground)
        self.setAttribute(Qt.WidgetAttribute.WA_ShowWithoutActivating)
        self.setAutoFillBackground(False)
        self.setAccessibleName("Latest Luma response")

        layout = self.content_layout = QVBoxLayout(self)
        layout.setContentsMargins(6, 3, 6, 3)
        layout.setSpacing(4)
        row = self._text_row = QHBoxLayout()
        row.setSpacing(4)
        self._balance = QSpacerItem(0, 0)
        row.addItem(self._balance)
        self.text = QLabel()
        self.text.setTextFormat(Qt.TextFormat.PlainText)
        self.text.setWordWrap(True)
        policy = self.text.sizePolicy()
        policy.setHorizontalPolicy(QSizePolicy.Policy.Ignored)
        self.text.setSizePolicy(policy)
        self.text.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        row.addWidget(self.text, 1)
        dismiss = self.dismiss = _TextButton()
        dismiss.setText("×")
        dismiss.setAccessibleName("Dismiss response")
        dismiss.clicked.connect(self.dismissed)
        row.addWidget(dismiss, alignment=Qt.AlignmentFlag.AlignTop)
        layout.addLayout(row)
        self.details = _TextButton()
        self.details.setText("Details")
        self.details.clicked.connect(self.details_requested)
        actions = QHBoxLayout()
        actions.addWidget(self.details)
        self.source = _TextButton()
        self.source.clicked.connect(self._open_source)
        actions.addWidget(self.source)
        self.action = _TextButton()
        self.action.clicked.connect(self._run_action)
        actions.addWidget(self.action)
        actions.addStretch()
        layout.addLayout(actions)
        self._source: Citation | None = None
        self._full_text = ""
        self._recoverable = False
        self._action: Callable[[], None] | None = None

    def paintEvent(self, event: QPaintEvent) -> None:
        # Clear only: the response has no surface of its own.
        painter = QPainter(self)
        try:
            painter.setCompositionMode(QPainter.CompositionMode.CompositionMode_Source)
            painter.fillRect(event.rect(), Qt.GlobalColor.transparent)
        finally:
            painter.end()

    def _open_source(self) -> None:
        if self._source is not None:
            QDesktopServices.openUrl(QUrl(self._source.url))

    def _run_action(self) -> None:
        if self._action is not None:
            self._action()

    def present(
        self, message: str, *, mode: str, high_contrast: bool,
        recoverable: bool = False, citation: Citation | None = None,
        action: tuple[str, Callable[[], None]] | None = None,
    ) -> None:
        options = system_display_options()
        look = {"dark": is_dark(mode), "high_contrast": high_contrast or options.high_contrast,
                "reduce_transparency": options.reduce_transparency}
        style_floating_text(self.text, **look)
        for button in (self.dismiss, self.details, self.source, self.action):
            button.apply(**look)
        font = QApplication.font()
        font.setWeight(font.Weight.Medium)
        self.text.setFont(font)
        self._full_text = display_number(message) or message.strip()
        self._recoverable = recoverable
        label, self._action = action if action is not None else ("", None)
        self.action.setText(label)
        self.action.setVisible(self._action is not None)
        self._source = citation if citation is not None and openable_source(citation) else None
        # A short source names itself, so attribution stays visible without a line of its own.
        title = self._source.title if self._source is not None else ""
        self.source.setText(title if 0 < len(title) <= 28 else "Source")
        self.source.setToolTip(title)
        self.source.setVisible(self._source is not None)
        self.reposition()
        self.show()
        self.raise_()

    def reposition(self) -> None:
        orb = QRect(self.anchor.mapToGlobal(QPoint()), self.anchor.size())
        screen = QGuiApplication.screenAt(orb.center()) or self.screen()
        if screen is None:
            return
        available = screen.availableGeometry()
        width = min(382, available.width())
        text = self._full_text
        metrics = self.text.fontMetrics()
        close_space = self.dismiss.sizeHint().width() + self._text_row.spacing()
        natural_width = metrics.horizontalAdvance(text) + 12 + 2 * close_space
        compact = (not self._recoverable and self._source is None and self._action is None
                   and "\n" not in text and len(text) <= MAX_CHARACTERS and natural_width <= width)
        inset = 6 if compact else 10
        self.content_layout.setContentsMargins(inset, 3, inset, 3)
        self._balance.changeSize(close_space if compact else 0, 0)
        self._text_row.invalidate()
        self.text.setWordWrap(not compact)
        align = Qt.AlignmentFlag.AlignHCenter if compact else Qt.AlignmentFlag.AlignLeft
        self.text.setAlignment(align | Qt.AlignmentFlag.AlignVCenter)
        width = natural_width if compact else width
        text_width = max(12, width - 2 * inset - close_space * (2 if compact else 1))
        max_height = MAX_LINES * metrics.lineSpacing()

        def fit_tokens(preview: str) -> str:
            # An unbroken word wider than the line is elided rather than overflowing the screen.
            return "".join(
                part if part.isspace() else metrics.elidedText(part, Qt.TextElideMode.ElideRight, text_width)
                for part in re.split(r"(\s+)", preview)
            )

        def fits(preview: str) -> bool:
            self.text.setText(preview)
            return self.text.heightForWidth(text_width) <= max_height

        shown = text if compact else fit_tokens(text)
        if len(text) > MAX_CHARACTERS or not fits(shown):
            shown = self._truncate(fit_tokens(text[:MAX_CHARACTERS]), fits)
        self.text.setText(shown)
        self.details.setVisible(self._recoverable or shown != text)
        self.content_layout.activate()
        height = self.content_layout.heightForWidth(width)
        if height < 0:
            height = self.content_layout.sizeHint().height()
        placement = anchored_panel(orb, available, QSize(width, min(max_height + 56, height)))
        self.setGeometry(placement)

    @staticmethod
    def _truncate(text: str, fits) -> str:
        """The longest prefix ending at a word that still fits, marked with an ellipsis."""
        words = re.split(r"(?<=\s)", text)
        low, high = 1, len(words)
        while low < high:
            middle = (low + high + 1) // 2
            if fits("".join(words[:middle]).rstrip() + "…"):
                low = middle
            else:
                high = middle - 1
        return "".join(words[:low]).rstrip() + "…"
