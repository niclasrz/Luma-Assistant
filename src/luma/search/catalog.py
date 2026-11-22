"""Persist approved folders and maintain a local incremental file index."""

import json
import os
import sqlite3
import time
from collections.abc import Callable
from contextlib import closing
from pathlib import Path
from unicodedata import normalize

from luma.search.database import initialize_database

EXCLUDED = {".git", ".venv", "venv", "node_modules", "__pycache__", ".cache", "appdata",
            ".pytest_cache", ".mypy_cache", ".next", "build", "dist", "library", "caches", "tmp"}
if os.name == "nt":
    ENTIRE_ROOT = Path(os.environ.get("SystemDrive", "C:") + "\\")
    SYSTEM = tuple(ENTIRE_ROOT / folder for folder in (
        "Windows", "Program Files", "Program Files (x86)", "ProgramData",
        "System Volume Information", "$Recycle.Bin",
    ))
else:
    ENTIRE_ROOT = Path("/")
    SYSTEM = (Path("/System"), Path("/Library"), Path("/usr"),
              Path("/bin"), Path("/sbin"), Path("/private"), Path("/dev"), Path("/Volumes"),
              Path("/Network"), Path("/cores"), Path("/tmp"), Path("/var"), Path("/etc"), Path("/opt"), Path("/home"))


def allowed_directory(path: Path) -> bool:
    return (path != ENTIRE_ROOT
            and not any(path == base or base in path.parents for base in SYSTEM)
            and not any(part.startswith(".") or part.casefold() in EXCLUDED or part.casefold().endswith((".app", ".framework", ".bundle", ".pkg", ".xcodeproj", ".photoslibrary"))
                        for part in path.parts))


def initialize_catalog(db_path: Path) -> None:
    initialize_database(db_path)
    with closing(sqlite3.connect(db_path)) as db, db:
        current = db.execute(
            "SELECT 1 FROM sqlite_master WHERE type='table' AND name='exclusions'"
        ).fetchone()
        if current:
            return
        db.execute("PRAGMA journal_mode=WAL")
        db.execute("BEGIN IMMEDIATE")
        columns = {row[1] for row in db.execute("PRAGMA table_info(files)")}
        if "root" not in columns:
            db.execute("ALTER TABLE files ADD COLUMN root TEXT")
        if "parent" not in columns:
            db.execute("ALTER TABLE files ADD COLUMN parent TEXT")
        db.execute("CREATE TABLE IF NOT EXISTS folders (path TEXT PRIMARY KEY)")
        db.execute("CREATE TABLE IF NOT EXISTS exclusions (path TEXT PRIMARY KEY)")
        db.execute("""CREATE TABLE IF NOT EXISTS directories (
            path TEXT PRIMARY KEY, root TEXT NOT NULL, mtime INTEGER NOT NULL)""")
        db.execute("CREATE TABLE IF NOT EXISTS catalog_settings (key TEXT PRIMARY KEY, value TEXT)")
        db.execute("CREATE INDEX IF NOT EXISTS files_root ON files(root)")
        db.execute("CREATE INDEX IF NOT EXISTS files_parent ON files(parent)")


def folders(db_path: Path) -> list[Path]:
    initialize_catalog(db_path)
    with closing(sqlite3.connect(db_path)) as db:
        return [Path(row[0]) for row in db.execute("SELECT path FROM folders ORDER BY path")]


def configured(db_path: Path) -> bool:
    initialize_catalog(db_path)
    with closing(sqlite3.connect(db_path)) as db:
        return db.execute("SELECT 1 FROM catalog_settings WHERE key='configured'").fetchone() is not None


def index_options(db_path: Path) -> tuple[str, list[Path]]:
    initialize_catalog(db_path)
    with closing(sqlite3.connect(db_path)) as db:
        mode = db.execute("SELECT value FROM catalog_settings WHERE key='mode'").fetchone()
        excluded = [Path(row[0]) for row in db.execute("SELECT path FROM exclusions ORDER BY path")]
    return (mode[0] if mode else "custom"), excluded


def custom_folders(db_path: Path) -> list[Path]:
    initialize_catalog(db_path)
    with closing(sqlite3.connect(db_path)) as db:
        saved = db.execute("SELECT value FROM catalog_settings WHERE key='custom_folders'").fetchone()
        if saved:
            return [Path(path) for path in json.loads(saved[0])]
    mode, _ = index_options(db_path)
    return folders(db_path) if mode == "custom" else []


