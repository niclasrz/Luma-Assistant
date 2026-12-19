"""The same measured bytes drive the ring, its hit targets and its legend."""

import math

from PySide6.QtCore import QPointF, QRectF, Qt, Signal
from PySide6.QtGui import QColor, QMouseEvent, QPainter, QPaintEvent, QPen
from PySide6.QtWidgets import QToolTip, QWidget

from luma.storage.policy import LABELS, Category

COLORS = (
    "#5987e9", "#a27ad8", "#4cb6a4", "#dc8067", "#da78a6",
    "#e6ae4f", "#70a4bf", "#776fce", "#b28e69", "#85b963",
    "#3ba9cc", "#b583ec", "#cc8861", "#46a89a", "#d8819c",
    "#acaa80", "#77829a", "#9cbb66", "#6274ca", "#979da7",
)


def size(value: int | None) -> str:
    if value is None:
        return "Unknown"
    for power, unit in enumerate(("B", "KB", "MB", "GB", "TB", "PB")):
        n = value / 1000**power
        if abs(n) < 1000:
            return f"{n:,.0f} B" if not power else f"{n:,.2f} {unit}"
    return f"{value:,} B"


class Ring(QWidget):
    chosen = Signal(int)

    def __init__(self) -> None:
        super().__init__()
        self.setFixedSize(148, 148)
        self.setMouseTracking(True)
        self.setAccessibleName("Measured allocation by category")
        self.parts: list[tuple[Category, int]] = []
        self.active: Category | None = None

    def slices(self):
        total = sum(value for _, value in self.parts)
        start = 0.0
        for kind, amount in self.parts:
            if amount:
                end = start + amount / total * 360
                yield kind, amount, start, end
                start = end

    def at_point(self, point: QPointF) -> Category | None:
        x, y = point.x() - 74, point.y() - 74
        if not 47 <= math.hypot(x, y) <= 73:
            return None
        angle = math.degrees(math.atan2(x, -y)) % 360
        for kind, _, start, end in self.slices():
            if start <= angle < end:
                return kind
        return None

    def mouseMoveEvent(self, event: QMouseEvent) -> None:
        kind = self.at_point(event.position())
        self.setCursor(Qt.CursorShape.PointingHandCursor if kind else Qt.CursorShape.ArrowCursor)
        if kind:
            amount = dict(self.parts)[kind]
            QToolTip.showText(event.globalPosition().toPoint(), f"{LABELS[kind]} · {size(amount)} ({amount:,} B)", self)
        else:
            QToolTip.hideText()

    def mousePressEvent(self, event: QMouseEvent) -> None:
        kind = self.at_point(event.position())
        if kind and event.button() == Qt.MouseButton.LeftButton:
            self.chosen.emit(int(kind))

    def paintEvent(self, event: QPaintEvent) -> None:
        painter = QPainter(self)
        try:
            painter.setRenderHint(QPainter.RenderHint.Antialiasing)
            rect = QRectF(14, 14, 120, 120)
            painter.setPen(QPen(QColor(128, 128, 128, 40), 18))
            painter.drawEllipse(rect)
            for kind, _, start, end in self.slices():
                pen = QPen(QColor(COLORS[kind - 1]), 25 if kind == self.active else 19)
                pen.setCapStyle(Qt.PenCapStyle.FlatCap)
                painter.setPen(pen)
                gap = min((end - start) / 10, 1.2)
                painter.drawArc(rect, round((90 - start) * 16), -round((end - start - gap) * 16))
            painter.setPen(self.palette().windowText().color())
            font = painter.font()
            font.setBold(True)
            painter.setFont(font)
            painter.drawText(self.rect().translated(0, -9), Qt.AlignmentFlag.AlignCenter, size(sum(n for _, n in self.parts)))
            font.setBold(False)
            painter.setFont(font)
            painter.drawText(self.rect().translated(0, 10), Qt.AlignmentFlag.AlignCenter, "Scanned")
        finally:
            painter.end()
