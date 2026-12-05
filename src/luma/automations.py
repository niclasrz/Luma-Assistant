"""Persistent schedules for explicitly approved, local read-only workflows."""

import json
import sqlite3
import time
import uuid
from collections.abc import Callable
from contextlib import closing
from dataclasses import dataclass
from pathlib import Path

from luma.actions.calculator import calculate
from luma.core.command import Command, Intent
from luma.core.execution import ActionRegistry, ActionRequest, ActionResult, Capability
from luma.paths import data_directory
from luma.search.catalog import configured
from luma.search.matcher import search_files

CADENCES = (0, 3600, 86400, 604800)
_CAPABILITIES = frozenset({Intent.CALCULATE, Intent.SEARCH_FILES, Intent.REMINDER})
MAX_SCHEDULES = 50


class AutomationError(ValueError):
    """A schedule or its permissions could not be applied."""


@dataclass(frozen=True, slots=True)
class Step:
    intent: Intent
    target: str


@dataclass(frozen=True, slots=True)
class Workflow:
    id: str
    name: str
    steps: tuple[Step, ...]
    interval: int
    next_run: int | None
    expires: int
    grant: str


@dataclass(frozen=True, slots=True)
class Run:
    id: int
    workflow: Workflow


@dataclass(frozen=True, slots=True)
class RunRecord:
    started: int
    status: str
    detail: str


def automation_path() -> Path:
    return data_directory() / "automations.sqlite3"


def _validate_steps(steps: tuple[Step, ...]) -> None:
    if not 1 <= len(steps) <= 3:
        raise AutomationError("Choose one to three steps.")
    for step in steps:
        if step.intent not in _CAPABILITIES:
            raise AutomationError("This tool is unavailable to scheduled workflows.")
        if not isinstance(step.target, str) or not step.target.strip() or len(step.target) > 160 or "\x00" in step.target:
            raise AutomationError("Use 1 to 160 characters for each workflow step.")
        if step.intent is Intent.CALCULATE and calculate(step.target) is None:
            raise AutomationError("Enter a valid calculator expression.")