def save_folders(
    db_path: Path, selected: list[Path], *, mode: str = "custom",
    exclusions: list[Path] | None = None, entire_root: Path = ENTIRE_ROOT,
) -> None:
    if mode not in {"recommended", "custom", "entire"}:
        raise ValueError("Unknown indexing scope")
    roots = [entire_root] if mode == "entire" else sorted({path.absolute() for path in selected})
    excluded = sorted({path.absolute() for path in exclusions or []})
    for path in roots:
        if mode != "entire" and not allowed_directory(path):
            raise ValueError(f"This folder cannot be indexed: {path}")
        if not path.is_dir() or path.resolve() != path:
            raise ValueError(f"Folder is unavailable or is a symbolic link: {path}")
    roots = [path for path in roots if not any(parent in roots for parent in path.parents)]
    custom = selected if mode == "custom" else custom_folders(db_path)
    initialize_catalog(db_path)
    with closing(sqlite3.connect(db_path, timeout=0.25)) as db, db:
        db.execute("BEGIN IMMEDIATE")
        previous = {row[0] for row in db.execute("SELECT path FROM exclusions")}
        db.execute("DELETE FROM folders")
        db.executemany("INSERT INTO folders VALUES (?)", [(str(path),) for path in roots])
        db.execute("DELETE FROM files WHERE root IS NOT NULL AND root NOT IN (SELECT path FROM folders)")
        db.execute("DELETE FROM directories WHERE root NOT IN (SELECT path FROM folders)")
        db.execute("DELETE FROM exclusions")
        db.executemany("INSERT INTO exclusions VALUES (?)", [(str(path),) for path in excluded])
        if excluded and previous != {str(path) for path in excluded}:
            db.create_function("path_key", 1, path_key, deterministic=True)
            for path in excluded:
                key = path_key(path)
                prefix = key.rstrip("/\\") + os.sep
                db.execute(
                    "DELETE FROM files WHERE root IS NOT NULL AND (path_key(path)=? OR instr(path_key(path),?)=1)",
                    (key, prefix),
                )
                db.execute("DELETE FROM directories WHERE path_key(path)=? OR instr(path_key(path),?)=1",
                           (key, prefix))
        if previous != {str(path) for path in excluded}:
            db.execute("UPDATE directories SET mtime=-1")
        db.executemany("INSERT OR REPLACE INTO catalog_settings VALUES (?, ?)",
                       [("configured", "1"), ("mode", mode),
                        ("custom_folders", json.dumps([str(path) for path in custom]))])


def path_key(path: str | Path) -> str:
    return normalize("NFC", str(path)).casefold()


def indexed_count(db_path: Path) -> int:
    with closing(sqlite3.connect(db_path)) as db:
        return db.execute("SELECT count(*) FROM files WHERE root IS NOT NULL").fetchone()[0]


def synchronize(
    db_path: Path,
    cancelled: Callable[[], bool] = lambda: False,
    progress: Callable[[str], None] = lambda message: None,
    rebuild: bool = False,
) -> list[str]:
    initialize_catalog(db_path)
    errors = []
    scanned = 0
    with closing(sqlite3.connect(db_path, timeout=5)) as db, db:
        db.execute("BEGIN IMMEDIATE")
        roots = [Path(row[0]) for row in db.execute("SELECT path FROM folders")]
        mode = db.execute("SELECT value FROM catalog_settings WHERE key='mode'").fetchone()
        entire = mode == ("entire",)
        excluded = {path_key(row[0]) for row in db.execute("SELECT path FROM exclusions")}
        known = {row[0]: row[1:] for row in db.execute("SELECT path, root, mtime FROM directories")}
        children_by_parent = {}
        for path in known:
            children_by_parent.setdefault(str(Path(path).parent), []).append(Path(path))
        last_progress = 0.0
        visited = set()
        failed = set()
        for root in roots:
            stack = [root]
            while stack:
                if cancelled():
                    db.rollback()
                    return errors
                directory = stack.pop()
                if path_key(directory) in excluded or any(path_key(parent) in excluded for parent in directory.parents):
                    continue
                if not allowed_directory(directory) and not (entire and directory == root == ENTIRE_ROOT):
                    continue
                try:
                    if directory.is_symlink() or directory.resolve() != directory:
                        continue
                    stamp = directory.stat().st_mtime_ns
                    previous = known.get(str(directory))
                    visited.add(str(directory))
                    if not rebuild and previous == (str(root), stamp):
                        stack.extend(children_by_parent.get(str(directory), []))
                        continue
                    with os.scandir(directory) as entries:
                        files, children = [], []
                        for entry in entries:
                            if cancelled():
                                db.rollback()
                                return errors
                            if entry.is_symlink():
                                continue
                            if entry.is_dir(follow_symlinks=False):
                                child = Path(entry.path)
                                if (os.name != "nt" and child.suffix.casefold() == ".app" and not entry.name.startswith(".")
                                        and path_key(child) not in excluded):
                                    files.append((entry.name, entry.path, str(root), str(directory)))
                                elif allowed_directory(child):
                                    children.append(child)
                            elif entry.is_file(follow_symlinks=False) and not entry.name.startswith("."):
                                files.append((entry.name, entry.path, str(root), str(directory)))
                    db.execute("DELETE FROM files WHERE root=? AND parent=?", (str(root), str(directory)))
                    db.executemany("INSERT INTO files(name,path,root,parent) VALUES (?,?,?,?) "
                                   "ON CONFLICT(path) DO UPDATE SET name=excluded.name,root=excluded.root,parent=excluded.parent", files)
                    db.execute("INSERT OR REPLACE INTO directories VALUES (?,?,?)",
                               (str(directory), str(root), stamp))
                    stack.extend(children)
                    scanned += len(files)
                    if time.monotonic() - last_progress > 0.1:
                        progress(f"Indexing {directory}\n{scanned:,} files scanned this run.")
                        last_progress = time.monotonic()
                except (FileNotFoundError, NotADirectoryError):
                    visited.discard(str(directory))
                except (OSError, RuntimeError) as error:
                    failed.add(directory)
                    errors.append(f"Cannot read {directory}: {error}")
        if cancelled():
            db.rollback()
            return errors
        for path in set(known) - visited:
            if cancelled():
                db.rollback()
                return errors
            directory = Path(path)
            if directory in failed or any(parent in failed for parent in directory.parents):
                continue
            db.execute("DELETE FROM directories WHERE path=?", (path,))
            db.execute("DELETE FROM files WHERE root=? AND parent=?", (known[path][0], path))
    return errors
