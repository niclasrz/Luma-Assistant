"""Continuous-curvature corners shared by Qt and the native status overlay."""

from PySide6.QtCore import QRectF
from PySide6.QtGui import QPainterPath

# Each pair of cubics meets at 45 degrees with matching tangent and curvature.
# The first and last control points lie along the straight edges, with zero
# curvature at the joins.
_CORNER = ((0.27, 0), (0.54, 0), (0.77, 0.23), (1, 0.46), (1, 0.73), (1, 1))


def corner_points(x: float, y: float, dx: float, dy: float, radius: float):
    """Yield the two cubic segments starting at (x, y) in the incoming direction."""
    points = tuple((x + radius * (dx * u - dy * v), y + radius * (dy * u + dx * v)) for u, v in _CORNER)
    return points[:3], points[3:]


def continuous_rect(path, x: float, y: float, width: float, height: float, radius: float,
                    *, move, line, cubic, close) -> None:
    """Draw clockwise in a top-left coordinate system through the supplied path API."""
    radius = max(0.0, min(radius, width / 2, height / 2))
    corners = (
        (x + width - radius, y, 1, 0),
        (x + width, y + height - radius, 0, 1),
        (x + radius, y + height, -1, 0),
        (x, y + radius, 0, -1),
    )
    move(path, x + radius, y)
    for start_x, start_y, dx, dy in corners:
        line(path, start_x, start_y)
        for first, second, end in corner_points(start_x, start_y, dx, dy, radius):
            cubic(path, *first, *second, *end)
    close(path)


def continuous_path(rect: QRectF, radius: float) -> QPainterPath:
    path = QPainterPath()
    continuous_rect(
        path, rect.x(), rect.y(), rect.width(), rect.height(), radius,
        move=QPainterPath.moveTo, line=QPainterPath.lineTo,
        cubic=QPainterPath.cubicTo, close=QPainterPath.closeSubpath,
    )
    return path
