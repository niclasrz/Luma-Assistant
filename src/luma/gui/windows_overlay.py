"""Windows renderer for Luma activity and media."""

from collections.abc import Callable
from ctypes import byref, c_int
from importlib import import_module
from math import ceil

from PySide6.QtCore import (
    QEasingCurve,
    QEvent,
    QPoint,
    QPropertyAnimation,
    QRect,
    QSize,
    Qt,
    QTimer,
)
from PySide6.QtGui import QColor, QFontMetrics, QGuiApplication, QPalette, QPixmap
from PySide6.QtWidgets import (
    QHBoxLayout,
    QLabel,
    QLayout,
    QProgressBar,
    QSlider,
    QToolButton,
    QVBoxLayout,
    QWidget,
)

from luma.gui.display_options import system_display_options
from luma.gui.panel_style import PanelColors, PanelSurface
from luma.gui.status_pill import Indication, island_without_notch
from luma.playback import COLLAPSE, EXPAND, NEXT, PAUSE, PLAY, PREVIOUS


def notifications_allowed() -> bool:
    state = c_int()
    try:
        result = import_module("ctypes").windll.shell32.SHQueryUserNotificationState(byref(state))
    except (AttributeError, OSError):
        return False
    # Accepts notifications or an ordinary Windows Store application is open.
    return result == 0 and state.value in (5, 7)


