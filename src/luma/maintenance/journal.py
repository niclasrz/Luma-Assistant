"""Durable per-file intents, bounded execution, and restart-safe restore plans."""

from __future__ import annotations

import json
import os
import sqlite3
import stat
import time
from collections.abc import Callable
from contextlib import closing
from dataclasses import astuple, dataclass
from pathlib import Path
from uuid import uuid4

from filelock import FileLock, Timeout

from luma.maintenance import MaintenanceError
from luma.maintenance.native import directory_id, file_id, move, prepare_directory
from luma.maintenance.plans import (
    EXPIRY_SECONDS,
    MAX_MOVES,
    Approval,
    Plan,
    Step,
    _listing,
    parent_snapshot,
    unique,
)
from luma.maintenance.scope import (
    Cancel,
    Identity,
    Scope,
    check_cancel,
    linked,
    validate_relative,
)

Progress = Callable[[Step, str, str], None]


def _pack(identity: Identity) -> str:
    return json.dumps(astuple(identity))


@dataclass(frozen=True, slots=True)
class Outcome:
    moved: tuple[Step, ...]
    skipped: tuple[str, ...]
    cancelled: bool = False
    uncertain: bool = False


def private_database(path: Path) -> sqlite3.Connection:
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    parent = path.parent
    info = parent.lstat()
    if (linked(info) or parent.absolute() != parent.resolve()
            or (os.name != "nt" and (info.st_mode & 0o077 or info.st_uid != os.getuid()))):
        raise MaintenanceError("The private maintenance journal directory is unsafe.")
    if path.is_symlink():
        raise MaintenanceError("The maintenance journal cannot be a link.")
    flags = os.O_CREAT | os.O_WRONLY | getattr(os, "O_NOFOLLOW", 0)
    descriptor = os.open(path, flags, 0o600)
    try:
        info = os.fstat(descriptor)
        if (not stat.S_ISREG(info.st_mode) or info.st_nlink != 1 or linked(info)
                or (os.name != "nt" and (info.st_mode & 0o077 or info.st_uid != os.getuid()))):
            raise MaintenanceError("The maintenance journal file is unsafe.")
    finally:
        os.close(descriptor)
    return sqlite3.connect(path, timeout=0.25)


