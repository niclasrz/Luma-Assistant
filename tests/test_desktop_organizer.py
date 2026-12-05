"""The Desktop organizer holds one plan until the user approves it, and every move can be undone."""

import os
import sys
import time

import pytest
from PySide6.QtTest import QSignalSpy

from luma.gui.desktop_organizer import DesktopOrganizer, moved_summary
from luma.maintenance.journal import Journal

native = pytest.mark.skipif(sys.platform not in {"darwin", "win32"}, reason="Native platform move")


def _old(path, data=b"x"):
    path.write_bytes(data)
    past = time.time() - 600
    os.utime(path, (past, past))


@pytest.fixture
def desktop(tmp_path):
    folder = tmp_path.resolve() / "Desktop"
    folder.mkdir()
    return folder


@pytest.fixture
def make(app, desktop, tmp_path):
    made = []

    def build():
        journal = Journal(tmp_path / "private" / "journal.sqlite3")
        made.append(DesktopOrganizer(journal=lambda: journal, home=desktop.parent))
        return made[-1]

    yield build
    from PySide6.QtCore import QCoreApplication, QEvent, QThread

    for organizer in made:
        organizer.cancel()
        _wait_idle(organizer)
        for thread in organizer.findChildren(QThread):
            thread.wait(5000)
        organizer.deleteLater()
    QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)


def test_nothing_moves_until_the_plan_is_approved(desktop, make):
    _old(desktop / "report.pdf")
    _old(desktop / "Screenshot 2026-11-27 at 18.06.35.png")
    organizer = make()
    proposed = QSignalSpy(organizer.proposed)
    assert organizer.start()
    assert _arrived(proposed)
    assert organizer.pending is not None and organizer.pending.count == 2
    assert (desktop / "report.pdf").exists() and not (desktop / "Documents").exists()
    # Dismissing the question leaves every file in place and spends the plan.
    organizer.discard()
    assert organizer.pending is None and not organizer.approve()
    assert (desktop / "report.pdf").exists()


def test_a_tidy_desktop_is_reported_without_a_question(desktop, make):
    (desktop / "Projects").mkdir()
    organizer = make()
    tidy = QSignalSpy(organizer.tidy)
    assert organizer.start() and _arrived(tidy)
    assert organizer.pending is None


def test_review_takes_the_plan_out_of_the_island(desktop, make):
    _old(desktop / "song.wav")
    organizer = make()
    proposed = QSignalSpy(organizer.proposed)
    organizer.start()
    assert _arrived(proposed)
    plan = organizer.take()
    assert plan is not None and plan.action == "organize" and organizer.pending is None
    assert not organizer.approve()


def test_an_unanswered_plan_expires(desktop, make, monkeypatch):
    _old(desktop / "song.wav")
    organizer = make()
    proposed, expired = QSignalSpy(organizer.proposed), QSignalSpy(organizer.expired)
    organizer.start()
    assert _arrived(proposed)
    later = time.monotonic() + 301
    monkeypatch.setattr(time, "monotonic", lambda: later)
    assert not organizer.approve()
    assert expired.count() == 1 and organizer.pending is None
    assert (desktop / "song.wav").exists()


@native
def test_approving_moves_the_files_and_undo_puts_them_back(desktop, make):
    _old(desktop / "report.pdf", b"quarterly")
    _old(desktop / "Screenshot 2026-11-27 at 18.06.35.png", b"pixels")
    organizer = make()
    proposed, organized = QSignalSpy(organizer.proposed), QSignalSpy(organizer.organized)
    organizer.start()
    assert _arrived(proposed)
    assert organizer.approve()
    assert _arrived(organized)
    outcome = organized.at(0)[0]
    assert moved_summary(outcome) == ("Moved 2 files", "Documents 1 · Screenshots 1")
    assert (desktop / "Documents" / "report.pdf").read_bytes() == b"quarterly"
    assert not (desktop / "report.pdf").exists()
    restored = QSignalSpy(organizer.restored)
    _wait_idle(organizer)
    assert organizer.undo()
    assert _arrived(restored)
    assert (desktop / "report.pdf").read_bytes() == b"quarterly"
    assert organizer.last_scope is None


def _arrived(spy) -> bool:
    """Wait for a signal while letting the worker thread run; QSignalSpy.wait keeps Python's lock."""
    from PySide6.QtCore import QCoreApplication

    deadline = time.monotonic() + 5
    while spy.count() == 0 and time.monotonic() < deadline:
        QCoreApplication.processEvents()
        time.sleep(0.01)
    return spy.count() > 0


def _wait_idle(organizer):
    from PySide6.QtCore import QCoreApplication

    deadline = time.monotonic() + 5
    while organizer.busy and time.monotonic() < deadline:
        QCoreApplication.processEvents()
        time.sleep(0.01)
