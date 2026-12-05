"""Passive Windows rendering for the same optional Luma status overlay."""

from ctypes import byref, c_int
from importlib import import_module
from math import ceil

from PySide6.QtCore import (
    QEasingCurve,
    QPoint,
    QPropertyAnimation,
    QRect,
    QSize,
    Qt,
    QTimer,
)
from PySide6.QtGui import QColor, QFontMetrics, QGuiApplication, QPalette
from PySide6.QtWidgets import QLabel, QLayout, QVBoxLayout, QWidget

from luma.gui.display_options import system_display_options
from luma.gui.panel_style import PanelColors, PanelSurface
from luma.gui.status_pill import Indication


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
        layout = QVBoxLayout(self)
        layout.setSizeConstraint(QLayout.SizeConstraint.SetNoConstraint)
        layout.setContentsMargins(16, 7, 16, 8)
        layout.setSpacing(3)
        for label in (self.title, self.detail):
            label.setTextFormat(Qt.TextFormat.PlainText)
            layout.addWidget(label)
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
        return QGuiApplication.screenAt(self.anchor.frameGeometry().center()) or QGuiApplication.primaryScreen()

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
        title, detail = indication.title, indication.detail
        title_metrics, body_metrics = QFontMetrics(self.title.font()), QFontMetrics(self.detail.font())
        natural = max((body_metrics.horizontalAdvance(line) for line in detail.splitlines()), default=0)
        limit = min(460, available.width() - 32)
        width = min(limit, max(150, title_metrics.horizontalAdvance(title) + 34, natural + 34))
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
        target = QRect(QPoint(available.center().x() - width // 2, available.top() + 12), QSize(width, height))
        self._animation.stop()
        if self.isVisible() and not options.reduce_motion and self.geometry() != target:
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

    def hide(self) -> None:
        self._check.stop()
        self._animation.stop()
        super().hide()

    def close(self) -> bool:
        self.hide()
        self.deleteLater()
        return True
