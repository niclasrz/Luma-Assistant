"""Answering the island's calendar question by voice or text: “yes”, “no” and “undo”."""

import json
import os
from time import monotonic
from typing import ClassVar
from unittest.mock import Mock

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import numpy as np
import pytest
from PySide6.QtCore import QObject, QSettings, QThread, Signal
from PySide6.QtTest import QTest

from luma.agenda import answer, sources
from luma.core import controller
from luma.core.command import Intent
from luma.gui import voice_worker, worker_manager
from luma.gui import window as module
from luma.gui.context_menu import LumaContextMenu
from luma.gui.window_settings import WindowSettings
from luma.nlu.router import route_command
from luma.search import catalog


@pytest.fixture(autouse=True)
def no_question():
    answer.close()
    yield
    answer.close()


@pytest.fixture
def quiet(monkeypatch):
    monkeypatch.setattr(controller, "log_command", lambda **kwargs: None)


def _wait_for(check, timeout=5.0):
    deadline = monotonic() + timeout
    while not check() and monotonic() < deadline:
        QTest.qWait(20)
    return check()


# Recognising answers ------------------------------------------------------------------------

@pytest.mark.parametrize(("text", "choice", "german"), [
    ("Yes.", "add", False), ("Yeah!", "add", False), ("yes please", "add", False), ("Sure", "add", False),
    ("Add it", "add", False), ("Okay, add it.", "add", False), ("Go ahead", "add", False),
    ("Hey Luma, yes.", "add", False), ("Yes, Luma", "add", False),
    ("Ja.", "add", True), ("Ja, bitte.", "add", True), ("Trag es ein.", "add", True), ("Ja, mach das", "add", True),
    ("No.", "cancel", False), ("No thanks.", "cancel", False), ("Cancel", "cancel", False),
    ("Never mind", "cancel", False), ("Don’t add it.", "cancel", False),
    ("Nein.", "cancel", True), ("Nein danke", "cancel", True), ("Abbrechen", "cancel", True), ("Lass es", "cancel", True),
])
def test_short_replies_answer_the_question_to_add(text, choice, german):
    answer.ask("add", "Dentist")
    assert answer.parse(text) == answer.Answer(choice, german)


@pytest.mark.parametrize("text", [
    # Speech recognition makes these from background sound, so they never approve anything.
    "Okay", "OK.", "Thank you.", "you",
    "add dentist tomorrow at 3", "yes but at 4 instead", "undo", "what's the weather", "",
])
def test_other_words_do_not_answer_it(text):
    answer.ask("add", "Dentist")
    assert answer.parse(text) is None


@pytest.mark.parametrize(("text", "german"), [
    ("Undo", False), ("Undo that.", False), ("Oops, undo", False), ("Remove it", False), ("Cancel that", False),
    ("Rückgängig", True), ("Mach das rückgängig.", True), ("Wieder entfernen", True),
])
def test_undo_answers_only_after_adding(text, german):
    answer.ask("undo", "Dentist")
    assert answer.parse(text) == answer.Answer("undo", german)
    assert answer.parse("yes") is None and answer.parse("no") is None


def test_nothing_is_an_answer_without_a_question():
    assert answer.parse("yes") is None and answer.read("yes") is None
    assert route_command("yes").intent is not Intent.ANSWER_EVENT


def test_only_the_next_request_answers():
    answer.ask("add", "Dentist")
    assert route_command("Yes.").intent is Intent.ANSWER_EVENT
    # Another request in between leaves the question to the island's buttons.
    assert route_command("what's the weather tomorrow").intent is Intent.WEATHER
    assert route_command("yes").intent is not Intent.ANSWER_EVENT
    # Checking a reply without routing it changes nothing.
    answer.ask("add", "Dentist")
    assert answer.parse("thank you") is None
    assert route_command("ja bitte") == route_command("ja bitte")
    assert route_command("ja bitte").target == "add"


def test_a_new_event_replaces_the_question():
    answer.ask("add", "Dentist")
    assert route_command("add lunch with Max tomorrow at 12").intent is Intent.ADD_EVENT
    assert answer.asking() is None


