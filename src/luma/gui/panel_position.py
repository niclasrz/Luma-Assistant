"""Place the desktop panel in the orb's available work area."""

from PySide6.QtCore import QRect, QSize


def anchored_panel(anchor: QRect, available: QRect, preferred: QSize, gap: int = 8) -> QRect:
    width = min(preferred.width(), available.width())
    height = min(preferred.height(), available.height())
    left, top = available.x(), available.y()
    right, bottom = left + available.width(), top + available.height()
    below = anchor.bottom() + 1 + gap
    above = anchor.top() - gap
    x = max(left, min(anchor.center().x() - width // 2, right - width))

    if bottom - below >= height:
        return QRect(x, below, width, height)
    if above - top >= height:
        return QRect(x, above - height, width, height)

    beside = anchor.right() + 1 + gap
    before = anchor.left() - gap
    y = max(top, min(anchor.center().y() - height // 2, bottom - height))
    if right - beside >= width:
        return QRect(beside, y, width, height)
    if before - left >= width:
        return QRect(before - width, y, width, height)

    # Keep space for the prompt and a scrollable response on shorter screens.
    floor = min(height, 220)
    if bottom - below >= max(above - top, floor):
        return QRect(x, below, width, bottom - below)
    if above - top >= floor:
        return QRect(x, top, width, above - top)

    return QRect(x, y, width, height)
