import os
import sqlite3
import sys
import time

import pytest

from luma.core.command import Intent
from luma.core.controller import process_command
from luma.maintenance import MaintenanceError
from luma.maintenance import journal as journal_module
from luma.maintenance.journal import Journal
from luma.maintenance.plans import Approval, inspect, preview
from luma.maintenance.scope import RECOVERY, Scope
from luma.maintenance.updates import homebrew_report, winget_report
from luma.nlu.router import route_command

native = pytest.mark.skipif(sys.platform not in {"darwin", "win32"}, reason="Native platform move")


def active() -> bool:
    return False


@pytest.fixture
def workspace(tmp_path):
    home = tmp_path.resolve()
    folder = home / "Downloads"
    folder.mkdir()
    return Scope.grant(folder, home=home), Journal(home / "private" / "journal.sqlite3")


def old_file(folder, name, data=b"disposable"):
    file = folder / name
    file.write_bytes(data)
    old = time.time() - 120
    os.utime(file, (old, old))
    return file


def organize(scope, *names):
    return preview(inspect(scope, "downloads", active), names, active)


def symlink_or_skip(link, target):
    try:
        link.symlink_to(target, target_is_directory=target.is_dir())
    except OSError as error:
        pytest.skip(f"Symlink creation unavailable: {error}")


@pytest.mark.parametrize(("phrase", "mode"), [
    ("Luma, check for app updates.", "updates"),
    ("Find large files on my computer.", "large"),
    ("What’s taking up storage space?", "storage"),
    ("Clean up my Downloads folder.", "downloads"),
    ("Find duplicate files.", "duplicates"),
    ("Show what would be deleted.", "preview"),
])
def test_commands_open_review_only(phrase, mode):
    assert route_command(phrase).intent is Intent.MAINTENANCE
    destinations = []
    assert "Opened" in process_command(phrase, source="voice", on_tool_opened=destinations.append)
    assert destinations == [f"maintenance-{mode}"]


def test_bounded_inventory_and_protected_paths(workspace):
    scope, _ = workspace
    folder = scope.path
    old_file(folder, "picture.heic")
    old_file(folder, "safe unknown.zzz")
    old_file(folder, ".secret")
    old_file(folder, "partial.pdf.crdownload")
    old_file(folder, "installer.pkg")
    (folder / "active.txt").write_text("recent")
    (folder / "nested").mkdir()
    old_file(folder / "nested", "unseen.pdf")
    snapshot = inspect(scope, "storage", active)
    assert {item.name: (item.category, item.movable) for item in snapshot.entries} == {
        "picture.heic": ("Images", True), "safe unknown.zzz": ("Other", True),
        "installer.pkg": ("Other", False), "active.txt": ("Documents", False),
    }
    assert snapshot.skipped == 3
    with pytest.raises(MaintenanceError, match="inside your home"):
        Scope.grant(scope.home, home=scope.home)
    with pytest.raises(InterruptedError):
        inspect(scope, "storage", lambda: True)


def test_cloud_is_unavailable_and_file_index_is_unchanged(workspace):
    scope, _ = workspace
    cloud = scope.home / "OneDrive - Work" / "Downloads"
    cloud.mkdir(parents=True)
    with pytest.raises(MaintenanceError, match="cloud-backed"):
        Scope.grant(cloud, home=scope.home)
    assert Scope.grant(scope.path, home=scope.home) == scope


@native
def test_collisions_use_previewed_names_and_never_overwrite(workspace):
    scope, journal = workspace
    source = old_file(scope.path, "Notes.txt", b"original")
    existing = scope.path / "Documents"
    existing.mkdir()
    old_file(existing, "notes.txt", b"existing")
    plan = organize(scope, source.name)
    assert plan.steps[0].destination == ("Documents", "Notes (2).txt")
    assert source.exists() and not journal.path.exists()
    arrival = old_file(existing, "Notes (2).txt", b"concurrent arrival")
    outcome = journal.apply(plan, Approval(plan), active)
    assert not outcome.moved and outcome.skipped == (source.name,)
    assert arrival.read_bytes() == b"concurrent arrival"
    second = organize(scope, source.name)
    token = Approval(second)
    outcome = journal.apply(second, token, active)
    assert len(outcome.moved) == 1 and not outcome.uncertain
    assert (existing / "Notes (3).txt").read_bytes() == b"original"
    with pytest.raises(MaintenanceError, match="fresh preview"):
        journal.apply(second, token, active)


