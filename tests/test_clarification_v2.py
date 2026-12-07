import json
from dataclasses import replace
from datetime import datetime, timedelta

import pytest

from luma.agenda.request import MissingTime
from luma.agenda.sources import Target
from luma.core import controller
from luma.core.clarification import PendingRequest, Resolution, clarifications
from luma.core.questions import move_question, reminder_question


@pytest.fixture(autouse=True)
def reset_clarification():
    clarifications.clear()
    yield
    clarifications.clear()


def test_calendar_preserves_established_information_and_runs_once(monkeypatch):
    monkeypatch.setattr(controller, "calendar_target", lambda _stop: Target("mac", "Test"))
    calls = []

    def send(text, **options):
        return controller.process_command(text, on_tool_opened=calls.append, allow_direct_calendar=True, **options)

    assert "time" in send("Add a dentist appointment tomorrow")
    first = clarifications.current()
    assert first is not None
    tomorrow = datetime.now().date() + timedelta(days=1)
    assert isinstance(first.established, MissingTime) and first.established.day == tomorrow
    assert send("At three in the afternoon") == "How long should the event last?"
    second = clarifications.current()
    assert second is not None and second.token != first.token
    assert send("All day", clarification_token=first.token) == "That request has expired."
    changed = tomorrow + timedelta(days=2)
    send(f"actually, {changed.isoformat()}")
    assert "Adding" in send("45 minutes")
    assert [json.loads(tool.split(":", 1)[1])["draft"] for tool in calls if tool.startswith("calendar-add:")] == [{
        "title": "Dentist appointment", "day": changed.isoformat(), "start": "15:00", "end": "15:45",
        "repeat": None, "german": False,
    }]
    assert send("45 minutes", clarification_token=second.token) == "That request has expired."


def test_all_day_cancel_and_unrelated_input_do_not_reuse_old_request(monkeypatch):
    monkeypatch.setattr(controller, "calendar_target", lambda _stop: Target("mac", "Test"))
    calls = []

    def send(text, **options):
        return controller.process_command(text, on_tool_opened=calls.append, **options)

    send("Add a dentist appointment tomorrow")
    first = clarifications.current()
    assert first is not None
    assert send("cancel") == "Request cancelled."
    send("Add a dentist appointment tomorrow")
    send("calculate 9 plus 4")
    assert send("All day", clarification_token=first.token) == "That request has expired."
    assert not any(tool.startswith("calendar-add:") for tool in calls)
    send("Add a dentist appointment tomorrow")
    current = clarifications.current()
    assert current
    send("All day", clarification_token=current.token)
    actual = json.loads(calls[-1].split(":", 1)[1])
    assert actual["draft"]["start"] is None
    assert "Dentist appointment" == actual["draft"]["title"]


def test_expiration_and_format_reply():
    messages = []
    assert "format" in controller.process_command("convert this file", on_tool_opened=messages.append)
    first = clarifications.current()
    assert first is not None
    clarifications.set(replace(first, expires=0))
    assert controller.process_command("PNG", on_tool_opened=messages.append, clarification_token=first.token) == (
        "That request has expired."
    )
    controller.process_command("convert this file", on_tool_opened=messages.append)
    controller.process_command("PNG", on_tool_opened=messages.append)
    assert messages[-1] == "convert:image:PNG:"


def test_reminder_requests_the_time_then_exact_approval():
    pending = reminder_question("Remind me to call Alex", MissingTime("call Alex"))
    clarifications.set(pending)
    review = clarifications.reply("tomorrow at 15:00")
    assert isinstance(review, PendingRequest) and review.missing == "approval"
    assert "call Alex" in review.detail
    approved = clarifications.reply("Approve")
    assert isinstance(approved, Resolution) and approved.value == "remind me tomorrow at 15:00 to call Alex"


def test_move_requires_an_explicit_source_and_destination(tmp_path, monkeypatch):
    monkeypatch.setattr("luma.core.questions.Scope.grant", lambda path: path)
    pending = move_question("move this document")
    assert pending.missing == "source"
    source = tmp_path / "invoice.txt"
    source.write_text("invoice")
    next_question = pending.advance(source)
    assert isinstance(next_question, PendingRequest) and next_question.missing == "destination"
    assert source.read_text() == "invoice"


def test_fallback_panel_shows_clickable_choices(app):
    from PySide6.QtWidgets import QPushButton

    from luma.core.questions import conversion_question
    from luma.gui.command_center import CommandCenter

    center = CommandCenter()
    center.show()
    selected = []
    pending = conversion_question("Convert this file", "this file")
    center.show_clarification(pending, lambda token, action: selected.append((token, action)))
    app.processEvents()
    button = next(item for item in center.question_banner.findChildren(QPushButton) if item.text() == "PNG")
    assert button.isVisible()
    button.click()
    assert selected == [(pending.token, "PNG")]
    center.close()



def test_reminder_keeps_the_day_while_asking_for_a_time():
    calls = []
    reply = controller.process_command("Remind me tomorrow to call Alex", on_tool_opened=calls.append)
    assert reply == "What time should I remind you?"
    pending = clarifications.current()
    assert pending is not None and isinstance(pending.established, MissingTime)
    assert pending.established.day == datetime.now().date() + timedelta(days=1)
    assert controller.process_command("15:00", on_tool_opened=calls.append) == "Set this reminder?"
    assert controller.process_command("Decline", on_tool_opened=calls.append) == "Request cancelled."
