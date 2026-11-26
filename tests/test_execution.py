"""Dispatch and authorization regressions for the M2 execution engine."""

import json
import sqlite3

import pytest

from luma.core.command import Command, Intent
from luma.core.execution import ActionRegistry, ActionRequest, ActionResult, Capability


def test_explicit_registry_executes_allowlisted_capability():
    registry = ActionRegistry()
    capability = Capability(Intent.CALCULATE, "Calculate")
    registry.register(capability, lambda request: ActionResult("Result: 10", True))
    request = ActionRequest(Command(Intent.CALCULATE, "5 + 5"), "calculate 5 + 5")
    assert registry.capability(Intent.CALCULATE) is capability
    assert registry.dispatch(request) == ActionResult("Result: 10", True)


def test_registry_rejects_duplicate_and_unknown_registration():
    registry = ActionRegistry()
    handler = lambda request: ActionResult("ok", True)
    capability = Capability(Intent.CALCULATE, "Calculate")
    registry.register(capability, handler)
    with pytest.raises(ValueError):
        registry.register(capability, handler)
    with pytest.raises(ValueError):
        registry.register(Capability(Intent.UNKNOWN, "Unknown"), handler)


def test_explicit_scope_blocks_execution_before_side_effects():
    called = []
    registry = ActionRegistry()
    registry.register(Capability(Intent.OPEN_FILE, "Open file"), lambda request: called.append(request) or ActionResult("opened", True))
    request = ActionRequest(Command(Intent.OPEN_FILE, "secret.pdf"), "open secret.pdf")
    result = registry.dispatch(request, allowed_intents=frozenset({Intent.CALCULATE}))
    assert result.error_code == "permission_denied"
    assert not called


def test_unregistered_action_is_unknown():
    registry = ActionRegistry()
    result = registry.dispatch(ActionRequest(Command(Intent.UNKNOWN), "do anything"))
    assert result.text == "Unknown command."
    assert result.error_code == "unknown_command"


def test_revoked_index_is_rechecked_before_open(tmp_path, monkeypatch):
    from luma.core import controller
    from luma.search.database import initialize_database

    db_path = tmp_path / "index.db"
    initialize_database(db_path)
    doc = tmp_path / "report.pdf"
    doc.write_bytes(b"%PDF")
    with sqlite3.connect(db_path) as connection:
        connection.execute("INSERT INTO files(name,path) VALUES (?,?)", (doc.name, str(doc)))
    monkeypatch.setattr(controller, "database_path", lambda: db_path)
    monkeypatch.setattr(controller, "can_open_indexed", lambda path, db: False)
    opened = []
    monkeypatch.setattr(controller, "open_file_error", opened.append)
    result = controller.process_command("open report.pdf")
    assert "no longer available in the approved index" in result
    assert not opened


def test_deterministic_calculator_uses_registered_handler(monkeypatch):
    from luma.core import controller

    monkeypatch.setattr(
        controller, "get_interpreter",
        lambda: (_ for _ in ()).throw(AssertionError("AI should not load")),
    )
    assert controller.process_command("calculate 50 * 535") == "Result: 26750"


def test_command_log_keeps_diagnostics_without_user_content(monkeypatch):
    from luma.core import controller
    from luma.services.logger import log_path

    def unavailable():
        raise RuntimeError("private error details")

    monkeypatch.setattr(controller, "get_interpreter", unavailable)
    assert controller.process_command("private phrase") == "Unknown command."
    assert controller.process_command("calculate 50 * 535") == "Result: 26750"
    failed, succeeded = map(json.loads, log_path().read_text(encoding="utf-8").splitlines())
    assert failed["ai_used"] and failed["error"] == "unknown_command"
    assert succeeded["intent"] == "CALCULATE" and succeeded["success"]
    assert all(entry[key] is None for entry in (failed, succeeded) for key in ("input_text", "target", "ai_error"))


def test_voice_cancellation_during_interpretation_skips_dispatch(monkeypatch):
    from luma.core import controller

    stopped = False

    class Interpreter:
        def interpret(self, text):
            nonlocal stopped
            stopped = True
            return Command(Intent.OPEN_FILE, "report.pdf")

    monkeypatch.setattr(controller, "get_interpreter", lambda stop_requested: Interpreter())
    monkeypatch.setattr(controller, "search_files", lambda *args: pytest.fail("Cancelled action reached search"))
    with pytest.raises(InterruptedError, match="cancelled"):
        controller.process_command("Please find my report", source="voice", stop_requested=lambda: stopped)