@native
def test_native_move_never_overwrites_an_arrival_after_final_preview_check(workspace, monkeypatch):
    scope, journal = workspace
    original = old_file(scope.path, "report.pdf", b"source")
    plan = organize(scope, original.name)
    goal = scope.path.joinpath(*plan.steps[0].destination)
    real_move = journal_module.move

    def race(*arguments):
        goal.write_bytes(b"arrival after the journal intent")
        real_move(*arguments)

    monkeypatch.setattr(journal_module, "move", race)
    outcome = journal.apply(plan, Approval(plan), active)
    assert outcome.skipped == (original.name,) and not outcome.uncertain
    assert goal.read_bytes() == b"arrival after the journal intent"
    assert original.read_bytes() == b"source"


@native
def test_source_rewrite_with_preserved_size_and_mtime_needs_new_approval(workspace):
    scope, journal = workspace
    original = old_file(scope.path, "change.txt", b"first")
    plan = organize(scope, original.name)
    info = original.stat()
    time.sleep(0.02)
    original.write_bytes(b"other")
    os.utime(original, ns=(info.st_atime_ns, info.st_mtime_ns))
    result = journal.apply(plan, Approval(plan), active)
    assert not result.moved and result.skipped == (original.name,)
    assert original.read_bytes() == b"other"


@native
def test_permission_error_skips_one_and_keeps_other_move(workspace, monkeypatch):
    scope, journal = workspace
    denied = old_file(scope.path, "locked.pdf")
    image = old_file(scope.path, "image.png")
    plan = organize(scope, denied.name, image.name)
    real_move = journal_module.move

    def move_one(scope, source, target, identity, dirs):
        if source[-1] == denied.name:
            raise PermissionError("file locked by another process")
        real_move(scope, source, target, identity, dirs)

    monkeypatch.setattr(journal_module, "move", move_one)
    outcome = journal.apply(plan, Approval(plan), active)
    assert not outcome.uncertain and outcome.skipped == (denied.name,)
    assert tuple(step.source for step in outcome.moved) == ((image.name,),)
    assert denied.exists() and not image.exists()
    assert (scope.path / "Images" / image.name).read_bytes() == b"disposable"


@native
def test_cancelled_batch_leaves_remaining_files(workspace, monkeypatch):
    scope, journal = workspace
    files = [old_file(scope.path, name) for name in ("first.txt", "second.txt")]
    plan = organize(scope, *(file.name for file in files))
    aborted = journal.apply(plan, Approval(plan), lambda: True)
    assert aborted.cancelled and not aborted.moved and not journal.path.exists()
    moves = 0
    real_move = journal_module.move

    def move_once(*arguments):
        nonlocal moves
        real_move(*arguments)
        moves += 1

    monkeypatch.setattr(journal_module, "move", move_once)
    outcome = journal.apply(plan, Approval(plan), lambda: moves >= 1)
    assert outcome.cancelled and len(outcome.moved) == 1
    assert not files[0].exists() and files[1].exists()
    assert journal.restore_preview(scope, active) is not None


@native
def test_symlink_escape_and_changed_destination_are_skipped(workspace):
    scope, journal = workspace
    outside = scope.home / "outside"
    outside.mkdir()
    secret = old_file(outside, "outside.txt")
    candidate = old_file(scope.path, "note.txt")
    symlink_or_skip(scope.path / "alias.txt", secret)
    assert {entry.name for entry in inspect(scope, "downloads", active).entries} == {candidate.name}
    plan = organize(scope, candidate.name)
    symlink_or_skip(scope.path / "Documents", outside)
    result = journal.apply(plan, Approval(plan), active)
    assert not result.moved and result.skipped == (candidate.name,)
    assert candidate.exists() and list(outside.iterdir()) == [secret]


