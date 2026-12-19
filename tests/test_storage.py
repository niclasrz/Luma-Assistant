"""Storage inventory, assistant and approval regressions using only disposable data."""

import os
import sys
import time
from pathlib import Path

import pytest
from PySide6.QtCore import QPoint, Qt, QTimer
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication, QCheckBox

from luma.core.clarification import clarifications
from luma.core.command import Intent
from luma.core.controller import process_command
from luma.gui import storage_panel
from luma.gui.command_center import CommandCenter
from luma.gui.storage_panel import Review
from luma.maintenance import MaintenanceError
from luma.nlu.router import route_command
from luma.storage import cleanup, scan
from luma.storage.policy import Category, Reason, Risk
from luma.storage.query import File, Folder, Query
from luma.storage.scan import Inventory


def running():
    return False


def old_file(root: Path, name: str, payload: bytes = b"one") -> Path:
    file = root / name
    file.parent.mkdir(exist_ok=True, parents=True)
    file.write_bytes(payload)
    windows = os.name == "nt"
    if windows and file.suffix in (".pdf", ".txt"):
        # Elevated Windows runners can assign the Administrators group as
        # owner. The cleanup fixtures must belong to the actual test account.
        import subprocess

        account = subprocess.check_output(["whoami"], text=True).strip()
        subprocess.run(["icacls", str(file), "/setowner", account], check=True, capture_output=True)
    past = time.time() - 120 * 86400
    os.utime(file, (past, past))
    return file


@pytest.fixture
def home(tmp_path, monkeypatch):
    monkeypatch.setattr(scan, "open_files", lambda *args: set())
    monkeypatch.setattr(cleanup, "open_files", set)
    root = tmp_path.resolve() / "Test"
    root.mkdir()
    return root


def inventory(home: Path) -> Inventory:
    cache = Inventory(home, home)
    cache.scan()
    return cache


def files(cache: Inventory, query: Query | None = None) -> list[File]:
    return [item for item in (query or Query()).page(cache, running) if isinstance(item, File)]


def test_allocations_hard_links_sparse_files_and_boundaries(home):
    original = old_file(home, "Downloads/original.txt")
    alias = original.with_name("alias.txt")
    os.link(original, alias)
    sparse = old_file(home, "Documents/sparse.pdf")
    with sparse.open("ab") as stream:
        stream.truncate(2_200_000_000 if os.name != "nt" else 100_000)
    if os.name != "nt":
        (home / "Downloads/loop").symlink_to(home, target_is_directory=True)
        (home / "alias.pdf").symlink_to(sparse)
    cache = inventory(home)
    result = cache.summary
    assert result.complete and result.count == 2 and result.links == 1
    assert result.measured == sum(f.allocated or 0 for f in files(cache))
    if os.name != "nt":
        assert result.measured == (original.stat().st_blocks + sparse.stat().st_blocks) * 512
        assert result.skipped == 2
        assert files(cache, Query(minimum=2_000_000_000))[0].path == sparse
    assert next(f for f in files(cache) if f.path != sparse).reason == Reason.LINK
    folder = Query().page(cache, running, tree=True)[0]
    assert isinstance(folder, Folder) and folder.allocated == result.measured
    children = Query().page(cache, running, tree=True, parent=folder)
    assert len(children) == 2
    assert len(Query().page(cache, running, select=True, parent=folder)) == 1


def test_protection_and_disjoint_categories(home, monkeypatch):
    expected = {
        "Library/Caches/pip/old.whl": (Category.CACHES, Risk.SAFE),
        "Library/Logs/app.log.2": (Category.LOGS, Risk.SAFE),
        "Downloads/data.gguf": (Category.MODELS, Risk.PROTECTED),
        "Library/Caches/Google/Chrome/log.txt": (Category.BROWSER, Risk.PROTECTED),
        "Downloads/tool.dmg": (Category.ARCHIVES, Risk.REVIEW),
        "Desktop/demo/.venv/lib/site.py": (Category.ENV, Risk.PROTECTED),
        "Desktop/demo/node_modules/pkg/index.js": (Category.DEVELOPER, Risk.PROTECTED),
        "Library/Developer/Xcode/DerivedData/a.o": (Category.DEVELOPER, Risk.PROTECTED),
        "Desktop/credentials.txt": (Category.DOCUMENTS, Risk.PROTECTED),
        "Documents/open.pdf": (Category.DOCUMENTS, Risk.BUSY),
        "Library/Containers/com.docker.docker/Docker.raw": (Category.DOCKER, Risk.PROTECTED),
        "Library/Application Support/MobileSync/Backup/one": (Category.BACKUPS, Risk.PROTECTED),
    }
    for name in expected:
        old_file(home, name)
    monkeypatch.setattr(scan, "open_files", lambda _: {os.path.normcase(str(home / "Documents/open.pdf"))})
    cache = inventory(home)
    found = files(cache)
    assert {f.path.relative_to(home).as_posix(): (f.category, f.risk) for f in found} == expected
    assert cache.summary.safe == sum(f.allocated or 0 for f in found if f.risk == Risk.SAFE)
    assert files(cache, Query("installers"))[0].path.name == "tool.dmg"
    assert files(cache, Query(search="DERIVED", order="Type"))[0].reason == Reason.DERIVED
    assert files(cache, Query(search="node_modules", order="Date"))[0].reason == Reason.DEPENDENCY
    protected = next(f for f in found if f.risk == Risk.PROTECTED)
    with pytest.raises(MaintenanceError):
        cleanup.check_file(cache, protected)


