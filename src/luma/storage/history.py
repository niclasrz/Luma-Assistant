"""Private, per-file cleanup history. An intent is durable before its move starts."""

import csv
import json
import os
import sqlite3
from collections.abc import Callable
from contextlib import closing, contextmanager
from dataclasses import asdict, dataclass, replace
from datetime import datetime
from pathlib import Path
from uuid import uuid4

from luma.maintenance import MaintenanceError
from luma.maintenance.journal import private_database
from luma.paths import data_directory

BIN = "Recycle Bin" if os.name == "nt" else "Trash"
TRASHED = f"Moved to {BIN}"
STAGED = "Moved to recovery"
PENDING = "Pending"
ACTIVE = "Processing"
UNKNOWN = "Check manually"
PROTECTED = "Protected"
SKIPPED = "Skipped"
FAILED = "Failed"
CANCELLED = "Cancelled"
SUCCESS = (TRASHED, STAGED)


@dataclass(frozen=True)
class Item:
    path: str
    size: int
    allocated: int | None
    modified: str
    application: str
    reason: str
    risk: str
    regeneration: str
    destination: str
    eligible: bool = True

    @property
    def kind(self) -> str:
        return Path(self.path).suffix[1:].upper() or "File"


@dataclass(frozen=True)
class Record:
    item: Item
    state: str
    detail: str = ""

    @property
    def restoration(self) -> str:
        if self.state == TRASHED:
            return f"From {BIN} while retained. Return it to the original path shown."
        if self.state == STAGED:
            return "Review undo in the source folder while the recovery copy is intact."
        if self.state in (ACTIVE, UNKNOWN, FAILED):
            return "Check the original path, destination and any recovery folder."
        return "No move recorded."


@dataclass(frozen=True)
class Report:
    identifier: str
    started: str
    records: tuple[Record, ...]
    warning: str = ""

    @property
    def moved(self) -> int:
        return sum(r.state in SUCCESS for r in self.records)

    @property
    def errors(self) -> tuple[str, ...]:
        return tuple(f"{r.item.path} — {r.detail}" for r in self.records
                     if r.state in (FAILED, UNKNOWN, SKIPPED, PROTECTED))

    @property
    def recovered(self) -> int | None:
        # Neither a same-volume rename nor a recycle operation releases file blocks.
        return None if any(r.state in (ACTIVE, UNKNOWN) for r in self.records) else 0


def initial(items: tuple[Item, ...]) -> tuple[Record, ...]:
    return tuple(Record(i, PENDING) if i.eligible else Record(i, PROTECTED, i.reason) for i in items)


@contextmanager
def database():
    data = data_directory()
    root = data.parent.resolve() / data.name
    if not data.is_absolute() or root.resolve() != root:
        raise MaintenanceError("The local cleanup history folder is unavailable.")
    with closing(private_database(root / "maintenance" / "cleanup.sqlite3")) as db:
        db.execute("PRAGMA synchronous=FULL")
        db.execute("""CREATE TABLE IF NOT EXISTS batches (
            id TEXT PRIMARY KEY, started TEXT NOT NULL, finished INTEGER NOT NULL DEFAULT 0)""")
        db.execute("""CREATE TABLE IF NOT EXISTS items (
            batch TEXT NOT NULL, position INTEGER NOT NULL, item TEXT NOT NULL,
            state TEXT NOT NULL, detail TEXT NOT NULL, PRIMARY KEY(batch,position))""")
        yield db


Notify = Callable[[Record], None]


