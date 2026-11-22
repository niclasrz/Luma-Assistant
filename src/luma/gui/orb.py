from enum import Enum

from PySide6.QtCore import QPoint, QRectF, Qt, QTimer, Signal
from PySide6.QtGui import QColor, QMouseEvent, QPainter, QPen
from PySide6.QtWidgets import QApplication, QWidget


class OrbState(Enum):
    IDLE = "idle"
    LISTENING = "listening"
    PROCESSING = "processing"
    RESPONDING = "responding"


class OrbWidget(QWidget):
    """Render and animate Luma's current state."""

    COLOR = QColor("#168FF0")

    # Triggered only by a normal click.
    clicked = Signal()

    def __init__(self):
        super().__init__()

        self.setFixedSize(88, 88)

        self.setAttribute(
            Qt.WidgetAttribute.WA_TranslucentBackground
        )

        self.setAutoFillBackground(False)

        self.state = OrbState.IDLE

        # Listening animation.
        self.pulse_size = 72.0
        self.pulse_growing = True

        # Processing animation.
        self.processing_outer_size = 72.0
        self.processing_inner_size = 42.0
        self.processing_expanding = True

        # Response animation.
        self.responding_dot_size = 8.0
        self.responding_dot_growing = True

        # Drag-and-drop state.
        self.drag_start_global: QPoint | None = None
        self.drag_start_window: QPoint | None = None
        self.dragging = False

        # Update the animation about 30 times per second.
        self.animation_timer = QTimer(self)
        self.animation_timer.setInterval(33)
        self.animation_timer.timeout.connect(
            self._update_animation
        )

    def set_state(self, state: OrbState) -> None:
        """Update the ring's displayed state."""
        self.state = state

        if state is OrbState.LISTENING:
            self.pulse_size = 72.0
            self.pulse_growing = True
            self.animation_timer.start()

        elif state is OrbState.PROCESSING:
            self.processing_outer_size = 72.0
            self.processing_inner_size = 42.0
            self.processing_expanding = True
            self.animation_timer.start()

        elif state is OrbState.RESPONDING:
            self.responding_dot_size = 8.0
            self.responding_dot_growing = True
            self.animation_timer.start()

        else:
            self.animation_timer.stop()

        self.update()

    def mousePressEvent(self, event: QMouseEvent) -> None:
        """Remember the start position in case this becomes a drag."""

        if event.button() == Qt.MouseButton.LeftButton:
            self.drag_start_global = event.globalPosition().toPoint()
            self.drag_start_window = self.window().pos()
            self.dragging = False

            event.accept()
            return

        super().mousePressEvent(event)

    def mouseMoveEvent(self, event: QMouseEvent) -> None:
        """Move the Luma window with the pointer."""

        if (
            event.buttons() & Qt.MouseButton.LeftButton
            and self.drag_start_global is not None
            and self.drag_start_window is not None
        ):
            current_position = event.globalPosition().toPoint()
            movement = current_position - self.drag_start_global

            # Treat movement as a drag only after the minimum distance.
            if (
                not self.dragging
                and movement.manhattanLength()
                >= QApplication.startDragDistance()
            ):
                self.dragging = True

            if self.dragging:
                self.window().move(
                    self.drag_start_window + movement
                )

            event.accept()
            return

        super().mouseMoveEvent(event)

    def mouseReleaseEvent(self, event: QMouseEvent) -> None:
        """Distinguish a click from a drag."""

        if event.button() == Qt.MouseButton.LeftButton:
            was_dragging = self.dragging

            self.drag_start_global = None
            self.drag_start_window = None
            self.dragging = False

            # Only a genuine click starts voice input.
            if not was_dragging:
                self.clicked.emit()

            event.accept()
            return

        super().mouseReleaseEvent(event)

    def _update_animation(self) -> None:
        """Update the animation for the current state."""

        if self.state is OrbState.LISTENING:
            self._update_listening()

        elif self.state is OrbState.PROCESSING:
            self._update_processing()

        elif self.state is OrbState.RESPONDING:
            self._update_responding()

        self.update()

    def _update_listening(self) -> None:
        """Make the listening ring pulse slowly."""

        if self.pulse_growing:
            self.pulse_size += 0.25

            if self.pulse_size >= 77.0:
                self.pulse_growing = False

        else:
            self.pulse_size -= 0.25

            if self.pulse_size <= 72.0:
                self.pulse_growing = True

    def _update_processing(self) -> None:
        """Animate the two processing rings in opposite directions."""

        if self.processing_expanding:
            self.processing_outer_size += 0.2
            self.processing_inner_size -= 0.2

            if self.processing_outer_size >= 76.0:
                self.processing_expanding = False

        else:
            self.processing_outer_size -= 0.2
            self.processing_inner_size += 0.2

            if self.processing_outer_size <= 72.0:
                self.processing_expanding = True

    def _update_responding(self) -> None:
        """Pulse the center gently."""

        if self.responding_dot_growing:
            self.responding_dot_size += 0.2

            if self.responding_dot_size >= 13.0:
                self.responding_dot_growing = False

        else:
            self.responding_dot_size -= 0.2

            if self.responding_dot_size <= 8.0:
                self.responding_dot_growing = True

    def paintEvent(self, event):
        painter = QPainter(self)

        # Clear the previous frame with transparency.
        painter.setCompositionMode(
            QPainter.CompositionMode.CompositionMode_Source
        )

        painter.fillRect(
            self.rect(),
            QColor(0, 0, 0, 0),
        )

        painter.setCompositionMode(
            QPainter.CompositionMode.CompositionMode_SourceOver
        )

        painter.setRenderHint(
            QPainter.RenderHint.Antialiasing,
            True,
        )

        painter.setBrush(Qt.BrushStyle.NoBrush)

        if self.state is OrbState.IDLE:
            self._draw_ring(painter, 72.0)

        elif self.state is OrbState.LISTENING:
            self._draw_ring(
                painter,
                self.pulse_size,
            )

        elif self.state is OrbState.PROCESSING:
            self._draw_ring(
                painter,
                self.processing_outer_size,
            )

            self._draw_ring(
                painter,
                self.processing_inner_size,
            )

        elif self.state is OrbState.RESPONDING:
            self._draw_ring(painter, 72.0)

            self._draw_center_dot(
                painter,
                self.responding_dot_size,
            )

    def _draw_ring(
        self,
        painter: QPainter,
        size: float,
    ) -> None:
        """Draw a ring centered in the widget."""

        pen = QPen(self.COLOR)
        pen.setWidthF(3.0)

        painter.setPen(pen)
        painter.setBrush(Qt.BrushStyle.NoBrush)

        x = (self.width() - size) / 2
        y = (self.height() - size) / 2

        painter.drawEllipse(
            QRectF(x, y, size, size)
        )

    def _draw_center_dot(
        self,
        painter: QPainter,
        size: float,
    ) -> None:
        """Draw the center dot for the response state."""

        x = (self.width() - size) / 2
        y = (self.height() - size) / 2

        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(self.COLOR)

        painter.drawEllipse(
            QRectF(x, y, size, size)
        )