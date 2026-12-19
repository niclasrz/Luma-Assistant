"""Only reviewed, unchanged regular files can reach the native trash adapter."""

import ctypes
import hashlib
import os
import sys
import time
from collections.abc import Callable
from pathlib import Path
from uuid import uuid4

from luma.maintenance import MaintenanceError
from luma.maintenance.native import file_id, move, read_file
from luma.maintenance.scope import RECOVERY, Identity, Scope
from luma.storage import history
from luma.storage.details import describe
from luma.storage.policy import Risk, area, category, folder_category, policy
from luma.storage.query import FIELDS, MAX_SELECTION, File, file_row
from luma.storage.scan import Cancel, Inventory, open_files


def check_file(scan: Inventory, entry: File) -> tuple[Scope, Identity]:
    if not scan.summary.complete or not entry.eligible:
        raise MaintenanceError("No completed review.")
    row = scan.db.execute(f"SELECT {FIELDS} FROM files f JOIN dirs d ON d.id=f.folder WHERE f.rowid=?",
                          (entry.key,)).fetchone()
    if row is None or file_row(row) != entry:
        raise MaintenanceError("Selection changed.")
    path = entry.path
    scope = Scope.grant(path.parent, home=scan.home)
    if scope.device != scan.device:
        raise MaintenanceError("Drive changed.")
    info = path.lstat()
    expected = Identity(scan.device, entry.inode, entry.size, entry.modified, entry.changed)
    if Identity.from_stat(info) != expected:
        raise MaintenanceError("File changed.")
    base = folder_category(Path("/") / path.parent.relative_to(scan.home))
    kind = category(base, path.name.casefold(), path.suffix.casefold())
    risk, reason = policy(area(path.parent, scan.home), kind, path.name.casefold(), path.suffix.casefold(),
                          info, int((time.time() - info.st_mtime) // 86400), False)
    if (risk, reason) != (entry.risk, entry.reason):
        raise MaintenanceError("Review classification changed.")
    native = file_id(scope, (path.name,))
    if not expected.same_file(native) or Identity.from_stat(path.lstat()) != expected:
        raise MaintenanceError("File changed during inspection.")
    if os.name == "nt":
        from luma.screen.windows import capture_library

        owned = capture_library()[0].luma_owned_file
        owned.argtypes, owned.restype = (ctypes.c_wchar_p,), ctypes.c_bool
        if not owned(str(path)):
            raise MaintenanceError("Owner could not be verified.")
    return scope, native


def content(scan: Inventory, entry: File, cancel: Cancel) -> str:
    scope, identity = check_file(scan, entry)
    digest = hashlib.sha256()
    with read_file(scope, (entry.path.name,), identity) as stream:
        while chunk := stream.read(1024 * 1024):
            if cancel():
                raise InterruptedError
            digest.update(chunk)
    return digest.hexdigest()


def duplicates(scan: Inventory, cancel: Cancel, report: Callable[[int], None]) -> int:
    """Explicit opt-in. Only read same-sized personal files, never cloud placeholders."""
    db = scan.db
    db.execute("CREATE TEMP TABLE IF NOT EXISTS hashes(file INTEGER PRIMARY KEY, digest TEXT)")
    db.execute("DELETE FROM hashes")
    db.set_progress_handler(lambda: int(cancel()), 2000)
    checked = 0
    try:
        rows = db.execute(f"""
            SELECT {FIELDS} FROM files f JOIN dirs d ON d.id=f.folder
            WHERE risk=? AND size>0 AND size IN (
              SELECT size FROM files WHERE risk=? GROUP BY size HAVING COUNT(*)>1
            ) ORDER BY size
        """, (Risk.REVIEW, Risk.REVIEW))
        for row in rows:
            if cancel():
                raise InterruptedError
            entry = file_row(row)
            try:
                digest = content(scan, entry, cancel)
            except InterruptedError:
                raise
            except (OSError, MaintenanceError):
                continue
            db.execute("INSERT INTO hashes VALUES(?,?)", (entry.key, digest))
            checked += 1
            if checked % 50 == 0:
                report(checked)
        db.execute("DELETE FROM hashes WHERE digest IN (SELECT digest FROM hashes GROUP BY digest HAVING COUNT(*)=1)")
        if cancel():
            raise InterruptedError
        # Never expose partially compared or unique files as duplicates.
        db.set_progress_handler(None, 0)
        db.execute("DELETE FROM copies")
        db.execute("INSERT INTO copies SELECT file,digest FROM hashes")
        db.execute("DROP TABLE hashes")
        db.commit()
        return db.execute("SELECT count(*) FROM copies").fetchone()[0]
    finally:
        db.set_progress_handler(None, 0)


def native_trash(path: Path) -> None:
    platform = sys.platform
    if platform == "darwin":
        from PySide6.QtCore import QFile

        ok = QFile(str(path)).moveToTrash()
    elif os.name == "nt":
        from luma.screen.windows import capture_library

        recycle = capture_library()[0].luma_recycle
        recycle.argtypes, recycle.restype = (ctypes.c_wchar_p,), ctypes.c_bool
        ok = recycle(str(path))
    else:
        ok = False
    if not ok:
        raise MaintenanceError("System trash unavailable.")


def _trash(source: Scope, identity: Identity, entry: File, stage: Path) -> str:
    name = entry.path.name
    # The shell accepts paths, not handles. Isolate this one name with the
    # existing exclusive, same-device rename, then verify the moved inode.
    moved = False
    note = ""
    stage.mkdir(mode=0o700)
    try:
        target = Scope.grant(stage, home=source.home)
        if file_id(source, (name,)) != identity:
            raise MaintenanceError("The selected file changed.")
        move(source, (name,), (name,), identity, {}, target_scope=target)
        current = file_id(target, (name,))
        if not identity.same_file(current):
            raise MaintenanceError("Unexpected identity in recovery folder.")
        try:
            target.check()
            if current != file_id(target, (name,)):
                raise MaintenanceError("Staged file changed.")
            native_trash(stage / name)
            moved = True
        except Exception:
            move(target, (name,), (name,), current, {}, target_scope=source)
            raise
    finally:
        # Never recursively remove a folder, including on failed rollback.
        try:
            stage.rmdir()
        except OSError as error:
            if not moved:
                raise MaintenanceError(f"Check recovery folder {stage}. {error}") from error
            note = f"Moved. Check leftover staging folder {stage}. {error}"
    return note


def apply(scan: Inventory, approved: tuple[File, ...], cancel: Cancel,
          notify: history.Notify = lambda _: None, *, excluded: tuple[File, ...] = ()) -> history.Report:
    entries = approved + excluded
    if (not approved or len(entries) > MAX_SELECTION or len({e.key for e in entries}) != len(entries)
            or any(e.eligible for e in excluded)):
        raise MaintenanceError("Invalid selection.")
    batch = history.Batch(tuple(describe(e) for e in entries), notify)

    def process() -> None:
        if cancel():
            return
        # No cancellation point inside a rename, Trash handoff or rollback.
        try:
            opened = open_files(cancel)
        except InterruptedError:
            return
        for entry in approved:
            if cancel():
                break
            if not entry.eligible:
                continue
            path = str(entry.path)
            if os.path.normcase(path) in opened:
                batch.update(path, history.SKIPPED, "Currently in use.")
                continue
            stage = entry.path.parent / (RECOVERY + uuid4().hex)
            batch.update(path, history.ACTIVE, f"Temporary recovery folder {stage}")
            try:
                if entry.digest and content(scan, entry, cancel) != entry.digest:
                    raise MaintenanceError("Contents changed.")
                source, identity = check_file(scan, entry)
            except InterruptedError:
                batch.update(path, history.CANCELLED, "Stopped during verification.")
                break
            except (OSError, MaintenanceError, RuntimeError) as error:
                batch.update(path, history.SKIPPED, str(error))
                continue
            if cancel():
                batch.update(path, history.CANCELLED, "Stopped before moving.")
                break
            try:
                note = _trash(source, identity, entry, stage)
            except (OSError, MaintenanceError, RuntimeError) as error:
                batch.update(path, history.FAILED, str(error))
            else:
                batch.update(path, history.TRASHED, note)

    return batch.run(process)
