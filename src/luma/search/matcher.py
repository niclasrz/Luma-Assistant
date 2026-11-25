import contextlib
import os
import re
import sqlite3
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, date, datetime, timedelta
from pathlib import Path
from unicodedata import normalize

from rapidfuzz import fuzz, process

from luma.actions.files import is_openable
from luma.search.database import initialize_database


def find_exact_file(filename: str, db_path: Path) -> Path | None:
    """Find an exact filename in the index."""

    with contextlib.closing(sqlite3.connect(db_path)) as conn:
        cursor = conn.cursor()

        # SQLite NOCASE handles case-insensitive matching.
        cursor.execute(
            "SELECT path FROM files WHERE name = ? COLLATE NOCASE LIMIT 1",
            (filename,),
        )

        row = cursor.fetchone()
    # Return None if no indexed record matches.
    if row is None:
        return None

    return Path(row[0])


def find_fuzzy_file(
    filename: str,
    db_path: Path,
    score_cutoff: int = 80,
) -> Path | None:
    """Find the closest matching filename in the index."""

    with contextlib.closing(sqlite3.connect(db_path)) as conn:
        cursor = conn.cursor()

        # Load candidates to allow matching minor misspellings.
        cursor.execute("SELECT name, path FROM files")
        rows = cursor.fetchall()

    if not rows:
        return None

    names = [row[0] for row in rows]

    # RapidFuzz selects the closest name above the minimum score.
    match = process.extractOne(
        filename,
        names,
        scorer=fuzz.WRatio,
        processor=str.lower,
        score_cutoff=score_cutoff,
    )

    if match is None:
        return None

    # match[2] is the matching row's index.
    best_index = match[2]

    return Path(rows[best_index][1])


@dataclass(frozen=True)
class FileMatch:
    path: Path
    modified: datetime
    score: float
    exact: bool
    created: datetime | None = None


@dataclass(frozen=True)
class FileSearch:
    matches: tuple[FileMatch, ...]
    direct: FileMatch | None = None


def _key(name: str) -> str:
    return normalize("NFC", name).casefold()


def _scope(db: sqlite3.Connection) -> str:
    managed = db.execute("SELECT 1 FROM sqlite_master WHERE name='catalog_settings'").fetchone()
    return "root IN (SELECT path FROM folders)" if managed else "1"


def _metadata(path: Path) -> tuple[datetime, datetime | None] | None:
    try:
        access = os.R_OK | os.X_OK if path.is_dir() else os.R_OK
        if not is_openable(path) or path.resolve() != path.absolute() or not os.access(path, access):
            return None
        stats = path.stat()
        birth = getattr(stats, "st_birthtime", None)
        created = datetime.fromtimestamp(birth, UTC).astimezone() if birth and birth > 0 else None
        return datetime.fromtimestamp(stats.st_mtime, UTC).astimezone(), created
    except (OSError, RuntimeError, ValueError, OverflowError):
        return None


def can_open_indexed(path: Path, db_path: Path) -> bool:
    with contextlib.closing(sqlite3.connect(db_path)) as db:
        indexed = db.execute(f"SELECT 1 FROM files WHERE path=? AND {_scope(db)}", (str(path),)).fetchone()
    return indexed is not None and _metadata(path) is not None


def search_files(
    filename: str, db_path: Path, score_cutoff: int = 80, *,
    stop_requested: Callable[[], bool] | None = None,
) -> FileSearch:
    """Search indexed names and read metadata only for matching candidates."""
    initialize_database(db_path)
    with contextlib.closing(sqlite3.connect(db_path)) as db:
        rows = db.execute(f"SELECT name,path FROM files WHERE {_scope(db)} ORDER BY path").fetchall()

    names = [_key(name) for name, _ in rows]
    query = _key(filename)
    day = None
    newest = None
    by_stem = False

    # A literal indexed name takes precedence over spoken punctuation and date qualifiers.
    spoken = filename.rstrip("?!.,")
    if query not in names and _key(spoken) in names:
        query = _key(spoken)
    if query not in names:
        order = re.fullmatch(r"(?:the )?(newest|latest|oldest) (.+)", spoken, re.IGNORECASE)
        relative = re.fullmatch(r"(?:the )?(.+?)(?: file)? from (today|yesterday)", spoken, re.IGNORECASE)
        if order:
            newest = order[1].casefold() != "oldest"
            query = _key(order[2])
        elif relative:
            day = date.today() - timedelta(days=relative[2].casefold() == "yesterday")
            query = _key(relative[1])
        by_stem = (order is not None or relative is not None) and not Path(query).suffix

    matches = []
    for _, score, index in process.extract_iter(query, names, scorer=fuzz.WRatio, score_cutoff=score_cutoff):
        if stop_requested is not None and stop_requested():
            raise InterruptedError("File search cancelled.")
        name, raw_path = rows[index]
        path = Path(raw_path)
        metadata = _metadata(path)
        if metadata is None:
            continue
        modified, created = metadata
        if day is not None and modified.date() != day:
            continue
        exact = names[index] == query or (by_stem and _key(Path(name).stem) == query)
        matches.append(FileMatch(path, modified, score, exact, created))

    matches.sort(key=lambda match: (not match.exact, -match.score, str(match.path)))
    exact_matches = [match for match in matches if match.exact]
    direct = None
    if newest is not None:
        matches.sort(key=lambda match: match.modified, reverse=newest)
        dated_exact = [match for match in matches if match.exact]
        if dated_exact and (len(dated_exact) == 1 or dated_exact[0].modified != dated_exact[1].modified):
            direct = dated_exact[0]
    elif len(exact_matches) == 1:
        direct = exact_matches[0]
    return FileSearch(tuple(matches), direct)


def find_file(filename: str, db_path: Path, score_cutoff: int = 80) -> Path | None:
    """Keep the existing exact-first path API for library callers."""
    search = search_files(filename, db_path, score_cutoff)
    if search.direct:
        return search.direct.path
    if not search.matches:
        return None
    exact = [match for match in search.matches if match.exact]
    candidates = exact or [match for match in search.matches
                           if match.score >= search.matches[0].score - 5]
    if len(candidates) > 1:
        raise AmbiguousFiles(FileSearch(tuple(candidates)))
    return candidates[0].path if candidates else None


class AmbiguousFiles(Exception):
    def __init__(self, search: FileSearch):
        super().__init__("Choose the file to open.")
        self.search = search
        self.paths = [match.path for match in search.matches]

    def describe_choices(self) -> str:
        choices = "\n".join(str(path) for path in self.paths[:10])
        return f"Choose a more specific file name:\n{choices}"