def test_the_model_cannot_approve_events():
    from luma.ai.interpreter import CommandInterpreter

    interpreter = CommandInterpreter.__new__(CommandInterpreter)
    command = interpreter._parse_response(json.dumps({"intent": "answer_event", "target": "add"}))
    assert command.intent is Intent.UNKNOWN


# Carrying them out --------------------------------------------------------------------------

@pytest.mark.parametrize(("question", "text", "tool", "reply"), [
    ("add", "Yes, add it.", "calendar-answer:add", "Adding “Dentist” to your calendar."),
    ("add", "Ja, bitte", "calendar-answer:add", "„Dentist“ wird eingetragen."),
    ("add", "No thanks", "calendar-answer:cancel", "Okay. Nothing was added to your calendar."),
    ("add", "Nein", "calendar-answer:cancel", "Okay, nichts eingetragen."),
    ("undo", "Undo that", "calendar-answer:undo", "Removing “Dentist” from your calendar."),
])
def test_an_answer_goes_to_the_island(question, text, tool, reply, quiet):
    answer.ask(question, "Dentist")
    tools, outcomes = [], []
    assert controller.process_command(text, on_tool_opened=tools.append, on_outcome=outcomes.append) == reply
    assert tools == [tool] and outcomes == [True]


def test_a_question_closed_meanwhile_is_not_answered(quiet):
    answer.ask("add", "Dentist")
    command = route_command("yes")
    answer.close()
    tools = []
    result = controller._answer_event(
        controller.ActionRequest(command=command, input_text="yes", source="voice"), tools.append)
    assert not result.success and tools == []


# Listening for the answer -------------------------------------------------------------------

def _answer_worker(monkeypatch, transcript, *, record=None):
    monkeypatch.setattr(voice_worker, "record_audio", record or (lambda **kwargs: np.zeros(1, dtype=np.float32)))
    monkeypatch.setattr(voice_worker, "transcribe_audio", lambda audio, language=None: transcript)
    processed = []
    monkeypatch.setattr(voice_worker, "process_command",
                        lambda text, **kwargs: processed.append(text) or "Adding “Dentist” to your calendar.")
    worker = voice_worker.VoiceWorker(answer=lambda text: answer.parse(text) is not None)
    signals = {"ended": [], "results": [], "transcripts": [], "errors": []}
    worker.answer_ended.connect(lambda: signals["ended"].append(True))
    worker.result_ready.connect(signals["results"].append)
    worker.transcript_ready.connect(signals["transcripts"].append)
    worker.error_occurred.connect(signals["errors"].append)
    return worker, processed, signals


def test_a_spoken_yes_is_heard_without_the_wake_word(monkeypatch):
    answer.ask("add", "Dentist")
    recorded = []

    def record(**options):
        recorded.append(options)
        return np.zeros(1, dtype=np.float32)

    worker, processed, signals = _answer_worker(monkeypatch, "Yes, add it.", record=record)
    worker.run()
    assert recorded[0]["max_duration"] == voice_worker.ANSWER_SECONDS
    assert processed == ["Yes, add it."] and worker.answered
    assert signals["results"] == ["Adding “Dentist” to your calendar."] and signals["ended"] == []


def test_silence_ends_listening_quietly(monkeypatch):
    answer.ask("add", "Dentist")

    def silence(**options):
        raise TimeoutError("No speech detected.")

    worker, processed, signals = _answer_worker(monkeypatch, "", record=silence)
    worker.run()
    assert signals["ended"] == [True] and processed == [] and signals["errors"] == [] and signals["results"] == []


@pytest.mark.parametrize("heard", ["Thank you.", "What's the weather tomorrow?", "Add lunch tomorrow at 12"])
def test_other_speech_while_listening_is_dropped(monkeypatch, heard):
    answer.ask("add", "Dentist")
    worker, processed, signals = _answer_worker(monkeypatch, heard)
    worker.run()
    assert signals["ended"] == [True] and processed == [] and signals["transcripts"] == []
    # Nothing was routed, so the question can still be answered.
    assert answer.parse("yes") is not None


