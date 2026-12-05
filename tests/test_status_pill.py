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


class Buttons(Capture):
    """A renderer that can show buttons, like the Dynamic Island."""

    def __init__(self):
        super().__init__()
        self.on_action = None

    def press(self, action):
        assert self.on_action is not None
        self.on_action(action)


def test_questions_show_buttons_and_report_the_choice(app):
    from PySide6.QtTest import QSignalSpy

    from luma.core.presentation import ResultCard

    view = Buttons()
    pill = StatusPill(view)
    chosen = QSignalSpy(pill.action_chosen)
    pill.begin("voice", Status.THINKING)
    card = ResultCard("Organize your Desktop?", ("Move 4 files into 3 folders", "Documents 2 · Audio 1 · Screenshots 1"))
    assert pill.ask("approval", card, ("Approve", "Review", "Cancel"))
    # A question outranks a running voice request and stays until it is answered.
    assert view.current is not None and view.current.actions == ("Approve", "Review", "Cancel")
    assert view.current.title == "Organize your Desktop?"
    assert view.current.detail.splitlines() == list(card.rows)
    pill.finish("voice", Status.READY)
    assert view.current.actions
    view.press("Approve")
    assert chosen.count() == 1 and chosen.at(0) == ["approval", "Approve"]
    view.press("Delete everything")
    assert chosen.count() == 1
    pill.finish("approval")
    assert view.current is None or not view.current.actions


def test_questions_need_an_island_that_can_show_buttons(app):
    from luma.core.presentation import ResultCard

    pill = StatusPill(Capture())
    assert not pill.interactive
    assert not pill.ask("approval", ResultCard("Organize your Desktop?", ("Move 1 file",)), ("Approve",))
    assert "approval" not in pill._active


def test_the_island_grows_to_three_lines_at_most(app):
    from luma.core.presentation import ResultCard
    from luma.gui.status_pill import MAX_LINES

    rows = ("one", "two", "three", "four", "five")
    assert Indication(Status.RESULT, card=ResultCard("Title", rows[:2])).detail.count("\n") == 1
    assert Indication(Status.RESULT, card=ResultCard("Title", rows)).detail.splitlines() == list(rows[:MAX_LINES])
    assert MAX_LINES == 3


def test_the_island_is_on_unless_turned_off_and_ignores_quiet_mode(tmp_path):
    from PySide6.QtCore import QSettings

    from luma.gui.status_pill import (
        PILL_ENABLED,
        PILL_WITHOUT_NOTCH,
        island_enabled,
        island_without_notch,
    )

    settings = QSettings(str(tmp_path / "island.ini"), QSettings.Format.IniFormat)
    assert island_enabled(settings)
    assert island_without_notch(settings)
    settings.setValue("feedback/quiet", True)
    assert island_enabled(settings)
    settings.setValue(PILL_WITHOUT_NOTCH, False)
    assert not island_without_notch(settings)
    assert island_enabled(settings)
    settings.setValue(PILL_ENABLED, False)
    assert not island_enabled(settings)


def test_hidden_progress_and_fast_result_recover_when_the_renderer_returns(app):
    from unittest.mock import Mock

    from luma.core.presentation import ResultCard

    view = Mock()
    view.present.return_value = False
    pill = StatusPill(view)
    pill.begin("chat", Status.WEATHER)
    pill.refresh()
    assert pill._retry.isActive()
    assert view.present.call_args.args[0] == Indication(Status.WEATHER)

    result = ResultCard("Calculator", ("20 + 20 = 40",))
    pill.finish("chat", Status.RESULT, card=result)
    assert pill._retry.isActive() and pill._expiry.isActive()
    view.present.return_value = True
    pill._retry.timeout.emit()
    assert view.present.call_args.args[0] == Indication(Status.RESULT, card=result)
    assert pill._expiry.remainingTime() >= 5_000
    assert not pill._retry.isActive()
    pill.close()


def test_a_new_request_stops_the_previous_result_timer(app):
    from PySide6.QtTest import QTest

    view = Capture()
    pill = StatusPill(view)
    pill.begin("chat", Status.THINKING)
    pill.finish("chat", Status.RESULT, value="40")
    pill._expiry.start(20)
    pill.begin("chat", Status.SEARCHING_WEB)
    QTest.qWait(40)
    assert view.current == Indication(Status.SEARCHING_WEB)
    assert not pill._expiry.isActive()
    pill.close()
