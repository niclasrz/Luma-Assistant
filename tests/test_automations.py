import time
from concurrent.futures import ThreadPoolExecutor

import pytest
from PySide6.QtCore import QEventLoop, QTimer

from luma.automations import AutomationError, AutomationStore, Step, execute
from luma.core.command import Intent
from luma.core.controller import process_command
from luma.gui.automations import AutomationManager
from luma.search import catalog


def approve(store, steps, *, interval=0, approved=True, workflow_id=None):
    now = int(time.time())
    return store.approve(
        "Local workflow", steps, now, interval, now + 3600, approved=approved, workflow_id=workflow_id,
    )


def test_due_workflow_is_claimed_once_and_records_ordered_results(tmp_path, monkeypatch):
    monkeypatch.setattr(catalog, "SYSTEM", ())
    folder = tmp_path / "approved"
    folder.mkdir()
    source = folder / "report.txt"
    source.write_text("fixture")
    db = tmp_path / "files.sqlite3"
    catalog.save_folders(db, [folder])
    catalog.synchronize(db)
    store = AutomationStore(tmp_path / "automations.sqlite3")
    identifier = approve(store, (Step(Intent.CALCULATE, "2 + 3"), Step(Intent.SEARCH_FILES, source.name)))
    with ThreadPoolExecutor(max_workers=2) as pool:
        runs = tuple(run for run in pool.map(lambda _: store.claim(), range(2)) if run is not None)
    run, = runs
    execute(store, run, db, lambda: False)
    row, = store.history(identifier)
    assert row.status == "completed"
    assert row.detail.splitlines() == ["2 + 3 = 5", f"Found 1 matches. {source}"]
    assert store.claim() is None
    assert source.read_text() == "fixture"


def test_rejects_unapproved_and_disallowed_steps(tmp_path):
    store = AutomationStore(tmp_path / "automation.sqlite3")
    with pytest.raises(AutomationError, match="Confirm"):
        approve(store, (Step(Intent.CALCULATE, "42 + 1"),), approved=False)
    for intent in (Intent.OPEN_FILE, Intent.OPEN_CALENDAR, Intent.WEATHER, Intent.UNKNOWN):
        with pytest.raises(AutomationError, match="unavailable"):
            approve(store, (Step(intent, "anything"),))
    assert store.workflows() == ()


@pytest.mark.parametrize("change", ["revoke", "replace", "expire"])
def test_active_claim_loses_access_when_grant_changes(tmp_path, monkeypatch, change):
    from luma import automations

    store = AutomationStore(tmp_path / "automation.sqlite3")
    identifier = approve(store, (Step(Intent.CALCULATE, "2 + 3"),), interval=3600)
    run = store.claim()
    assert run is not None
    if change == "revoke":
        store.revoke(identifier)
    elif change == "replace":
        approve(store, (Step(Intent.CALCULATE, "4 + 6"),), workflow_id=identifier)
    else:
        monkeypatch.setattr(automations, "time", type("Clock", (), {"time": lambda: run.workflow.expires + 1}))
    execute(store, run, tmp_path / "index.db", lambda: False)
    record, = store.history(identifier)
    assert record.status == "blocked"
    assert "2 + 3" not in record.detail


def test_background_manager_runs_saved_workflow_without_command_center(app):
    manager = AutomationManager()
    store = AutomationStore(manager.path)
    identifier = approve(store, (Step(Intent.CALCULATE, "10 / 2"),))
    loop = QEventLoop()
    manager.finished.connect(loop.quit)
    QTimer.singleShot(3000, loop.quit)
    manager.start()
    loop.exec()
    assert not manager.busy
    record, = store.history(identifier)
    assert record.status == "completed"
    assert record.detail == "10 / 2 = 5.0"
    manager.shutdown()
    assert not manager.timer.isActive()


def test_reminder_command_previews_before_approval_and_preserves_history(app):
    manager = AutomationManager()
    request = "Luma, remind me tomorrow at 5 PM to Review my documents."
    assert "review and confirm" in process_command(request, source="voice")
    assert not manager.path.exists()
    assert process_command(request, confirm_schedule=lambda _: False) == "Reminder discarded."
    assert not manager.path.exists()
    previews = []
    assert "Reminder set" in process_command(request, confirm_schedule=lambda text: previews.append(text) or True)
    assert "17:00" in previews[0] and "Review my documents" in previews[0]
    assert "Next run" in process_command("Show my scheduled tasks.")
    assert "No recorded execution" in process_command("Inspect scheduled task review my documents")
    assert "review and confirm" in process_command("Cancel my reminder", source="voice")
    assert "Disabled 1" in process_command("Cancel my reminder", confirm_schedule=lambda _: True)
    assert "Disabled" in process_command("Show my scheduled tasks")
    assert "No scheduled tasks ran today" in process_command("Show what Luma executed today")


def test_bulk_disable_preserves_all_grants_when_a_preview_becomes_stale(app):
    manager = AutomationManager()
    store = AutomationStore(manager.path)
    first = approve(store, (Step(Intent.CALCULATE, "1 + 1"),))
    second = approve(store, (Step(Intent.CALCULATE, "2 + 2"),))

    def confirm(_summary):
        approve(store, (Step(Intent.CALCULATE, "4 + 4"),), workflow_id=max(first, second))
        return True

    assert "changed during confirmation" in process_command("Disable all scheduled tasks", confirm_schedule=confirm)
    assert all(item.grant for item in store.workflows())
    assert "Disabled 2" in process_command("Disable all scheduled tasks", confirm_schedule=lambda _: True)
    assert all(not item.grant for item in store.workflows())


def test_due_reminder_emits_text_and_preserves_run_history(app):
    manager = AutomationManager()
    store = AutomationStore(manager.path)
    identifier = approve(store, (Step(Intent.REMINDER, "Review my documents"),))
    messages = []
    manager.reminder.connect(messages.append)
    loop = QEventLoop()
    manager.finished.connect(loop.quit)
    QTimer.singleShot(3000, loop.quit)
    manager.start()
    loop.exec()
    manager.shutdown()
    assert not manager.busy
    assert messages == ["Reminder: Review my documents"]
    assert store.history(identifier)[0].status == "completed"
    assert "Local workflow · completed" in process_command("Show what Luma executed today")