@native
def test_duplicates_compare_content_and_require_an_unchanged_copy(workspace):
    scope, journal = workspace
    file = old_file(scope.path, "a.txt", b"same")
    keeper = old_file(scope.path, "b.txt", b"same")
    old_file(scope.path, "c.txt", b"diff")
    snapshot = inspect(scope, "duplicates", active)
    assert len(snapshot.duplicates) == 1 and set(snapshot.duplicates[0]) == {file.name, keeper.name}
    with pytest.raises(MaintenanceError, match="at least one"):
        preview(snapshot, (file.name, keeper.name), active)
    plan = preview(snapshot, (file.name,), active)
    keeper.write_bytes(b"changed")
    result = journal.apply(plan, Approval(plan), active)
    assert not result.moved and result.skipped == (file.name,)
    assert file.read_bytes() == b"same"


@native
def test_recover_interrupted_journal_and_undo_with_conflicting_name(workspace, monkeypatch):
    scope, journal = workspace
    original = old_file(scope.path, "keep.txt", b"must survive")
    plan = preview(inspect(scope, "preview", active), (original.name,), active)
    target = scope.path.joinpath(*plan.steps[0].destination)
    assert target.parts[-2].startswith(RECOVERY)

    def lose_outcome(*_args):
        raise sqlite3.OperationalError("simulated interruption after native move")

    monkeypatch.setattr(journal, "_outcome", lose_outcome)
    result = journal.apply(plan, Approval(plan), active)
    assert result.uncertain and not result.moved and not original.exists()
    assert target.read_bytes() == b"must survive"
    original.write_bytes(b"another file")
    restarted = Journal(journal.path)
    undo = restarted.restore_preview(scope, active)
    assert undo is not None and undo.steps[0].destination == ("keep (2).txt",)
    result = restarted.apply(undo, Approval(undo), active)
    assert len(result.moved) == 1 and not result.uncertain
    assert original.read_bytes() == b"another file"
    assert (scope.path / "keep (2).txt").read_bytes() == b"must survive"
    assert not target.exists() and restarted.restore_preview(scope, active) is None


def test_update_providers_fail_closed_for_unverified_sources():
    brew = homebrew_report(
        {"formulae": [
            {"name": "tool", "tap": "homebrew/core", "installed": [{"version": "1.0"}]},
            {"name": "external", "tap": "other/core", "installed": [{"version": "2.1"}]},
        ], "casks": [{"token": "self-updates", "tap": "homebrew/cask", "installed": "1", "auto_updates": True}]},
        {"formulae": [{"name": "tool", "current_version": "1.1"}], "casks": []},
    )
    assert [(row.name, row.available) for row in brew.packages] == [("tool", "1.1"), ("self-updates", "")]
    assert brew.unsupported == 1
    response = {
        "argument": "https://cdn.winget.microsoft.com/cache", "type": "Microsoft.PreIndexed.Package",
        "packages": [
            {"Id": "Known.App", "InstalledVersion": "9.1", "Source": "winget", "IsUpdateAvailable": True},
            {"Id": "Elsewhere.App", "InstalledVersion": "1", "Source": "private", "IsUpdateAvailable": True},
            {"Id": "Unknown.App", "InstalledVersion": "Unknown", "Source": "winget", "IsUpdateAvailable": True},
        ],
    }
    report = winget_report(response)
    assert len(report.packages) == 1 and report.packages[0].status == "Update available"
    assert report.unsupported == 2
    response["argument"] = "https://other.invalid/cache"
    with pytest.raises(MaintenanceError, match="default catalog"):
        winget_report(response)
