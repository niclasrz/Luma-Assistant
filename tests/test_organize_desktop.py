"""Organizing the Desktop: one reviewed plan, only loose files of a known kind, always undoable."""

import os
import sys
import time

import pytest

from luma.core.command import Intent
from luma.maintenance import MaintenanceError, mode_for
from luma.maintenance.journal import Journal
from luma.maintenance.organize import propose
from luma.maintenance.plans import MAX_MOVES, Approval
from luma.maintenance.scope import category
from luma.nlu.router import route_command

native = pytest.mark.skipif(sys.platform not in {"darwin", "win32"}, reason="Native platform move")


def active() -> bool:
    return False


def _old(path, data=b"x"):
    path.write_bytes(data)
    past = time.time() - 600
    os.utime(path, (past, past))
    return path


@pytest.fixture
def desktop(tmp_path):
    home = tmp_path.resolve()
    folder = home / "Desktop"
    folder.mkdir()
    return home, folder


@pytest.mark.parametrize("phrase", [
    "Organize my desktop", "Luma, organize my desktop.", "Can you clean up my desktop for me?", "tidy up the desktop",
    "Sort my desktop please", "Räume meinen Schreibtisch auf", "Desktop aufräumen", "organise my Desktop",
])
def test_desktop_requests_route_to_the_organizer(phrase):
    assert route_command(phrase).intent is Intent.MAINTENANCE
    assert route_command(phrase).target == "desktop"


@pytest.mark.parametrize("phrase", ["What is on my desktop?", "Open my desktop folder", "organize my downloads"])
def test_other_requests_are_not_desktop_organizing(phrase):
    assert mode_for(phrase.casefold()) != "desktop"


def test_screenshots_get_their_own_folder():
    assert category("Screenshot 2026-11-27 at 18.06.35.png") == "Screenshots"
    assert category("Bildschirmfoto 2026-11-27 um 18.06.35.png") == "Screenshots"
    assert category("Screen Recording 2026-11-27.mov") == "Screenshots"
    assert category("holiday.png") == "Images"
    assert category("Screenshot notes.txt") == "Documents"


def test_only_loose_files_of_a_known_kind_are_proposed(desktop):
    home, folder = desktop
    _old(folder / "Screenshot 2026-11-27 at 18.06.35.png")
    _old(folder / "report.pdf")
    _old(folder / "notes.docx")
    _old(folder / "song.wav")
    _old(folder / "~$notes.docx")  # an open Office document's lock file
    _old(folder / "mystery.xyz")  # unknown kind stays put
    _old(folder / "installer.dmg")
    (folder / "Projects").mkdir()  # folders never move
    (folder / "fresh.pdf").write_bytes(b"just saved")  # changed in the last minute

    proposal = propose(active, home=home)
    assert proposal is not None
    moves = {"/".join(step.source): "/".join(step.destination) for step in proposal.plan.steps}
    assert moves == {
        "Screenshot 2026-11-27 at 18.06.35.png": "Screenshots/Screenshot 2026-11-27 at 18.06.35.png",
        "report.pdf": "Documents/report.pdf", "notes.docx": "Documents/notes.docx", "song.wav": "Audio/song.wav",
    }
    assert proposal.summary() == ("Move 4 files into 3 folders", "Documents 2 · Audio 1 · Screenshots 1")
    assert proposal.plan.action == "organize"


def test_a_tidy_desktop_needs_no_plan(desktop):
    home, folder = desktop
    (folder / "Projects").mkdir()
    _old(folder / "mystery.xyz")
    assert propose(active, home=home) is None


def test_large_desktops_are_organized_in_rounds(desktop):
    home, folder = desktop
    for index in range(MAX_MOVES + 7):
        _old(folder / f"photo {index:03}.jpg")
    proposal = propose(active, home=home)
    assert proposal is not None and proposal.count == MAX_MOVES and proposal.remaining == 7
    assert proposal.summary()[-1] == "7 more after this round"


@native
def test_approved_plan_moves_files_and_can_be_undone(desktop):
    home, folder = desktop
    _old(folder / "report.pdf", b"quarterly")
    _old(folder / "Screenshot 2026-11-27 at 18.06.35.png", b"pixels")
    journal = Journal(home / "private" / "journal.sqlite3")
    proposal = propose(active, home=home)
    assert proposal is not None
    approval = Approval(proposal.plan)
    outcome = journal.apply(proposal.plan, approval, active)
    assert len(outcome.moved) == 2 and not outcome.skipped
    assert (folder / "Documents" / "report.pdf").read_bytes() == b"quarterly"
    assert not (folder / "report.pdf").exists()
    # An approval is spent by the move it allowed.
    with pytest.raises(MaintenanceError, match="fresh preview"):
        journal.apply(proposal.plan, approval, active)
    undo = journal.restore_preview(proposal.plan.scope, active)
    assert undo is not None
    journal.apply(undo, Approval(undo), active)
    assert (folder / "report.pdf").read_bytes() == b"quarterly"
