from dataclasses import replace

from luma.gui.notch_geometry import Rect, place_pill
from luma.gui.status_pill import Indication, Status, StatusPill

EMPTY = Rect(0, 0, 0, 0)


def test_notch_center_and_menu_bar_reservation_on_secondary_display():
    screen = Rect(-1470, 300, 1470, 956)
    left = Rect(-1470, 1224, 645.5, 32)
    right = Rect(-645.5, 1224, 645.5, 32)
    visible = replace(screen, height=923)
    pill = place_pill(screen, visible, 32, left, right, without_notch=False)
    assert pill is not None and pill == Rect(-838, 1180, 206, 32)
    assert visible.covers(pill)
    assert pill.top <= screen.top - 36 - 8
    assert place_pill(screen, screen, 32, left, right, without_notch=False) == pill


def test_notchless_opt_in_no_fit_and_side_safe_areas():
    screen = Rect(1470, -500, 1920, 1080)
    assert place_pill(screen, screen, 0, EMPTY, EMPTY, without_notch=False) is None
    pill = place_pill(screen, screen, 0, EMPTY, EMPTY, without_notch=True)
    assert pill == Rect(2327, 504, 206, 32)
    assert place_pill(screen, screen, 0, EMPTY, EMPTY, without_notch=True, safe_left=1760) is None
    tiny = Rect(1470, -500, 210, 70)
    assert place_pill(screen, tiny, 0, EMPTY, EMPTY, without_notch=True) is None


class Capture:
    def __init__(self):
        self.current: Indication | None = None
        self.history: list[Indication] = []
        self.closed = False

    def present(self, indication: Indication) -> bool:
        self.current = indication
        self.history.append(indication)
        return True

    def hide(self) -> None:
        self.current = None

    def close(self) -> None:
        self.closed = True


def test_existing_events_preempt_background_and_expire(app):
    view = Capture()
    pill = StatusPill(view)
    pill.begin("image", Status.CONVERTING, 1, 5)
    assert view.current == Indication(Status.CONVERTING, 1, 5)
    pill.finish("voice", Status.WAKE)
    pill.begin("voice", Status.LISTENING)
    assert view.current == Indication(Status.LISTENING_AFTER_WAKE)
    assert not pill._expiry.isActive()
    pill.finish("automation", Status.AUTOMATION)
    assert view.current == Indication(Status.LISTENING_AFTER_WAKE)
    pill.begin("voice", Status.THINKING)
    pill.begin("image", Status.CONVERTING, 4, 5)
    assert view.current == Indication(Status.THINKING)
    pill.finish("voice", Status.READY)
    assert view.current == Indication(Status.READY)
    assert pill._expiry.isActive()
    pill._expiry.stop()
    pill._expire()
    assert view.current == Indication(Status.CONVERTING, 4, 5)
    pill.finish("image", only_active=True)
    pill.finish("image", Status.CONVERTED, only_active=True)
    assert view.current is None and not pill._expiry.isActive()
    pill.close()
    assert view.closed


def test_terminal_status_holds_and_progress_is_bounded_and_reuses_fixed_labels(app):
    view = Capture()
    pill = StatusPill(view)
    pill.begin("image", Status.CONVERTING, 0, 5)
    pill.begin("image", Status.CONVERTING, 1, 5)
    assert len(view.history) == 1
    pill.finish("image", Status.ERROR, only_active=True)
    assert view.current == Indication(Status.ERROR)
    assert Indication(Status.ERROR).label == "Check Luma"
    assert Indication(Status.CONVERTING, 4, 5).label == "Converting · 4/5"
    assert Indication(Status.CONVERTING, 50000, 50000).label == "Converting"
    pill.clear()
    assert view.current is None and not pill._expiry.isActive()
    pill.close()
