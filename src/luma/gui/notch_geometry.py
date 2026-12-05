"""Geometry in AppKit screen points, from the lower-left origin."""

from dataclasses import dataclass
from math import isfinite


@dataclass(frozen=True, slots=True)
class Rect:
    x: float
    y: float
    width: float
    height: float

    @property
    def right(self) -> float:
        return self.x + self.width

    @property
    def top(self) -> float:
        return self.y + self.height

    @property
    def valid(self) -> bool:
        return self.width > 0 and self.height > 0 and all(
            isfinite(value) for value in (self.x, self.y, self.right, self.top)
        )

    def covers(self, other: "Rect", *, slop: float = 0) -> bool:
        return (self.valid and other.valid and self.x <= other.x + slop and self.y <= other.y + slop
                and self.right >= other.right - slop and self.top >= other.top - slop)

    def matches(self, other: "Rect") -> bool:
        return self.covers(other, slop=1) and other.covers(self, slop=1)


@dataclass(frozen=True, slots=True)
class Placement:
    frame: Rect
    # The part of the frame inside the hardware notch, in frame coordinates. Zero when floating.
    band_x: float = 0
    band_width: float = 0
    body_height: float = 30

    @property
    def notched(self) -> bool:
        return self.band_width > 0


ISLAND_BODY = 30
FLOATING_HEIGHT = 32


def _notch(screen: Rect, safe_top: float, left: Rect, right: Rect) -> bool:
    return (
        safe_top > 0 and left.valid and right.valid and
        screen.x <= left.x < left.right < right.x < right.right <= screen.right
        and abs(left.top - screen.top) <= 1 and abs(right.top - screen.top) <= 1
    )


def place_island(
    screen: Rect, visible: Rect, safe_top: float, left: Rect, right: Rect, *, without_notch: bool,
    content_width: float, content_height: float = ISLAND_BODY, safe_left: float = 0, safe_right: float = 0, safe_bottom: float = 0,
) -> Placement | None:
    """Hang the island from the notch, or float it below the menu bar on displays without one.

    Only the band inside the notch reaches into the menu bar, so menu items stay
    visible and clickable whatever the width of the body below.
    """
    insets = (safe_top, safe_left, safe_right, safe_bottom)
    if not screen.valid or not visible.valid or not all(isfinite(value) and value >= 0 for value in insets):
        return None
    if not all(isfinite(value) and value >= 0 for value in (content_width, content_height)):
        return None
    notched = _notch(screen, safe_top, left, right)
    if not notched and not without_notch:
        return None
    lower = max(screen.x + safe_left, visible.x) + 8
    upper = min(screen.right - safe_right, visible.right) - 8
    floor = max(visible.y, screen.y + safe_bottom) + 8
    max_body = min(160, screen.height * 0.25)
    if notched:
        band = right.x - left.right
        width = min(max(content_width, band + 56), 560, upper - lower)
        body = max(ISLAND_BODY, min(content_height, max_body))
        height = safe_top + body
        if width < band or screen.top - height < floor:
            return None
        x = min(max(left.right + band / 2 - width / 2, lower), upper - width)
        return Placement(Rect(x, screen.top - height, width, height), left.right - x, band, body)
    width = min(max(content_width, 160), 520, upper - lower)
    if width < 100:
        return None
    roof = min(visible.top, screen.top - max(safe_top, 36)) - 8
    body = max(FLOATING_HEIGHT, min(content_height, max_body))
    y = roof - body
    if y < floor:
        return None
    center = (screen.x + screen.right) / 2
    return Placement(Rect(min(max(center - width / 2, lower), upper - width), y, width, body), body_height=body)


def place_pill(
    screen: Rect, visible: Rect, safe_top: float, left: Rect, right: Rect, *, without_notch: bool,
    safe_left: float = 0, safe_right: float = 0, safe_bottom: float = 0,
) -> Rect | None:
    insets = (safe_top, safe_left, safe_right, safe_bottom)
    if not screen.valid or not visible.valid or not all(isfinite(value) and value >= 0 for value in insets):
        return None
    notched = (
        safe_top > 0 and left.valid and right.valid and
        screen.x <= left.x < left.right < right.x < right.right <= screen.right
        and abs(left.top - screen.top) <= 1 and abs(right.top - screen.top) <= 1
    )
    if not notched and not without_notch:
        return None
    center = (left.right + right.x) / 2 if notched else (screen.x + screen.right) / 2
    lower = max(screen.x + safe_left, visible.x) + 8
    upper = min(screen.right - safe_right, visible.right) - 8
    width, height = 206, 32
    if upper - lower < width:
        return None
    # Keep room for the menu bar to reveal even when the visible frame extends to the top edge.
    roof = min(visible.top, screen.top - max(safe_top, 36))
    y = roof - 8 - height
    if y < max(visible.y, screen.y + safe_bottom) + 8:
        return None
    return Rect(min(max(center - width / 2, lower), upper - width), y, width, height)