class AutomationStore:
    def __init__(self, path: Path) -> None:
        self.path = path
        path.parent.mkdir(parents=True, exist_ok=True)
        with closing(self._connect()) as conn, conn:
            conn.executescript("""
                CREATE TABLE IF NOT EXISTS workflows (
                    id TEXT PRIMARY KEY, name TEXT NOT NULL, steps TEXT NOT NULL,
                    interval INTEGER NOT NULL, next_run INTEGER, expires INTEGER NOT NULL,
                    grant TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS workflow_runs (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    workflow_id TEXT NOT NULL REFERENCES workflows(id) ON DELETE CASCADE,
                    started INTEGER NOT NULL, status TEXT NOT NULL, detail TEXT NOT NULL
                );
                CREATE INDEX IF NOT EXISTS workflow_run_history ON workflow_runs(workflow_id,id DESC);
            """)

    def _connect(self) -> sqlite3.Connection:
        conn = sqlite3.connect(self.path, timeout=2)
        conn.execute("PRAGMA foreign_keys=ON")
        return conn

    @staticmethod
    def _decode(row: tuple) -> Workflow:
        identifier, name, payload, interval, next_run, expires, grant = row
        try:
            steps = tuple(Step(Intent(intent), target) for intent, target in json.loads(payload))
        except (ValueError, TypeError, RecursionError) as error:
            raise AutomationError("Invalid saved workflow steps.") from error
        _validate_steps(steps)
        return Workflow(identifier, name, steps, interval, next_run, expires, grant)

    def approve(
        self, name: str, steps: tuple[Step, ...], start: int, interval: int, expires: int, *,
        approved: bool, workflow_id: str | None = None,
    ) -> str:
        if not approved:
            raise AutomationError("Confirm the exact workflow steps and schedule to grant access.")
        _validate_steps(steps)
        now = int(time.time())
        name = name.strip()
        if not name or len(name) > 80 or interval not in CADENCES or not now - 60 <= start < expires:
            raise AutomationError("Enter a name and choose a schedule within the grant period.")
        if not now < expires <= now + 30 * 86400 + 60:
            raise AutomationError("Choose an approval period of at most 30 days.")
        identifier = workflow_id or uuid.uuid4().hex
        payload = json.dumps([(step.intent.value, step.target) for step in steps], ensure_ascii=False)
        fields = (name, payload, interval, start, expires, uuid.uuid4().hex)
        with closing(self._connect()) as conn, conn:
            conn.execute("BEGIN IMMEDIATE")
            if workflow_id is None:
                count, = conn.execute("SELECT count(*) FROM workflows").fetchone()
                if count >= MAX_SCHEDULES:
                    raise AutomationError(f"Delete a schedule before adding more than {MAX_SCHEDULES}.")
                conn.execute("INSERT INTO workflows VALUES (?, ?, ?, ?, ?, ?, ?)", (identifier, *fields))
            else:
                cursor = conn.execute(
                    "UPDATE workflows SET name=?, steps=?, interval=?, next_run=?, expires=?, grant=? WHERE id=?",
                    (*fields, identifier),
                )
                if cursor.rowcount != 1:
                    raise AutomationError("This workflow has been deleted.")
        return identifier

    def workflows(self) -> tuple[Workflow, ...]:
        with closing(self._connect()) as conn:
            return tuple(self._decode(row) for row in conn.execute("SELECT * FROM workflows ORDER BY name, id"))

    def revoke(self, workflow_id: str) -> None:
        with closing(self._connect()) as conn, conn:
            conn.execute("UPDATE workflows SET grant='', next_run=NULL WHERE id=?", (workflow_id,))

    def revoke_reviewed(self, workflows: tuple[Workflow, ...]) -> None:
        with closing(self._connect()) as conn, conn:
            conn.execute("BEGIN IMMEDIATE")
            for workflow in workflows:
                cursor = conn.execute(
                    "UPDATE workflows SET grant='', next_run=NULL WHERE id=? AND grant=? AND grant<>''",
                    (workflow.id, workflow.grant),
                )
                if cursor.rowcount != 1:
                    raise AutomationError("A schedule changed during confirmation. Review the current schedules and try again.")

    def delete(self, workflow_id: str) -> None:
        with closing(self._connect()) as conn, conn:
            conn.execute("DELETE FROM workflows WHERE id=?", (workflow_id,))

    def claim(self, workflow_id: str | None = None) -> Run | None:
        now = int(time.time())
        with closing(self._connect()) as conn, conn:
            conn.execute("BEGIN IMMEDIATE")
            conn.execute(
                "UPDATE workflow_runs SET status='interrupted',detail='Run did not finish.' "
                "WHERE status='running' AND started < ?", (now - 300,),
            )
            if conn.execute("SELECT 1 FROM workflow_runs WHERE status='running' LIMIT 1").fetchone():
                return None
            condition, params = ("id=?", (workflow_id,)) if workflow_id else ("next_run<=?", (now,))
            row = conn.execute(
                "SELECT * FROM workflows WHERE grant<>'' AND expires>? AND " + condition + " ORDER BY next_run LIMIT 1",
                (now, *params),
            ).fetchone()
            if row is None:
                return None
            workflow = self._decode(row)
            scheduled = workflow.next_run
            if scheduled is not None and scheduled <= now:
                next_run = now + workflow.interval if workflow.interval else None
                conn.execute("UPDATE workflows SET next_run=? WHERE id=?", (next_run, workflow.id))
            cursor = conn.execute(
                "INSERT INTO workflow_runs(workflow_id,started,status,detail) VALUES (?,?,'running','')",
                (workflow.id, now),
            )
            if cursor.lastrowid is None:
                raise AutomationError("Could not record the workflow run.")
            return Run(cursor.lastrowid, workflow)

    def authorized(self, run: Run) -> bool:
        with closing(self._connect()) as conn:
            row = conn.execute(
                "SELECT w.* FROM workflows w JOIN workflow_runs r ON r.workflow_id=w.id "
                "WHERE w.id=? AND r.id=? AND r.status='running'", (run.workflow.id, run.id),
            ).fetchone()
            if row is None:
                return False
            current = self._decode(row)
            return (
                bool(current.grant) and current.grant == run.workflow.grant
                and current.expires > int(time.time()) and current.steps == run.workflow.steps
            )

    def finish(self, run: Run, status: str, detail: str) -> None:
        with closing(self._connect()) as conn, conn:
            conn.execute(
                "UPDATE workflow_runs SET status=?, detail=? WHERE id=? AND status='running'",
                (status, detail[:8000], run.id),
            )
            conn.execute("""
                DELETE FROM workflow_runs WHERE workflow_id=? AND id NOT IN (
                    SELECT id FROM workflow_runs WHERE workflow_id=? ORDER BY id DESC LIMIT 50
                )
            """, (run.workflow.id, run.workflow.id))

    def history(self, workflow_id: str) -> tuple[RunRecord, ...]:
        with closing(self._connect()) as conn:
            return tuple(RunRecord(*row) for row in conn.execute(
                "SELECT started,status,detail FROM workflow_runs WHERE workflow_id=? ORDER BY id DESC LIMIT 50",
                (workflow_id,),
            ))

    def recent_activity(self, since: int) -> tuple[tuple[str, RunRecord], ...]:
        with closing(self._connect()) as conn:
            return tuple((name, RunRecord(started, status, detail)) for name, started, status, detail in conn.execute(
                "SELECT w.name, r.started, r.status, r.detail FROM workflow_runs r "
                "JOIN workflows w ON w.id=r.workflow_id WHERE r.started>=? ORDER BY r.id DESC LIMIT 20",
                (since,),
            ))