def test_a_question_answered_by_click_meanwhile_is_not_answered_again(monkeypatch):
    answer.ask("add", "Dentist")

    def transcribe(audio, language=None):
        answer.close()
        return "Yes."

    worker, processed, signals = _answer_worker(monkeypatch, "Yes.")
    monkeypatch.setattr(voice_worker, "transcribe_audio", transcribe)
    worker.run()
    assert processed == [] and signals["ended"] == [True]


class FakeVoice(QObject):
    files_ready = Signal(object)
    file_opened = Signal(object, object)
    tool_requested = Signal(str)
    selection_ready = Signal(object, str)
    processing_started = Signal()
    transcript_ready = Signal(str)
    progress = Signal(str, int)
    result_ready = Signal(str)
    error_occurred = Signal(str)
    answer_ended = Signal()
    finished = Signal()
    created: ClassVar[list["FakeVoice"]] = []

    def __init__(self, *args, answer=None, **kwargs):
        super().__init__()
        self.answer = answer
        self.answered = False
        self.interrupted = False
        FakeVoice.created.append(self)

    def start(self) -> None:
        pass

    def requestInterruption(self) -> None:
        self.interrupted = True

    def finish_recording(self) -> None:
        pass


@pytest.fixture
def manager(app, monkeypatch):
    FakeVoice.created = []
    monkeypatch.setattr(worker_manager, "VoiceWorker", FakeVoice)
    monkeypatch.setattr(worker_manager, "microphone_permission", lambda deliver: True)
    manager = worker_manager.WorkerManager()
    events = []
    manager.answer_listening.connect(lambda: events.append("listening"))
    manager.answer_ended.connect(lambda: events.append("ended"))
    manager.listening_started.connect(lambda: events.append("recording"))
    manager.events = events  # type: ignore[attr-defined]
    return manager


def accept(text: str) -> bool:
    return text == "yes"


def test_listening_starts_after_the_request_that_asked(manager):
    manager.start_voice()
    request = FakeVoice.created[-1]
    manager.listen_for_answer(accept)
    assert manager.voice_worker is request and manager.events == ["recording"]
    request.finished.emit()
    listening = FakeVoice.created[-1]
    assert listening is not request and listening.answer is accept and manager.voice_worker is listening
    assert manager.events == ["recording", "listening"] and manager.listening_for_answer()


def test_choosing_in_the_island_stops_listening_quietly(manager):
    cancelled = []
    manager.voice_cancelled.connect(lambda: cancelled.append(True))
    manager.listen_for_answer(accept)
    listening = FakeVoice.created[-1]
    manager.stop_answer()
    assert listening.interrupted and manager.events == ["listening", "ended"] and cancelled == []
    assert not manager.listening_for_answer()
    listening.finished.emit()
    assert manager.voice_worker is None


def test_an_answer_already_heard_is_not_stopped(manager):
    manager.listen_for_answer(accept)
    listening = FakeVoice.created[-1]
    listening.answered = True
    manager.stop_answer()
    assert not listening.interrupted and manager.events == ["listening"]


def test_the_voice_shortcut_takes_over_from_listening(manager):
    manager.listen_for_answer(accept)
    listening = FakeVoice.created[-1]
    manager.start_voice()
    assert listening.interrupted and manager.events == ["listening", "ended"]
    listening.finished.emit()
    recording = FakeVoice.created[-1]
    assert recording is not listening and recording.answer is None
    assert manager.events == ["listening", "ended", "recording"]


def test_escape_while_listening_stops_quietly(manager):
    cancelled = []
    manager.voice_cancelled.connect(lambda: cancelled.append(True))
    manager.listen_for_answer(accept)
    manager.cancel_voice()
    assert FakeVoice.created[-1].interrupted and cancelled == [] and manager.events == ["listening", "ended"]


def test_silence_is_reported_once(manager, app):
    manager.listen_for_answer(accept)
    listening = FakeVoice.created[-1]
    listening.answer_ended.emit()
    app.processEvents()
    assert manager.events == ["listening", "ended"]


