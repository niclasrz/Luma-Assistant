"""Exercise adaptive results through the shared presentation and desktop entry points."""

from pathlib import Path
from unittest.mock import Mock

import pytest
from PySide6.QtCore import QEvent, QSettings, Qt
from PySide6.QtWidgets import QWidget

from luma.core.command import Intent
from luma.core.controller import process_command
from luma.core.presentation import ResultCard
from luma.gui.notch_geometry import Rect, place_island
from luma.gui.status_pill import Indication, Presentation, Status, StatusPill
from luma.gui.windows_overlay import WindowsOverlay
from luma.nlu.router import route_command
from luma.web.search import Need, plan_lookup


@pytest.mark.parametrize(("question", "target"), [
    ("Weather in Zürich, Switzerland", "today:Zürich, Switzerland"),
    ("Wetter in Zürich, Schweiz", "today:Zürich, Schweiz"),
    ("Wie wird das Wetter in Wien morgen?", "tomorrow:Wien"),
    ("What is the weather for tomorrow in London?", "tomorrow:London"),
    ("What was the weather yesterday in Köln?", "yesterday:Köln"),
])
def test_named_weather_routes_the_period_and_location(question, target):
    command = route_command(question)
    assert command.intent is Intent.WEATHER
    assert command.target == target


def test_weather_without_city_never_requests_system_location(monkeypatch):
    system_location = Mock(side_effect=AssertionError("Desktop weather must not use system location"))
    named = Mock(side_effect=AssertionError("Private request must not reach the geocoder"))
    monkeypatch.setattr("luma.core.controller.get_weather_service", system_location)
    monkeypatch.setattr("luma.core.controller.OpenMeteoProvider", named)
    monkeypatch.setattr("luma.core.controller.log_command", Mock())
    assert "Name a city" in process_command("Wetter", source="chat")
    assert "File not found" in process_command("Öffne mein Kalenderdokument über das Wetter in Wien", source="voice")
    system_location.assert_not_called()
    named.assert_not_called()


@pytest.mark.parametrize("question", [
    "Search the web for my calendar at https://example.org/",
    "Zeige die Termine in meinem Kalender von https://example.org/",
])
def test_private_intent_takes_precedence_over_a_url(question):
    assert plan_lookup(question).need is Need.LOCAL


def test_new_requests_replace_visible_results_and_public_preview_can_be_revoked(app):
    renderer = Mock()
    pill = StatusPill(renderer)
    pill.begin("chat", Status.THINKING)
    assert renderer.present.call_args.args[0].presentation is Presentation.COMPACT
    pill.begin("chat", Status.READING_SOURCES, total=3)
    assert renderer.present.call_args.args[0].presentation is Presentation.OPERATION
    pill.finish("chat", Status.READY, text="A long public answer. " * 35)
    preview = renderer.present.call_args.args[0]
    assert preview.presentation is Presentation.TEXT
    assert preview.detail.endswith("…") and len(preview.detail) <= 320
    pill.refresh(public_results=False)
    assert renderer.present.call_args.args[0] == Indication(Status.READY)
    pill.begin("chat", Status.THINKING)
    pill.finish("chat", Status.RESULT, card=ResultCard("Calculator", ("4 × 9 = 36",)))
    assert renderer.present.call_args.args[0].presentation is Presentation.STRUCTURED
    assert pill._expiry.isActive()
    pill.begin("voice", Status.LISTENING)
    assert renderer.present.call_args.args[0] == Indication(Status.LISTENING)
    assert not pill._expiry.isActive()
    pill.close()


def test_expanded_geometry_remains_below_menu_items_on_offset_display():
    screen = Rect(-1470, 300, 1470, 956)
    visible = Rect(-1470, 300, 1470, 924)
    left, right = Rect(-1470, 1224, 646, 32), Rect(-646, 1224, 646, 32)
    place = place_island(screen, visible, 32, left, right, without_notch=False, content_width=440, content_height=950)
    assert place is not None and place.notched
    assert place.frame.top == screen.top
    assert place.frame.y + place.body_height == visible.top
    assert place.frame.x + place.band_x == left.right and place.band_width == right.x - left.right
    assert place.body_height == 160


def test_cross_platform_renderer_expands_without_becoming_focusable(app, tmp_path: Path, monkeypatch):
    from luma.gui.display_options import DisplayOptions

    monkeypatch.setattr("luma.gui.windows_overlay.notifications_allowed", lambda: True)
    monkeypatch.setattr("luma.gui.windows_overlay.system_display_options", lambda: DisplayOptions(reduce_motion=True))
    anchor = QWidget()
    anchor.show()
    settings = QSettings(str(tmp_path / "overlay.ini"), QSettings.Format.IniFormat)
    clear = Mock()
    renderer = WindowsOverlay(anchor, settings, clear)
    try:
        assert renderer.present(Indication(Status.LISTENING))
        compact = renderer.geometry()
        assert renderer.present(Indication(Status.READY, text="A public sourced answer with a second line. " * 4))
        expanded = renderer.geometry()
        assert expanded.top() == compact.top() and expanded.height() > compact.height()
        assert renderer.windowFlags() & Qt.WindowType.WindowDoesNotAcceptFocus
        assert renderer.windowFlags() & Qt.WindowType.WindowTransparentForInput
        monkeypatch.setattr("luma.gui.windows_overlay.notifications_allowed", lambda: False)
        renderer._check_screen()
        clear.assert_called_once()
        assert not renderer.present(Indication(Status.READY))
        assert not renderer.isVisible() and not renderer._check.isActive()
    finally:
        renderer.close()
        app.sendPostedEvents(renderer, QEvent.Type.DeferredDelete)
        anchor.close()
