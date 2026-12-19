"""A single streaming traversal into a private, temporary SQLite inventory."""

import os
import shutil
import sqlite3
import stat
import sys
import time
from collections import Counter
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from dataclasses import dataclass, field, replace
from pathlib import Path
from tempfile import gettempdir

import psutil

from luma.maintenance.scope import linked
from luma.storage.policy import (
    Category,
    Reason,
    Risk,
    area,
    category,
    folder_category,
    policy,
)
from luma.storage.volumes import Usage, allocated, system_volume, usage

Cancel = Callable[[], bool]
RESERVE = 512 * 1024**2


@dataclass
class Summary:
    root: Path
    disk: Usage
    categories: Counter[Category] = field(default_factory=Counter)
    count: int = 0
    safe: int = 0
    denied: int = 0
    skipped: int = 0
    links: int = 0
    unknown: int = 0
    complete: bool = False
    updated: float = 0

    @property
    def measured(self) -> int:
        return sum(self.categories.values())


def open_files(cancel: Cancel = lambda: False) -> set[str]:
    paths: set[str] = set()
    try:
        processes = list(psutil.process_iter(["pid"]))
    except (psutil.Error, OSError):
        processes = [psutil.Process()]
    for process in processes:
        if cancel():
            raise InterruptedError
        try:
            paths.update(os.path.normcase(f.path) for f in process.open_files())
        except (psutil.Error, OSError):
            continue
    return paths