# The window ---------------------------------------------------------------------------------

@pytest.fixture
def make_window(app, tmp_path, monkeypatch):
    db = tmp_path / "db"
    catalog.save_folders(db, [])
    preferences = QSettings(str(tmp_path / "preferences.ini"), QSettings.Format.IniFormat)
    monkeypatch.setattr(module, "database_path", lambda: db)
    monkeypatch.setattr(module, "WindowSettings", lambda: WindowSettings(preferences))
    monkeypatch.setattr(module.LumaWindow, "_start_services", lambda self: None)
    monkeypatch.setattr(LumaContextMenu, "refresh_microphones", lambda self: None)
    created: list[module.LumaWindow] = []

    def create() -> module.LumaWindow:
        window = module.LumaWindow()
        window.show()
        # A stand-in island that shows every question.
        window._notch = Mock()
        window._notch.ask.return_value = True
        created.append(window)
        return window

    yield create
    for window in created:
        if window._agenda is not None:
            window._agenda.cancel()
        window._notch = None
        for thread in window.findChildren(QThread):
            thread.wait(2000)
        window._finish_shutdown_if_ready()
        window._shutdown_deadline.stop()
        window.deleteLater()
    app.processEvents()


def _calendar(window, monkeypatch):
    calls = []
    writer = window._agenda_writer()

    def add(draft, stop, *, kind, target, request_id):
        calls.append(("add", draft.title, kind))
        return sources.Saved("mac", "Work", "event-1")

    def undo(saved, title, stop):
        calls.append(("undo", saved.identifier, title))

    writer._add, writer._undo = add, undo
    monkeypatch.setattr(controller, "calendar_target", lambda stop: sources.Target("mac", "Work"))
    return calls


def _say(window, text: str) -> str:
    """Run a request as the voice worker does, delivering its tools through the voice manager."""
    tools: list[str] = []
    reply = controller.process_command(text, source="voice", on_tool_opened=tools.append)
    for tool in tools:
        window.manager.tool_requested.emit(tool)
    return reply


def test_saying_yes_adds_the_event_and_undo_removes_it(make_window, monkeypatch, quiet):
    window = make_window()
    calls = _calendar(window, monkeypatch)
    listened = []
    monkeypatch.setattr(window.manager, "listen_for_answer", listened.append)
    assert _say(window, "add dentist tomorrow at 3pm").startswith("Add “Dentist” on ")
    assert window._event_question == "add" and answer.asking() is not None and calls == []
    # A spoken request listens for the answer; only an answer counts.
    assert len(listened) == 1 and listened[0]("Yes.") and not listened[0]("Thank you.")
    assert _say(window, "Yes.") == "Adding “Dentist” to your calendar."
    assert _wait_for(lambda: window._event_question == "undo")
    assert calls == [("add", "Dentist", "mac")]
    assert (window._last_response or "").startswith("Added “Dentist”")
    assert _say(window, "undo") == "Removing “Dentist” from your calendar."
    assert _wait_for(lambda: len(calls) == 2)
    assert calls[1] == ("undo", "event-1", "Dentist") and window._event_question == ""


def test_saying_no_adds_nothing(make_window, monkeypatch, quiet):
    window = make_window()
    calls = _calendar(window, monkeypatch)
    monkeypatch.setattr(window.manager, "listen_for_answer", lambda accept: None)
    _say(window, "add dentist tomorrow at 3pm")
    shown = []
    monkeypatch.setattr(window, "_display_result", lambda text, **kwargs: shown.append(text))
    assert _say(window, "no thanks") == "Okay. Nothing was added to your calendar."
    QTest.qWait(100)
    # The reply says it once; the island doesn't announce it again.
    assert calls == [] and window._agenda.pending is None and shown == []
    assert window._event_question == "" and answer.asking() is None


