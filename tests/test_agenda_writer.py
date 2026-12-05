import time
from datetime import date
from datetime import time as clock

import pytest
from PySide6.QtCore import QCoreApplication

from luma.agenda import sources
from luma.agenda.request import EventDraft
from luma.gui import agenda_writer
from luma.gui.agenda_writer import AgendaWriter, Proposal, proposal_from
from luma.integrations.google_calendar import CalendarError
from luma.integrations.http import NetworkError

DRAFT = EventDraft("Dentist", date(2026, 12, 4), clock(15), clock(16))
SAVED = sources.Saved("mac", "Work", "event-1")


def wait(writer: AgendaWriter) -> None:
    deadline = time.monotonic() + 5
    while writer.busy and time.monotonic() < deadline:
        QCoreApplication.processEvents()
        time.sleep(0.01)
    QCoreApplication.processEvents()


@pytest.fixture
def calls():
    return []


@pytest.fixture
def writer(app, calls):
    def add(draft, stop, *, kind, target, request_id):
        calls.append(("add", draft.title, kind))
        return SAVED

    def undo(saved, title, stop):
        calls.append(("undo", saved.identifier, title))

    made = AgendaWriter(add=add, undo=undo)
    yield made
    made.deleteLater()


def test_nothing_is_saved_until_approved_and_undo_removes_it(writer, calls):
    added, removed = [], []
    writer.added.connect(lambda proposal, saved: added.append((proposal, saved)))
    writer.removed.connect(removed.append)
    proposal = Proposal(DRAFT, sources.Target("mac", "Work"))
    writer.propose(proposal)
    assert calls == []
    assert writer.approve()
    wait(writer)
    assert calls == [("add", "Dentist", "mac")]
    assert added == [(proposal, SAVED)]
    assert writer.pending is None and not writer.approve()
    assert writer.undo()
    wait(writer)
    assert calls[-1] == ("undo", "event-1", "Dentist")
    assert removed == [proposal] and not writer.undo()


def test_undo_works_the_moment_it_is_offered(writer, calls):
    undone = []

    def offered(_proposal, _saved):
        # The island offers Undo as soon as the event is saved; choosing it at once must not be lost.
        undone.append(writer.undo())

    writer.added.connect(offered)
    writer.propose(Proposal(DRAFT, sources.Target("mac", "Work")))
    assert writer.approve()
    deadline = time.monotonic() + 5
    while len(calls) < 2 and time.monotonic() < deadline:
        QCoreApplication.processEvents()
        time.sleep(0.01)
    wait(writer)
    assert undone == [True]
    assert calls == [("add", "Dentist", "mac"), ("undo", "event-1", "Dentist")] and not writer.busy


def test_a_browser_target_is_never_saved_from_luma(writer, calls):
    writer.propose(Proposal(DRAFT, sources.Target("browser", "Google Calendar")))
    assert not writer.approve()
    assert calls == []


def test_cancel_and_expiry_drop_the_proposal(writer, monkeypatch, calls):
    expired = []
    writer.expired.connect(lambda: expired.append(True))
    writer.propose(Proposal(DRAFT, sources.Target("mac", "Work")))
    writer.discard()
    assert not writer.approve()
    writer.propose(Proposal(DRAFT, sources.Target("mac", "Work")))
    writer._expire()
    assert expired == [True] and writer.pending is None and calls == []


@pytest.mark.parametrize(("error", "message"), [
    (CalendarError("Calendar has no default calendar"), "Calendar has no default calendar"),
    (NetworkError("offline"), "Couldn't reach your calendar"),
])
def test_failures_are_reported_and_nothing_is_kept_for_undo(app, error, message):
    def add(*_args, **_kwargs):
        raise error

    writer = AgendaWriter(add=add)
    failures = []
    writer.failed.connect(failures.append)
    writer.propose(Proposal(DRAFT, sources.Target("google", "Me")))
    assert writer.approve()
    wait(writer)
    assert failures and failures[0].startswith(message)
    assert writer.last is None
    writer.deleteLater()


def test_proposals_from_the_controller_are_validated():
    payload = {"draft": {"title": "Dentist", "day": "2026-12-04", "start": "15:00", "end": "16:00"},
               "target": {"kind": "mac", "name": "Work"}}
    assert proposal_from(payload) == Proposal(DRAFT, sources.Target("mac", "Work"))
    with pytest.raises(ValueError):
        proposal_from({**payload, "target": {"kind": "shell", "name": "x"}})
    with pytest.raises((ValueError, TypeError)):
        proposal_from({**payload, "draft": {"title": "", "day": "2026-12-04"}})


def test_proposals_expire_after_five_minutes():
    assert agenda_writer.PROPOSAL_MS == 300_000


def test_direct_delivery_and_repeated_command_create_only_one_event(writer, calls):
    target = sources.Target("mac", "Work")
    proposal = Proposal(DRAFT, target, "a" * 32, True)
    assert writer.propose(proposal) and writer.approve()
    wait(writer)
    assert not writer.propose(proposal)
    assert not writer.propose(Proposal(DRAFT, target, "b" * 32, True))
    assert calls == [("add", "Dentist", "mac")]
    assert writer.undo()
    wait(writer)
    assert writer.propose(Proposal(DRAFT, target, "c" * 32, True))