@contextmanager
def listing(path: Path, expected: os.stat_result) -> Iterator[int | Path]:
    # Keep the directory open across enumeration and descent. Never accept
    # a link, junction, or a replacement between discovery and enumeration.
    if os.name == "nt":
        from luma.maintenance.windows import _kernel, _open

        handle = _open(path, 0x80, 3, directory=True)
        try:
            current = path.lstat()
            if linked(current) or not os.path.samestat(current, expected):
                raise OSError("Changed directory")
            yield path
        finally:
            _kernel().CloseHandle(handle)
    else:
        fd = os.open(path, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
        try:
            if not os.path.samestat(os.fstat(fd), expected):
                raise OSError("Changed directory")
            yield fd
        finally:
            os.close(fd)


SCHEMA = """
PRAGMA journal_mode=OFF;
PRAGMA synchronous=OFF;
PRAGMA cache_size=-12288;
CREATE TABLE dirs(id INTEGER PRIMARY KEY, parent INTEGER, path TEXT, first INTEGER, last INTEGER);
CREATE INDEX children ON dirs(parent);
CREATE TABLE files(folder INTEGER, name TEXT, kind INTEGER, size INTEGER, bytes INTEGER,
                   modified INTEGER, risk INTEGER, reason INTEGER, inode TEXT, changed INTEGER);
CREATE TABLE issues(path TEXT, message TEXT);
CREATE TABLE copies(file INTEGER PRIMARY KEY, digest TEXT);
CREATE TABLE links(inode TEXT PRIMARY KEY) WITHOUT ROWID;
"""


class Inventory:
    """One owner at a time. A worker populates or queries this session cache."""

    def __init__(self, root: Path, home: Path | None = None):
        self.home = home or Path.home()
        self.summary = Summary(root, usage(root))
        self.device = root.lstat().st_dev
        self.db = sqlite3.connect("", check_same_thread=False)
        self.db.executescript(SCHEMA)

    def scan(self, cancel: Cancel = lambda: False, report: Callable[[Summary], None] = lambda _: None) -> Summary:
        summary = self.summary
        db = self.db
        now = time.time()
        tick = time.monotonic()
        opened = open_files(cancel) if not cancel() else set()
        visited = 0

        def check() -> None:
            nonlocal tick, visited
            visited += 1
            if cancel():
                raise InterruptedError
            if visited % 256 == 0 and time.monotonic() - tick >= 0.35:
                tick = time.monotonic()
                if shutil.disk_usage(gettempdir()).free < RESERVE:
                    raise sqlite3.OperationalError("Insufficient temporary space")
                report(replace(summary, categories=summary.categories.copy()))

        def issue(path: Path, error: OSError) -> None:
            summary.denied += 1
            db.execute("INSERT INTO issues VALUES(?,?)", (str(path), error.strerror or "Unavailable or changed"))

        def visit(folder: Path, expected: os.stat_result, parent: int, depth: int) -> None:
            check()
            if depth > 160:
                issue(folder, OSError("Depth limit"))
                return
            first = summary.count + 1
            key = db.execute("INSERT INTO dirs(parent,path,first) VALUES(?,?,?)", (parent, str(folder), first)).lastrowid
            assert key is not None
            local = folder.is_relative_to(self.home)
            logical = Path("/") / folder.relative_to(self.home) if local else folder
            base = folder_category(logical)
            zone = area(folder, self.home) if local and base not in (
                Category.APPS, Category.ENV, Category.DEVELOPER, Category.APP_DATA, Category.SYSTEM,
                Category.BROWSER, Category.BACKUPS, Category.TRASH,
            ) else ""
            prefix = os.path.join(str(folder), "")
            lower = logical.as_posix().casefold() + "/"
            try:
                with listing(folder, expected) as handle, os.scandir(handle) as entries:
                    for item in entries:
                        check()
                        name = item.name
                        if not name.isascii() and any(0xD800 <= ord(c) <= 0xDFFF for c in name):
                            summary.skipped += 1
                            continue
                        try:
                            # DirEntry.stat on Windows omits link counts and identities.
                            info = os.lstat(prefix + name) if os.name == "nt" else item.stat(follow_symlinks=False)
                            if linked(info) or info.st_dev != self.device:
                                summary.skipped += 1
                                continue
                            if stat.S_ISDIR(info.st_mode):
                                visit(folder / name, info, key, depth + 1)
                                continue
                            if not stat.S_ISREG(info.st_mode):
                                summary.skipped += 1
                                continue
                            if info.st_nlink > 1 and not db.execute(
                                "INSERT OR IGNORE INTO links VALUES(?)", (str(info.st_ino),)
                            ).rowcount:
                                summary.links += 1
                                continue
                            full = prefix + name
                            amount = allocated(full, info)
                            if amount is None:
                                summary.unknown += 1
                            folded = name.casefold()
                            suffix = os.path.splitext(folded)[1]
                            kind = category(base, folded, suffix)
                            days = int((now - info.st_mtime) // 86400)
                            risk, reason = policy(zone, kind, folded, suffix, info, days, os.path.normcase(full) in opened)
                            if reason == Reason.BUILD:
                                if "/deriveddata/" in lower:
                                    reason = Reason.DERIVED
                                elif "/node_modules/" in lower:
                                    reason = Reason.DEPENDENCY
                                elif "/.git/" in lower:
                                    reason = Reason.MANAGED
                            if amount is None:
                                risk, reason = Risk.PERMISSION, Reason.DENIED
                            eligible = risk in (Risk.SAFE, Risk.REVIEW)
                            db.execute("INSERT INTO files VALUES(?,?,?,?,?,?,?,?,?,?)", (
                                key, name, kind, info.st_size, amount, info.st_mtime_ns, risk, reason,
                                str(info.st_ino) if eligible else None, info.st_ctime_ns if eligible else None,
                            ))
                            summary.count += 1
                            summary.categories[kind] += amount or 0
                            if risk == Risk.SAFE:
                                summary.safe += amount or 0
                        except OSError as error:
                            if isinstance(error, InterruptedError):
                                raise
                            issue(folder / name, error)
            except OSError as error:
                if isinstance(error, InterruptedError):
                    raise
                issue(folder, error)
            db.execute("UPDATE dirs SET last=? WHERE id=?", (summary.count, key))

        root = summary.root
        expected = root.lstat()
        if linked(expected) or not root.is_absolute() or not stat.S_ISDIR(expected.st_mode) or root.resolve() != root:
            raise ValueError("Choose a real local volume or folder.")
        if sys.platform == "darwin" and root == system_volume():
            # Data firmlinks have two spellings. Traverse only the writable
            # volume, using the familiar path when both identify the same node.
            with listing(root, expected) as handle, os.scandir(handle) as entries:
                for item in entries:
                    path = root / item.name
                    try:
                        info = item.stat(follow_symlinks=False)
                        if linked(info) or info.st_dev != self.device or not stat.S_ISDIR(info.st_mode):
                            summary.skipped += 1
                            continue
                        alias = Path("/") / item.name
                        try:
                            if os.path.samestat(alias.lstat(), info):
                                path = alias
                        except OSError:
                            pass
                        visit(path, info, 0, 0)
                    except InterruptedError:
                        raise
                    except OSError as error:
                        issue(path, error)
        else:
            visit(root, expected, 0, 0)
        if cancel():
            raise InterruptedError
        if not os.path.samestat(expected, root.lstat()):
            raise OSError("Drive changed")
        db.commit()
        summary.updated = time.time()
        summary.complete = True
        return summary