def test_a_typed_request_does_not_open_the_microphone(make_window, monkeypatch, quiet):
    window = make_window()
    _calendar(window, monkeypatch)
    listened = []
    monkeypatch.setattr(window.manager, "listen_for_answer", listened.append)
    tools: list[str] = []
    controller.process_command("add dentist tomorrow at 3pm", on_tool_opened=tools.append)
    window._on_tool_requested(tools[0])
    assert window._event_question == "add" and listened == []


def test_a_clear_typed_request_adds_and_undo_removes_the_provider_event(make_window, monkeypatch, quiet):
    window = make_window()
    calls = _calendar(window, monkeypatch)
    center = window._ensure_command_center()
    assert center is not None
    center.present()
    center.chat.question.setText("Trag morgen um 15 Uhr einen Zahnarzttermin ein")
    center.chat._send()
    assert _wait_for(lambda: center.status_action.isVisible())
    assert calls == [("add", "Zahnarzttermin", "mac")]
    assert window._event_question == "undo" and center.status_action.text() == "Rückgängig"
    center.status_action.click()
    assert _wait_for(lambda: len(calls) == 2)
    assert calls[-1] == ("undo", "event-1", "Zahnarzttermin")


def test_explicit_spoken_creation_skips_confirmation_when_enabled(make_window, monkeypatch, quiet):
    import numpy as np

    from luma.gui import voice_worker

    window = make_window()
    calls = _calendar(window, monkeypatch)
    monkeypatch.setattr(voice_worker, "record_audio", lambda **kwargs: np.zeros(32, dtype=np.float32))
    monkeypatch.setattr(voice_worker, "transcribe_audio", lambda audio, **kwargs: "Add gym tomorrow at 18:00")
    window.manager._start(voice_worker.VoiceWorker())
    assert _wait_for(lambda: window._event_question == "undo")
    assert calls == [("add", "Gym", "mac")]
    assert (window._last_response or "").startswith("Added “Gym”")


def test_passive_wake_recording_can_only_propose_an_event(make_window, monkeypatch, quiet):
    import numpy as np

    from luma.gui import voice_worker

    window = make_window()
    calls = _calendar(window, monkeypatch)
    listened = []
    monkeypatch.setattr(window.manager, "listen_for_answer", listened.append)
    monkeypatch.setattr(voice_worker, "transcribe_audio", lambda audio, **kwargs: "Luma, add gym tomorrow at 18:00")
    window.manager._start(voice_worker.VoiceWorker(audio=np.zeros(32, dtype=np.float32)))
    assert _wait_for(lambda: window._event_question == "add")
    assert calls == [] and listened == []


def test_clicking_in_the_island_closes_the_question_and_stops_listening(make_window, monkeypatch, quiet):
    window = make_window()
    calls = _calendar(window, monkeypatch)
    stopped = []
    monkeypatch.setattr(window.manager, "listen_for_answer", lambda accept: None)
    monkeypatch.setattr(window.manager, "stop_answer", lambda: stopped.append(True))
    _say(window, "add dentist tomorrow at 3pm")
    window._island_action("approval", "Cancel")
    assert stopped and answer.asking() is None and window._event_question == ""
    # A late “yes” finds nothing to answer.
    assert route_command("yes").intent is not Intent.ANSWER_EVENT
    window._on_tool_requested("calendar-answer:add")
    QTest.qWait(100)
    assert calls == []


def test_undo_does_not_answer_the_question_to_add(make_window, monkeypatch, quiet):
    window = make_window()
    calls = _calendar(window, monkeypatch)
    monkeypatch.setattr(window.manager, "listen_for_answer", lambda accept: None)
    _say(window, "add dentist tomorrow at 3pm")
    window._on_tool_requested("calendar-answer:undo")
    QTest.qWait(100)
    assert calls == [] and window._event_question == "add" and window._agenda.pending is not None


def test_listening_shows_on_the_orb_and_ends_where_it_began(make_window):
    window = make_window()
    window.reply.hide()
    window.manager.answer_listening.emit()
    assert window.orb.state is module.OrbState.LISTENING
    window.manager.answer_ended.emit()
    assert window.orb.state is module.OrbState.IDLE