def test_cancel_permission_and_unavailable_paths(home, monkeypatch):
    old_file(home, "Downloads/a.pdf")
    original = scan.listing
    def restricted(path, expected):
        if path.name == "Downloads":
            raise PermissionError(13, "Denied")
        return original(path, expected)
    monkeypatch.setattr(scan, "listing", restricted)
    cache = inventory(home)
    assert cache.summary.denied == 1 and cache.summary.count == 0
    assert Query("issues").page(cache, running)[0].path.name == "Downloads"
    other = Inventory(home, home)
    with pytest.raises(InterruptedError):
        other.scan(lambda: True)
    assert not other.summary.complete
    home.rename(home.with_name("gone"))
    with pytest.raises(OSError):
        other.scan()


def test_content_verification_change_and_rollback(home, monkeypatch):
    original = old_file(home, "Downloads/a.pdf")
    old_file(home, "Downloads/b.pdf")
    old_file(home, "Downloads/c.pdf", b"two")
    cache = inventory(home)
    for candidate in files(cache):
        cleanup.check_file(cache, candidate)
    with pytest.raises(InterruptedError):
        cleanup.duplicates(cache, lambda: True, lambda _: None)
    assert not files(cache, Query("duplicates"))
    assert cleanup.duplicates(cache, running, lambda _: None) == 2
    matched = files(cache, Query("duplicates"))
    assert {f.path.name for f in matched} == {"a.pdf", "b.pdf"}
    assert matched[0].digest == matched[1].digest
    assert cleanup.apply(cache, tuple(matched), lambda: True).moved == 0
    def unavailable(path):
        assert path.is_file()
        raise OSError("Trash unavailable")
    monkeypatch.setattr(cleanup, "native_trash", unavailable)
    assert cleanup.apply(cache, tuple(matched), running).moved == 0
    assert all(f.path.read_bytes() == b"one" for f in matched)
    cache = inventory(home)
    entry = next(f for f in files(cache) if f.path == original)
    original.rename(original.with_name("saved.pdf"))
    original.write_bytes(b"new")
    with pytest.raises(MaintenanceError):
        cleanup.check_file(cache, entry)
    assert original.read_bytes() == b"new"


@pytest.mark.skipif(os.name == "nt", reason="Requires symlink permission")
def test_parent_substitution(home):
    path = old_file(home, "Downloads/nested/data.txt")
    cache = inventory(home)
    entry = files(cache)[0]
    renamed = path.parent.with_name("new")
    path.parent.rename(renamed)
    path.parent.symlink_to(renamed, target_is_directory=True)
    with pytest.raises(MaintenanceError):
        cleanup.check_file(cache, entry)


@pytest.mark.parametrize(("text", "route"), [
    ("Why is my storage full?", "all"), ("What is taking up so much space?", "all"),
    ("Show me what's inside System Data.", "system"), ("Find my largest files.", "largest"),
    ("Show me unused AI models.", "models"), ("Find old installers.", "installers"),
    ("How much space could I recover?", "cleanup"), ("Show me files larger than 2 GB.", "over:2000000000"),
    ("Warum ist mein Speicher voll?", "all"), ("Zeig mir die Systemdaten.", "system"),
    ("Zeige mir ungenutzte KI-Modelle.", "models"), ("Finde alte Installationsdateien.", "installers"),
    ("Zeige mir Dateien größer als 2,5 GB.", "over:2500000000"),
])
def test_local_storage_routing(text, route):
    assert route_command(text).intent == Intent.MAINTENANCE
    for source in ("voice", "typed"):
        tools = []
        process_command(text, source=source, on_tool_opened=tools.append)
        assert tools == ["maintenance-storage:" + route]


@pytest.mark.parametrize("text", ["Help me clean up my Mac.", "Hilf mir, meinen Mac aufzuräumen."])
def test_cleanup_requires_choice_and_never_approves(text):
    tools = []
    try:
        process_command(text, on_tool_opened=tools.append)
        question = clarifications.current()
        assert question and len(question.choices) == 2 and question.actions[-1] == "Cancel"
        process_command(question.actions[0], clarification_token=question.token, on_tool_opened=tools.append)
        assert tools[-1] == "maintenance-storage:cleanup"
        assert not clarifications.current()
    finally:
        clarifications.clear()


def wait_panel(panel):
    end = time.monotonic() + 8
    while panel.busy and time.monotonic() < end:
        QApplication.processEvents()
        time.sleep(0.01)
    assert not panel.busy, panel.status.text()