class Journal:
    def __init__(self, path: Path) -> None:
        self.path = path

    def _db(self) -> sqlite3.Connection:
        db = private_database(self.path)
        try:
            db.execute("PRAGMA synchronous=FULL")
            db.execute("""CREATE TABLE IF NOT EXISTS steps (
                id TEXT PRIMARY KEY, batch TEXT NOT NULL, root TEXT NOT NULL, root_id TEXT NOT NULL,
                source TEXT NOT NULL, destination TEXT NOT NULL, expected TEXT NOT NULL, observed TEXT,
                state TEXT NOT NULL, restores TEXT NOT NULL
            )""")
            db.execute("CREATE INDEX IF NOT EXISTS steps_root ON steps(root, root_id)")
            return db
        except sqlite3.Error:
            db.close()
            raise

    def _outcome(self, step_id: str, state: str, observed: Identity | None = None, restores: str = "") -> None:
        with closing(self._db()) as db, db:
            db.execute("UPDATE steps SET state=?,observed=? WHERE id=?",
                       (state, _pack(observed) if observed else None, step_id))
            if restores and state == "moved":
                db.execute("UPDATE steps SET state='restored' WHERE id=?", (restores,))

    def _intent(self, plan: Plan, number: int, step: Step) -> str:
        identifier = f"{plan.identifier}:{number}"
        with closing(self._db()) as db, db:
            db.execute(
                "INSERT INTO steps VALUES (?,?,?,?,?,?,?,NULL,'pending',?)",
                (identifier, plan.identifier, str(plan.scope.path), json.dumps(plan.scope.identity),
                 json.dumps(step.source), json.dumps(step.destination), _pack(step.identity), step.restores),
            )
        return identifier

    def apply(self, plan: Plan, approval: Approval, cancelled: Cancel,
              progress: Progress = lambda *_: None) -> Outcome:
        approval.take(plan)
        if cancelled():
            return Outcome((), (), cancelled=True)
        if not 1 <= len(plan.steps) <= MAX_MOVES:
            raise MaintenanceError("The approved batch size is invalid.")
        plan.scope.check()
        # Validate the private directory before opening the inter-process lock.
        with closing(self._db()):
            pass
        lock = FileLock(str(self.path.with_suffix(".lock")), timeout=0.15)
        try:
            with lock:
                return self._apply(plan, cancelled, progress)
        except Timeout as error:
            raise MaintenanceError("Another maintenance batch is active.") from error

    def _apply(self, plan: Plan, cancelled: Cancel, progress: Progress) -> Outcome:
        moved = []
        skipped = []
        directories = dict(plan.directories)
        ready = {}
        for number, step in enumerate(plan.steps):
            if cancelled():
                return Outcome(tuple(moved), tuple(skipped), cancelled=True)
            scope = plan.scope
            progress(step, "checking", "")
            try:
                scope.check()
                validate_relative(step.source)
                validate_relative(step.destination)
                if file_id(scope, step.source) != step.identity:
                    raise MaintenanceError("File changed.")
                if step.retained is not None and file_id(scope, (step.retained[0],)) != step.retained[1]:
                    raise MaintenanceError("The copy being kept changed.")
                target = scope.path.joinpath(*step.destination)
                try:
                    target.lstat()
                except FileNotFoundError:
                    pass
                else:
                    raise MaintenanceError("Destination now exists.")
                for parts in (step.source, step.destination):
                    if len(parts) == 2 and parts[0] not in ready:
                        ready[parts[0]] = prepare_directory(scope, parts[0], directories[parts[0]])
            except (OSError, MaintenanceError) as error:
                progress(step, "skipped", str(error))
                skipped.append(step.source[-1])
                continue
            if cancelled():
                progress(step, "cancelled", "Stopped before moving.")
                return Outcome(tuple(moved), tuple(skipped), cancelled=True)
            # A committed intent always precedes the native move.
            try:
                step_id = self._intent(plan, number, step)
            except (OSError, MaintenanceError, sqlite3.Error):
                return Outcome(tuple(moved), tuple(skipped), uncertain=True)
            try:
                move(scope, step.source, step.destination, step.identity, ready)
            except (OSError, MaintenanceError) as error:
                try:
                    unchanged = file_id(scope, step.source) == step.identity
                except (OSError, MaintenanceError):
                    unchanged = False
                if not unchanged:
                    return Outcome(tuple(moved), tuple(skipped), uncertain=True)
                try:
                    self._outcome(step_id, "skipped")
                except (OSError, MaintenanceError, sqlite3.Error):
                    return Outcome(tuple(moved), tuple(skipped), uncertain=True)
                progress(step, "failed", str(error))
                skipped.append(step.source[-1])
                continue
            try:
                scope.check()
                if any(
                    directory_id(scope, scope.path / parts[0]) != ready[parts[0]]
                    for parts in (step.source, step.destination) if len(parts) == 2
                ):
                    return Outcome(tuple(moved), tuple(skipped), uncertain=True)
                final = file_id(scope, step.destination)
                if not step.identity.same_file(final):
                    return Outcome(tuple(moved), tuple(skipped), uncertain=True)
                self._outcome(step_id, "moved", final, step.restores)
            except (OSError, MaintenanceError, sqlite3.Error):
                return Outcome(tuple(moved), tuple(skipped), uncertain=True)
            progress(step, "moved", "")
            moved.append(step)
        return Outcome(tuple(moved), tuple(skipped))

    def restore_preview(self, scope: Scope, cancelled: Cancel) -> Plan | None:
        scope.check()
        if not self.path.exists():
            return None
        with closing(self._db()):
            pass
        try:
            with FileLock(str(self.path.with_suffix(".lock")), timeout=0.15):
                self._reconcile(scope, cancelled)
                return self._restore_preview(scope, cancelled)
        except Timeout as error:
            raise MaintenanceError("Another maintenance batch is active.") from error

    def _reconcile(self, scope: Scope, cancelled: Cancel) -> None:
        with closing(self._db()) as db:
            rows = db.execute(
                """SELECT id,source,destination,expected,restores FROM steps
                   WHERE root=? AND root_id=? AND state='pending' ORDER BY rowid LIMIT ?""",
                (str(scope.path), json.dumps(scope.identity), MAX_MOVES + 1),
            ).fetchall()
        if len(rows) > MAX_MOVES:
            raise MaintenanceError("Too many unfinished moves. Inspect the recovery folder manually.")
        for identifier, source, target, expected, restores in rows:
            check_cancel(cancelled)
            before = Identity(*json.loads(expected))
            old = validate_relative(tuple(json.loads(source)))
            new = validate_relative(tuple(json.loads(target)))
            try:
                start = file_id(scope, old)
            except FileNotFoundError:
                start = None
            try:
                finish = file_id(scope, new)
            except FileNotFoundError:
                finish = None
            if start == before:
                self._outcome(identifier, "skipped")
            elif finish is not None and finish.same_file(before):
                self._outcome(identifier, "moved", finish, restores)
            else:
                raise MaintenanceError("An unfinished move could not be verified. Inspect the folder manually.")

    def _restore_preview(self, scope: Scope, cancelled: Cancel) -> Plan | None:
        with closing(self._db()) as db:
            records = db.execute(
                """SELECT id,batch,source,destination,expected,observed FROM steps
                   WHERE root=? AND root_id=? AND state='moved'
                   AND restores='' ORDER BY rowid DESC LIMIT ?""",
                (str(scope.path), json.dumps(scope.identity), MAX_MOVES + 1),
            ).fetchall()
        if not records:
            return None
        chosen = records[0][1]
        occupied = _listing(scope.path)
        steps = []
        labels = set()
        for identifier, batch, source, destination, expected, observed in records:
            check_cancel(cancelled)
            if batch != chosen:
                break
            old = validate_relative(tuple(json.loads(source)))
            new = validate_relative(tuple(json.loads(destination)))
            identity = Identity(*json.loads(expected))
            try:
                actual = file_id(scope, new)
            except FileNotFoundError as error:
                raise MaintenanceError("A recovery file was moved or removed. Inspect the folder manually.") from error
            if (not identity.same_file(actual)
                    or (observed is not None and Identity(*json.loads(observed)) != actual)):
                raise MaintenanceError("A recovery file changed after the original move. Review it manually.")
            if len(old) != 1 or len(new) != 2:
                raise MaintenanceError("The stored recovery path is outside the supported layout.")
            labels.add(new[0])
            steps.append(Step(new, (unique(occupied, old[0]),), actual, restores=identifier))
        if not steps:
            return None
        directories = parent_snapshot(scope, labels)
        return Plan(uuid4().hex, scope, tuple(steps), tuple(directories.items()), "restore",
                    time.monotonic() + EXPIRY_SECONDS)