class WindowsOverlay(PanelSurface):
    def __init__(self, anchor: QWidget, settings, refresh) -> None:
        super().__init__(anchor)
        self.anchor, self.settings, self._refresh = anchor, settings, refresh
        self.setWindowFlags(
            Qt.WindowType.Tool | Qt.WindowType.FramelessWindowHint | Qt.WindowType.WindowStaysOnTopHint
            | Qt.WindowType.WindowDoesNotAcceptFocus | Qt.WindowType.WindowTransparentForInput
        )
        self.setAttribute(Qt.WidgetAttribute.WA_ShowWithoutActivating)
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground)
        self.setWindowTitle("Luma status")
        self.title = QLabel()
        self.detail = QLabel()
        self.detail.setWordWrap(True)
        self.on_action: Callable[[str], None] | None = None
        self.on_playback_action: Callable[[str], None] | None = None
        self.on_seek: Callable[[float], None] | None = None
        self._interactive = False
        self._collapse = QTimer(self)
        self._collapse.setSingleShot(True)
        self._collapse.setInterval(1000)
        self._collapse.timeout.connect(self._collapse_if_outside)
        layout = QVBoxLayout(self)
        layout.setSizeConstraint(QLayout.SizeConstraint.SetNoConstraint)
        layout.setContentsMargins(16, 7, 16, 8)
        layout.setSpacing(3)
        for label in (self.title, self.detail):
            label.setTextFormat(Qt.TextFormat.PlainText)
            layout.addWidget(label)
        self.decisions = QWidget()
        self.decisions.hide()
        self.decision_row = QHBoxLayout(self.decisions)
        self.decision_row.setContentsMargins(0, 3, 0, 0)
        self.decision_row.setSpacing(5)
        self._decisions: tuple[str, ...] = ()
        layout.addWidget(self.decisions)
        self.media = QWidget()
        self.media.hide()
        self.media_layout = QVBoxLayout(self.media)
        self.media_layout.setContentsMargins(0, 0, 0, 0)
        self.media_layout.setSpacing(3)
        header = QHBoxLayout()
        self.cover = QLabel()
        self.cover.setAlignment(Qt.AlignmentFlag.AlignCenter)
        header.addWidget(self.cover)
        self.media_title = QLabel()
        self.media_detail = QLabel()
        text = QVBoxLayout()
        text.setSpacing(1)
        for item in (self.media_title, self.media_detail):
            item.setTextFormat(Qt.TextFormat.PlainText)
            text.addWidget(item)
        header.addLayout(text, 1)
        self.toggle = QToolButton()
        self.toggle.clicked.connect(lambda: self._press(self.toggle.accessibleName()))
        header.addWidget(self.toggle)
        self.media_layout.addLayout(header)
        playback_line = QHBoxLayout()
        self.progress = QProgressBar()
        self.progress.setRange(0, 1000)
        self.progress.setTextVisible(False)
        self.progress.setFixedHeight(4)
        self.seek = QSlider(Qt.Orientation.Horizontal)
        self.seek.setRange(0, 1000)
        self.seek.setAccessibleName("Playback position")
        self.seek.sliderReleased.connect(lambda: self.on_seek and self.on_seek(self.seek.value() / 1000))
        self.time = QLabel()
        for item in (self.progress, self.seek, self.time):
            playback_line.addWidget(item, 0 if item is self.time else 1)
        self.media_layout.addLayout(playback_line)
        controls = QHBoxLayout()
        controls.addStretch()
        self.buttons = {}
        for action, icon in ((PREVIOUS, "⏮"), (PLAY, "▶"), (PAUSE, "⏸"), (NEXT, "⏭")):
            button = QToolButton()
            button.setText(icon)
            button.setAccessibleName(action)
            button.setToolTip(action)
            button.clicked.connect(lambda _checked=False, action=action: self._press(action))
            controls.addWidget(button)
            self.buttons[action] = button
        controls.addStretch()
        self.media_layout.addLayout(controls)
        layout.addWidget(self.media)
        self._artwork: tuple[bytes, int] | None = None
        strong = self.title.font()
        strong.setBold(True)
        self.title.setFont(strong)
        self._animation = QPropertyAnimation(self, b"geometry", self)
        self._animation.setDuration(220)
        self._animation.setEasingCurve(QEasingCurve.Type.InOutCubic)
        self._check = QTimer(self)
        self._check.setInterval(500)
        self._check.timeout.connect(self._check_screen)
        self._screen = None

    def _check_screen(self) -> None:
        if self._display() != self._screen or not notifications_allowed():
            self._refresh()

    def _display(self):
        if island_without_notch(self.settings):
            screen = QGuiApplication.screenAt(self.anchor.frameGeometry().center())
            if screen is not None:
                return screen
        return QGuiApplication.primaryScreen()

    def _press(self, action: str) -> None:
        if self.on_playback_action is not None:
            self.on_playback_action(action)

    def leaveEvent(self, event: QEvent) -> None:
        super().leaveEvent(event)
        if self.media.isVisible() and self._interactive and self.toggle.accessibleName() == COLLAPSE:
            self._collapse.start()

    def _collapse_if_outside(self) -> None:
        if self._interactive and not self.underMouse():
            self._press(COLLAPSE)

    def _input(self, interactive: bool) -> None:
        if self._interactive != interactive:
            self._interactive = interactive
            self._collapse.stop()
            self.setWindowFlag(Qt.WindowType.WindowTransparentForInput, not interactive)

    def _layout_playback(self, indication: Indication, limit: int) -> tuple[int, int]:
        media = indication.playback
        assert media is not None
        mode = indication.expanded and limit >= 210
        self.title.hide()
        self.detail.hide()
        self.decisions.hide()
        self.media.show()
        self._input(True)
        caption = media.title if mode else f"{media.state} · {media.source}"
        metrics = self.media_title.fontMetrics()
        side = 40 if mode else 19
        width = min(limit, max(248 if mode else 158, min(360, metrics.horizontalAdvance(caption) + side + 68)))
        text_width = max(8, width - side - 64)
        for label, text_value in ((self.media_title, caption), (self.media_detail,
                " · ".join(value for value in (media.artist, media.source, media.state) if value))):
            label.setText(label.fontMetrics().elidedText(text_value, Qt.TextElideMode.ElideRight, text_width))
            label.setToolTip(text_value)
        self.media_detail.setVisible(mode)
        self.cover.setFixedSize(side, side)
        art = media.artwork, side
        if art != self._artwork:
            pixmap = QPixmap()
            if media.artwork and pixmap.loadFromData(media.artwork):
                self.cover.setPixmap(pixmap.scaled(side, side, Qt.AspectRatioMode.KeepAspectRatio,
                                                  Qt.TransformationMode.SmoothTransformation))
            else:
                self.cover.setText("♪")
            self._artwork = art
        toggle = COLLAPSE if mode else EXPAND
        self.toggle.setText("⌃" if mode else "⌄")
        self.toggle.setAccessibleName(toggle)
        self.toggle.setToolTip(toggle)
        value = media.progress if mode else None
        self.progress.setVisible(value is not None and not media.seek)
        self.seek.setVisible(value is not None and media.seek)
        self.time.setVisible(value is not None)
        self.time.setText(media.timing)
        if value is not None:
            self.progress.setValue(round(value * 1000))
            if not self.seek.isSliderDown():
                self.seek.setValue(round(value * 1000))
        for action, button in self.buttons.items():
            button.setVisible(mode and action in indication.actions)
        self.setAccessibleName(f"{media.state}: {media.title}")
        return width, max(34, self.media_layout.sizeHint().height() + 15)

    def present(self, indication: Indication) -> bool:
        screen = self._display()
        if screen is None or not notifications_allowed():
            self.hide()
            return False
        available = screen.availableGeometry()
        if available.width() < 120 or available.height() < 180:
            self.hide()
            return False
        self._screen = screen
        options = system_display_options()
        theme = self.settings.value("command_center_theme", "System", type=str)
        dark = theme == "Dark" or (
            theme == "System" and self.anchor.palette().color(QPalette.ColorRole.Window).lightness() < 128
        )
        self.colors = PanelColors.for_theme(dark, options.high_contrast)
        self.opaque = options.high_contrast or options.reduce_transparency
        palette = self.palette()
        palette.setColor(QPalette.ColorRole.WindowText, QColor(self.colors.text))
        self.setPalette(palette)
        if indication.playback is not None:
            width, height = self._layout_playback(indication, available.width() - 32)
            return self._place(available, width, height, options.reduce_motion)
        self._input(bool(indication.actions))
        self.media.hide()
        self._layout_decisions(indication.actions)
        self._clear_artwork()
        self.title.show()
        title, detail = indication.title, indication.detail
        title_metrics, body_metrics = QFontMetrics(self.title.font()), QFontMetrics(self.detail.font())
        natural = max((body_metrics.horizontalAdvance(line) for line in detail.splitlines()), default=0)
        limit = min(460, available.width() - 32)
        action_width = self.decision_row.sizeHint().width() + 34 if indication.actions else 0
        if action_width > limit:
            return False
        width = min(limit, max(150, title_metrics.horizontalAdvance(title) + 34, natural + 34, action_width))
        text_width = width - 34
        wrapped = body_metrics.boundingRect(0, 0, text_width, 2000, Qt.TextFlag.TextWordWrap, detail)
        line_limit = min(4 * body_metrics.lineSpacing() + 2, ceil(available.height() * 0.17))
        if wrapped.height() > line_limit:
            for length in range(len(detail) - 1, 0, -1):
                snippet = detail[:length].rstrip() + "…"
                wrapped = body_metrics.boundingRect(0, 0, text_width, 2000, Qt.TextFlag.TextWordWrap, snippet)
                if wrapped.height() <= line_limit:
                    detail = snippet
                    break
        self.title.setText(title_metrics.elidedText(title, Qt.TextElideMode.ElideRight, text_width))
        self.detail.setText(detail)
        self.detail.setVisible(bool(detail))
        self.detail.setFixedHeight(min(wrapped.height(), line_limit) if detail else 0)
        self.setAccessibleName(" · ".join(part for part in (title, detail) if part))
        height = 16 + title_metrics.height() + (3 + self.detail.height() if detail else 0)
        if indication.actions:
            height += self.decision_row.sizeHint().height() + 3
        return self._place(available, width, height, options.reduce_motion)

    def _layout_decisions(self, actions: tuple[str, ...]) -> None:
        if actions != self._decisions:
            while self.decision_row.count():
                item = self.decision_row.takeAt(0)
                widget = item.widget() if item is not None else None
                if widget is not None:
                    widget.deleteLater()
            for action in actions:
                button = QToolButton(self.decisions)
                button.setText(action)
                button.setAccessibleName(action)
                button.clicked.connect(lambda _checked=False, action=action: self.on_action(action) if self.on_action else None)
                self.decision_row.addWidget(button)
            self._decisions = actions
        self.decisions.setVisible(bool(actions))

    def _place(self, available: QRect, width: int, height: int, reduce_motion: bool) -> bool:
        target = QRect(QPoint(available.center().x() - width // 2, available.top() + 12), QSize(width, height))
        self._animation.stop()
        if self.isVisible() and not reduce_motion and self.geometry() != target:
            self._animation.setStartValue(self.geometry())
            self._animation.setEndValue(target)
            self._animation.start()
        else:
            self.setGeometry(target)
        self.show()
        self.update()
        if not self._check.isActive():
            self._check.start()
        return True

    def _clear_artwork(self) -> None:
        self.cover.clear()
        self._artwork = None

    def hide(self) -> None:
        self._check.stop()
        self._collapse.stop()
        self._animation.stop()
        self._clear_artwork()
        super().hide()
        self._input(False)

    def close(self) -> bool:
        self.hide()
        self.deleteLater()
        return True