class Batch:
    def __init__(self, items: tuple[Item, ...], notify: Notify):
        if not items or len({i.path for i in items}) != len(items):
            raise MaintenanceError("Review a distinct list of files.")
        self.identifier = uuid4().hex
        self.started = datetime.now().astimezone().isoformat(timespec="seconds")
        self.records = {r.item.path: r for r in initial(items)}
        self.positions = {key: i for i, key in enumerate(self.records)}
        self.notify = notify
        self.warning = ""
        self.db: sqlite3.Connection | None = None

    def update(self, path: str, state: str, detail: str = "") -> None:
        current = self.records[path]
        if (self.db is None or not current.item.eligible or current.state not in (PENDING, ACTIVE)
                or (state in SUCCESS and current.state != ACTIVE)):
            raise MaintenanceError("File is outside the pending approval.")
        record = replace(current, state=state, detail=detail)
        # Retain a known result for the live report even if the disk fills during commit.
        self.records[path] = record
        with self.db:
            cursor = self.db.execute("UPDATE items SET state=?,detail=? WHERE batch=? AND position=?",
                                     (state, detail, self.identifier, self.positions[path]))
            if cursor.rowcount != 1:
                raise MaintenanceError("The cleanup history changed.")
        self.notify(record)

    def run(self, work: Callable[[], None]) -> Report:
        try:
            with database() as db:
                self.db = db
                with db:
                    db.execute("INSERT INTO batches(id,started) VALUES (?,?)", (self.identifier, self.started))
                    db.executemany("INSERT INTO items VALUES (?,?,?,?,?)", (
                        (self.identifier, n, json.dumps(asdict(r.item)), r.state, r.detail)
                        for n, r in enumerate(self.records.values())))
                work()
                with db:
                    for key, record in self.records.items():
                        if record.state == PENDING:
                            self.records[key] = replace(record, state=CANCELLED, detail="Stopped before moving.")
                    db.execute("UPDATE items SET state=?,detail=? WHERE batch=? AND state=?",
                               (CANCELLED, "Stopped before moving.", self.identifier, PENDING))
                    db.execute("UPDATE batches SET finished=1 WHERE id=?", (self.identifier,))
        except Exception as exc:  # noqa: BLE001 - report native failures without starting another move
            self.warning = f"Cleanup stopped. History may be incomplete. Export this report. {exc}"
        finally:
            self.db = None
        records = tuple(_interrupted(r) for r in self.records.values())
        return Report(self.identifier, self.started, records, self.warning)


def _interrupted(record: Record) -> Record:
    if record.state == ACTIVE:
        return replace(record, state=UNKNOWN, detail=f"Move unconfirmed. {record.detail}")
    if record.state == PENDING:
        return replace(record, state=SKIPPED, detail="No move started.")
    return record


def batches(offset: int = 0) -> list[tuple[str, str]]:
    with database() as db:
        return db.execute("SELECT id,started FROM batches ORDER BY rowid DESC LIMIT 51 OFFSET ?", (offset,)).fetchall()


def load(identifier: str) -> Report:
    with database() as db:
        row = db.execute("SELECT started,finished FROM batches WHERE id=?", (identifier,)).fetchone()
        if not row:
            raise MaintenanceError("Cleanup report unavailable.")
        records = tuple(_interrupted(Record(Item(**json.loads(item)), state, detail))
                        for item, state, detail in db.execute(
                            "SELECT item,state,detail FROM items WHERE batch=? ORDER BY position", (identifier,)))
    return Report(identifier, row[0], records, "" if row[1] else "Incomplete session. Verify any unconfirmed moves.")


def _cell(value: object) -> object:
    if isinstance(value, str) and value.lstrip().startswith(("=", "+", "-", "@")):
        return "'" + value
    return value


def export(report: Report, path: Path) -> None:
    """Write a new local file only. Never overwrite an existing document or follow a final link."""
    fd = os.open(path, os.O_CREAT | os.O_EXCL | os.O_WRONLY | getattr(os, "O_BINARY", 0), 0o600)
    with os.fdopen(fd, "w", newline="", encoding="utf-8-sig") as stream:
        writer = csv.writer(stream)
        writer.writerow(("Batch", "Started", "Name", "Original path", "Type", "Bytes", "Allocated bytes",
                         "Modified", "Application", "Risk", "Reason", "Regeneration", "Planned destination",
                         "Outcome", "Detail", "Restoration at cleanup", "Recovered bytes", "Report warning"))
        for record in report.records:
            i = record.item
            writer.writerow(map(_cell, (report.identifier, report.started, Path(i.path).name, i.path,
                            i.kind, i.size, i.allocated, i.modified, i.application, i.risk, i.reason, i.regeneration,
                            i.destination, record.state, record.detail, record.restoration,
                            None if record.state == UNKNOWN else 0, report.warning)))