def test_typed_panel_chart_drilldown_review_cancel_and_approve(home, monkeypatch, app):
    old_file(home, "Downloads/a.txt")
    old_file(home, "Downloads/b.txt")
    monkeypatch.setattr(storage_panel, "volumes", lambda: [home])
    monkeypatch.setattr(storage_panel, "Inventory", lambda root: Inventory(root, home))
    center = CommandCenter()
    panel = center.storage
    panel.drive.setItemData(0, str(home))
    center.present()
    try:
        center.chat.question.setText("Why is my storage full?")
        center.chat.send_button.click()
        assert center.is_selected(panel)
        wait_panel(panel)
        assert panel.scan and panel.scan.summary.count == 2
        assert panel.tree.topLevelItemCount() == 2
        QTest.mouseClick(panel.ring, Qt.MouseButton.LeftButton, pos=QPoint(134, 74))
        wait_panel(panel)
        assert panel.filter.currentData() == f"category:{int(Category.DOWNLOADS)}"
        panel.folders.click()
        wait_panel(panel)
        root = panel.tree.topLevelItem(0)
        assert root
        root.setExpanded(True)
        wait_panel(panel)
        child = root.child(0)
        assert child
        child.setCheckState(0, Qt.CheckState.Checked)
        wait_panel(panel)
        assert len(panel.selected) == 2
        calls = []
        warnings = []
        monkeypatch.setattr(storage_panel.QMessageBox, "warning", lambda _parent, _title, text: warnings.append(text))
        monkeypatch.setattr(cleanup, "native_trash", lambda path: calls.append(path))
        def cancel_review():
            dialog = QApplication.activeModalWidget()
            assert isinstance(dialog, Review)
            dialog.reject()
        QTimer.singleShot(20, cancel_review)
        panel.review.click()
        assert not calls
        def approve():
            dialog = QApplication.activeModalWidget()
            assert isinstance(dialog, Review)
            dialog.checks[0][0].click()
            assert len(dialog.selected()) == 1
            dialog.approve.click()
        def recycle(path):
            calls.append(path)
            path.rename(home / path.name)
        monkeypatch.setattr(cleanup, "native_trash", recycle)
        QTimer.singleShot(20, approve)
        panel.review.click()
        wait_panel(panel)
        assert not warnings, warnings
        assert len(calls) == 1 and len(list((home / "Downloads").iterdir())) == 1
    finally:
        center.cancel_jobs()
        wait_panel(panel)
        center.close()


def test_panel_level_persistence_and_escape(app):
    center = CommandCenter()
    center.present()
    app.processEvents()
    def level():
        if sys.platform == "darwin" and app.platformName() == "cocoa":
            from importlib import import_module
            window = import_module("objc").objc_object(c_void_p=int(center.winId())).window()
            assert not window.hidesOnDeactivate()
            return window.level()
        return None
    try:
        top = center.findChild(QCheckBox, "assistant_on_top")
        outside = center.findChild(QCheckBox, "dismiss_outside")
        assert top and outside and top.isChecked() and not outside.isChecked()
        pinned = level()
        if pinned is not None:
            from importlib import import_module

            native = import_module("objc").objc_object(c_void_p=int(center.winId())).window()
            native.setLevel_(0)
            app.applicationStateChanged.emit(Qt.ApplicationState.ApplicationInactive)
            app.processEvents()
            assert level() == pinned
        top.click()
        normal = level()
        if pinned is not None:
            assert pinned > normal
        outside.click()
        assert center.floating.listening
        center.select(center.calendar)
        assert not center.floating.listening
        center.select(center.chat)
        for _ in range(3):
            center.present()
            QTest.qWait(25)
            QTest.keyClick(center, Qt.Key.Key_Escape)
            app.processEvents()
            assert not center.isVisible()
        reopened = CommandCenter()
        try:
            setting = reopened.findChild(QCheckBox, "assistant_on_top")
            assert setting and not setting.isChecked()
        finally:
            reopened.close()
    finally:
        center.close()


def test_scan_is_interruptible_off_ui_thread(app, home, monkeypatch):
    import threading

    started = threading.Event()
    owner = threading.get_ident()
    workers = []

    def slow_inventory(cache, cancel, report):
        workers.append(threading.get_ident())
        started.set()
        while not cancel():
            time.sleep(0.005)
        raise InterruptedError

    monkeypatch.setattr(Inventory, "scan", slow_inventory)
    monkeypatch.setattr(storage_panel, "volumes", lambda: [home])
    center = CommandCenter()
    panel = center.storage
    panel.drive.setItemData(0, str(home))
    try:
        center.present()
        center.select(panel)
        assert started.wait(5) and center.busy and workers[0] != owner
        center.cancel_jobs()
        wait_panel(panel)
        assert not center.busy and panel.scan is None and not panel.review.isEnabled()
    finally:
        center.cancel_jobs()
        wait_panel(panel)
        center.close()