def execute(
    store: AutomationStore, run: Run, index: Path, stop_requested: Callable[[], bool],
) -> str:
    def check_permission() -> None:
        if stop_requested():
            raise InterruptedError("Workflow cancelled.")
        if not store.authorized(run):
            raise AutomationError("Workflow permission was revoked or expired.")

    def calculate_step(request: ActionRequest) -> ActionResult:
        result = calculate(request.command.target or "")
        if result is None:
            return ActionResult("Invalid expression.", False, "calculation_failed")
        return ActionResult(f"{request.command.target} = {result}", True)

    def search_step(request: ActionRequest) -> ActionResult:
        if not configured(index):
            return ActionResult("Configure approved folders before searching.", False, "index_not_configured")
        results = search_files(request.command.target or "", index, stop_requested=stop_requested)
        paths = "; ".join(str(match.path) for match in results.matches[:5])
        return ActionResult(f"Found {len(results.matches)} matches. {paths}".strip(), True)

    registry = ActionRegistry()
    registry.register(Capability(Intent.CALCULATE, "Calculate"), calculate_step)
    registry.register(Capability(Intent.SEARCH_FILES, "Search indexed files"), search_step)
    registry.register(
        Capability(Intent.REMINDER, "Reminder"),
        lambda item: ActionResult(f"Reminder: {item.command.target}", True),
    )
    outputs = []
    try:
        for step in run.workflow.steps:
            check_permission()
            result = registry.dispatch(
                ActionRequest(Command(step.intent, step.target), step.target, "automation"), allowed_intents=_CAPABILITIES,
            )
            check_permission()
            outputs.append(result.text)
            if not result.success:
                store.finish(run, "failed", "\n".join(outputs))
                return "failed"
    except InterruptedError:
        store.finish(run, "cancelled", "Workflow cancelled.")
        return "cancelled"
    except AutomationError as error:
        store.finish(run, "blocked", str(error))
        return "blocked"
    except (OSError, sqlite3.Error):
        store.finish(run, "failed", "Could not read the local index or workflow storage.")
        return "failed"
    else:
        store.finish(run, "completed", "\n".join(outputs))
        return "completed"
