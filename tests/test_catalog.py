import os
import sqlite3
from pathlib import Path

import pytest

from luma.search import catalog
from luma.search.matcher import AmbiguousFiles, find_file


@pytest.fixture
def index(tmp_path, monkeypatch):
    monkeypatch.setattr(catalog, "SYSTEM", ())
    root = tmp_path / "approved"
    root.mkdir()
    db = tmp_path / "index.db"
    catalog.save_folders(db, [root])
    return db, root


def rows(db):
    with sqlite3.connect(db) as connection:
        return connection.execute("SELECT name,path FROM files WHERE root IS NOT NULL").fetchall()


def test_initial_incremental_restart_and_deletion(index, monkeypatch):
    db, root = index
    file = root / "Résumé with spaces.pdf"
    file.touch()
    catalog.synchronize(db)
    assert find_file(file.name, db) == file
    original = catalog.os.scandir
    calls = []
    monkeypatch.setattr(catalog.os, "scandir", lambda path: (calls.append(path), original(path))[1])
    catalog.synchronize(db)
    assert calls == []
    renamed = file.with_name("新しい.pdf")
    file.rename(renamed)
    catalog.synchronize(db)
    assert rows(db) == [(renamed.name, str(renamed))]
    renamed.unlink()
    catalog.synchronize(db)
    assert rows(db) == []
    assert catalog.configured(db)
    assert catalog.folders(db) == [root]


def test_new_nested_folder_and_removed_tree(index):
    db, root = index
    catalog.synchronize(db)
    nested = root / "nested"
    nested.mkdir()
    file = nested / "notes.txt"
    file.touch()
    catalog.synchronize(db)
    assert find_file("notes.txt", db) == file
    file.unlink()
    nested.rmdir()
    catalog.synchronize(db)
    assert rows(db) == []


@pytest.mark.skipif(os.name == "nt", reason="Symlink creation may require Windows developer privileges")
def test_exclusions_and_links(index):
    db, root = index
    (root / "loop").symlink_to(root, target_is_directory=True)
    for name in ("Test.app", "node_modules", ".venv", ".git"):
        directory = root / name
        directory.mkdir()
        (directory / "hidden.txt").touch()
    (root / "visible.txt").touch()
    catalog.synchronize(db)
    assert {name for name, _ in rows(db)} == {"visible.txt", "Test.app"}


def test_permission_failure_preserves_entries(index, monkeypatch):
    db, root = index
    (root / "notes.txt").touch()
    catalog.synchronize(db)
    def denied(path):
        raise PermissionError("Access denied")
    monkeypatch.setattr(catalog.os, "scandir", denied)
    assert "Access denied" in catalog.synchronize(db, rebuild=True)[0]
    assert len(rows(db)) == 1


def test_cancelled_scan_does_not_commit(index):
    db, root = index
    (root / "notes.txt").touch()
    catalog.synchronize(db, cancelled=lambda: True)
    assert rows(db) == []


def test_duplicates_require_selection_and_missing_files_are_ignored(index):
    db, root = index
    a, b = root / "a", root / "b"
    a.mkdir()
    b.mkdir()
    for directory in (a, b):
        (directory / "notes.txt").touch()
    catalog.synchronize(db)
    with pytest.raises(AmbiguousFiles) as error:
        find_file("NOTES.txt", db)
    assert len(error.value.paths) == 2
    (b / "notes.txt").unlink()
    assert find_file("notes.txt", db) == a / "notes.txt"


def test_approval_removal_and_overlap(index):
    db, root = index
    nested = root / "nested"
    nested.mkdir()
    (nested / "notes.txt").touch()
    catalog.save_folders(db, [root, nested, root])
    assert catalog.folders(db) == [root]
    catalog.synchronize(db)
    catalog.save_folders(db, [])
    assert rows(db) == []
    assert catalog.configured(db)


def test_migration_preserves_unapproved_rows(tmp_path):
    db = tmp_path / "legacy.db"
    with sqlite3.connect(db) as connection:
        connection.execute("CREATE TABLE files(id INTEGER PRIMARY KEY,name TEXT,path TEXT UNIQUE)")
        connection.execute("INSERT INTO files(name,path) VALUES ('old.txt','/old.txt')")
    catalog.initialize_catalog(db)
    catalog.initialize_catalog(db)
    with sqlite3.connect(db) as connection:
        assert connection.execute("SELECT name,root FROM files").fetchone() == ("old.txt", None)
    assert not catalog.configured(db)
    assert find_file("old.txt", db) is None


def test_system_root_rejected(tmp_path):
    with pytest.raises(ValueError):
        catalog.save_folders(tmp_path / "db", [catalog.ENTIRE_ROOT])


def test_forced_reconciliation_recovers_missed_mtime(index):
    db, root = index
    catalog.synchronize(db)
    stamp = root.stat().st_mtime_ns
    (root / "late.txt").touch()
    os.utime(root, ns=(stamp, stamp))
    catalog.synchronize(db, rebuild=True)
    assert find_file("late.txt", db) == root / "late.txt"


@pytest.mark.skipif(os.name == "nt", reason="Launch Services test")
def test_file_open_failure_is_recoverable(tmp_path, monkeypatch):
    import subprocess

    from luma.actions.files import open_file
    file = tmp_path / "file.txt"
    file.touch()
    monkeypatch.setattr(subprocess, "run", lambda *args, **kwargs: subprocess.CompletedProcess([], 1, stderr="Launch failed"))
    assert not open_file(file)
    def denied(*args, **kwargs):
        raise PermissionError("denied")
    monkeypatch.setattr(subprocess, "run", denied)
    assert not open_file(file)


@pytest.mark.skipif(os.name == "nt", reason="macOS app bundles and symlink test")
def test_entire_mac_fixture_skips_internals_and_exclusions(tmp_path, monkeypatch):
    db = tmp_path / "db"
    root = tmp_path / "Mac"
    people = root / "Users"
    applications = root / "Applications"
    bundle = applications / "Example.app"
    private = people / "Private"
    caches = people / "Caches"
    system = root / "System"
    for folder in (bundle, private, caches, system):
        folder.mkdir(parents=True)
        (folder / "hidden.txt").touch()
    (people / "visible.txt").touch()
    (people / "link").symlink_to(root, target_is_directory=True)
    monkeypatch.setattr(catalog, "SYSTEM", (system,))
    catalog.save_folders(db, [], mode="entire", exclusions=[private], entire_root=root)
    assert catalog.index_options(db) == ("entire", [private])
    catalog.synchronize(db)
    assert {name for name, _ in rows(db)} == {"visible.txt", "Example.app"}
    assert find_file("Example.app", db) == bundle
    catalog.save_folders(db, [], mode="entire", exclusions=[people], entire_root=root)
    assert find_file("visible.txt", db) is None
    catalog.synchronize(db)
    assert catalog.indexed_count(db) == 1


def test_removing_exclusion_restores_files(index):
    db, root = index
    child = root / "notes"
    child.mkdir()
    (child / "meeting.txt").touch()
    catalog.synchronize(db)
    catalog.save_folders(db, [root], exclusions=[child])
    assert catalog.indexed_count(db) == 0
    catalog.synchronize(db)
    catalog.save_folders(db, [root])
    catalog.synchronize(db)
    assert find_file("meeting.txt", db) == child / "meeting.txt"


def test_switching_to_entire_mac_preserves_custom_folder_selection(index, tmp_path):
    db, root = index
    catalog.save_folders(db, [], mode="entire", entire_root=tmp_path)
    assert catalog.custom_folders(db) == [root]
