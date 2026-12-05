import contextlib
import os
import sqlite3
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from unicodedata import normalize

from rapidfuzz import fuzz, process

from luma.actions.files import is_openable
from luma.search.database import initialize_database
from luma.search.query import FileQuery, fold, parse_file_query, words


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
    # 0 exact name, 1 whole words, 2 word prefixes, 3 synonyms, 4 spelling, 5 file kind only.
    tier: int = 0


@dataclass(frozen=True)
class FileSearch:
    matches: tuple[FileMatch, ...]
    direct: FileMatch | None = None
    # The file name or kind the request was reduced to, for replies.
    label: str = ""


# Folded words people use interchangeably for the same personal document, in English and German.
_SYNONYMS = (
    ("cv", "lebenslauf", "resume", "curriculum vitae"),
    ("tax", "taxes", "tax return", "steuer", "steuern", "steuererklarung"),
    ("presentation", "prasentation", "slides", "folien"),
    ("invoice", "rechnung"),
    ("receipt", "quittung", "beleg"),
    ("contract", "vertrag"),
    ("introduction", "einleitung", "einfuhrung"),
    ("certificate", "zeugnis", "zertifikat"),
    ("insurance", "versicherung"),
    ("application", "bewerbung"),
    ("report", "bericht"),
    ("notes", "notizen"),
    ("letter", "brief"),
    ("payslip", "lohnabrechnung", "gehaltsabrechnung"),
)
_ALIASES: dict[str, tuple[str, ...]] = {}
for _group in _SYNONYMS:
    for _word in _group:
        _ALIASES[_word] = tuple(other for other in _group if other != _word)
_METADATA_LIMIT = 5000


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


def _stem(name: str) -> str:
    stem, dot, extension = name.rpartition(".")
    return stem if dot and stem and " " not in extension else name


def _extension(name: str) -> str:
    stem, dot, extension = name.rpartition(".")
    return fold(extension) if dot and stem and " " not in extension else ""


def _word_tier(terms: list[str], name_words: list[str]) -> int | None:
    """1 when every term is a whole word, 2 for prefixes or compounds, 3 when a synonym is needed."""
    joined = " " + " ".join(name_words) + " "
    tier = 1
    for term in terms:
        if f" {term} " in joined:
            continue
        if len(term) >= 3 and any(word.startswith(term) for word in name_words) or (
            len(term) >= 4 and any(term in word for word in name_words)
        ):
            tier = 2
            continue
        aliases = _ALIASES.get(term, ())
        if any(f" {alias} " in joined or len(alias) >= 4 and any(alias in word for word in name_words)
               for alias in aliases):
            tier = 3
            continue
        return None
    return tier


def search_files(
    filename: str, db_path: Path, score_cutoff: int = 80, *,
    stop_requested: Callable[[], bool] | None = None,
) -> FileSearch:
    """Search indexed names and read metadata only for plausible candidates.

    Tiers keep exact names ahead of whole words, word prefixes and synonyms, which stay ahead of
    spelling matches. A file opens directly only when one candidate is clearly meant.
    """
    initialize_database(db_path)
    with contextlib.closing(sqlite3.connect(db_path)) as db:
        rows = db.execute(f"SELECT name,path FROM files WHERE {_scope(db)} ORDER BY path").fetchall()

    def check_stop() -> None:
        if stop_requested is not None and stop_requested():
            raise InterruptedError("File search cancelled.")

    names = [fold(name) for name, _ in rows]
    stems = [_stem(name) for name in names]
    literal = fold(filename.strip())
    spoken = fold(filename.strip().rstrip("?!.,"))
    # A literal indexed name takes precedence over spoken punctuation and date qualifiers.
    if literal in names or (spoken in names and spoken != literal):
        query = FileQuery(filename.strip() if literal in names else filename.strip().rstrip("?!.,"))
    elif literal in stems:
        query = FileQuery(filename.strip())
    else:
        query = parse_file_query(filename)
    wanted = fold(query.name)
    explicit = query.explicit_extension
    wanted_stem = fold(_stem(query.name)) if explicit else wanted
    terms = words(_stem(query.name) if explicit else query.name)
    wanted_extension = _extension(query.name) if explicit else ""

    tiers: dict[int, tuple[int, float]] = {}
    if wanted:
        for index, (name, stem) in enumerate(zip(names, stems, strict=True)):
            if index % 4096 == 0:
                check_stop()
            if (name == wanted) if explicit else (stem == wanted or name == wanted):
                tiers[index] = (0, 100.0)
                continue
            if explicit and wanted_extension and _extension(rows[index][0]) != wanted_extension:
                continue
            # Every word, prefix or synonym tier needs each term somewhere in the name.
            if not all(term in name or any(alias in name for alias in _ALIASES.get(term, ())) for term in terms):
                continue
            name_words = words(_stem(rows[index][0]))
            if not explicit and name_words == terms:
                tiers[index] = (0, 100.0)
            elif (tier := _word_tier(terms, name_words)) is not None:
                tiers[index] = (tier, float(fuzz.WRatio(wanted_stem, stem)))
        if not any(tier <= 3 for tier, _ in tiers.values()) and len(wanted_stem) >= 4:
            choices = names if explicit else stems
            for _, score, index in process.extract_iter(
                wanted if explicit else wanted_stem, choices, scorer=fuzz.WRatio, score_cutoff=score_cutoff,
            ):
                check_stop()
                tiers.setdefault(index, (4, float(score)))
    if query.kinds and (not wanted or (query.kind_name and not tiers)):
        tiers = {index: (5, 100.0) for index, (name, _) in enumerate(rows) if _extension(name) in query.kinds}
    elif query.kinds and not query.kind_name:
        # `my tax document`: keep files of that kind unless that would leave nothing.
        kept = {index: value for index, value in tiers.items() if _extension(rows[index][0]) in query.kinds}
        tiers = kept or tiers

    ranked = sorted(tiers.items(), key=lambda item: (item[1][0], -item[1][1], rows[item[0]][1]))
    if query.order is None:
        ranked = ranked[:_METADATA_LIMIT]
    matches = []
    for count, (index, (tier, score)) in enumerate(ranked):
        if count % 256 == 0:
            check_stop()
        path = Path(rows[index][1])
        metadata = _metadata(path)
        if metadata is None:
            continue
        modified, created = metadata
        if query.day is not None and modified.date() != query.day:
            continue
        matches.append(FileMatch(path, modified, score, tier == 0, created, tier))

    # Exact names win, then whole words and prefixes together, then synonyms, then file kinds.
    # Spelling matches never compete with these; they open only when one is clearly closest.
    groups = ({0}, {1, 2}, {3}, {5})
    pool = next(([match for match in matches if match.tier in group] for group in groups
                 if any(match.tier in group for match in matches)), [])
    direct = None
    if query.order is not None:
        dated = sorted(pool, key=lambda match: match.modified, reverse=query.order == "newest")
        if dated and (len(dated) == 1 or dated[0].modified != dated[1].modified):
            direct = dated[0]
        chosen = {id(match) for match in dated}
        matches = dated + [match for match in matches if id(match) not in chosen]
    elif len(pool) == 1 and (not explicit or pool[0].tier == 0):
        direct = pool[0]
    elif not pool and not explicit and matches and matches[0].score >= 90 and (
        len(matches) == 1 or matches[1].score < matches[0].score - 8
    ):
        # A clear spelling match, such as `Introdution to Economics`.
        direct = matches[0]
    named = query.name and not (query.kind_name and matches and matches[0].tier == 5)
    label = query.name if named else ", ".join(sorted(query.kinds)).upper()
    return FileSearch(tuple(matches), direct, label or filename.strip())


def describe_opened(path: Path) -> str:
    # Names created by Finder are often decomposed; replies use the composed form.
    return normalize("NFC", f"Opened {path.name} from {describe_location(path)}.")


def describe_location(path: Path) -> str:
    """Short folder description for replies, such as `~/Documents/Taxes`."""
    return short_path(path.parent)


def short_path(folder: Path) -> str:
    try:
        relative = folder.relative_to(Path.home())
    except ValueError:
        return str(folder)
    return str(Path("~", relative)) if relative.parts else "~"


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
        count = len(self.paths)
        about = f" match “{self.search.label}”" if self.search.label else " match"
        lines = [f"{count} files{about}. Choose a more specific file name:" if count != 1
                 else f"1 file{about}. Choose a more specific file name:"]
        lines += [str(path) for path in self.paths[:10]]
        if count > 10:
            lines.append(f"…and {count - 10:,} more.")
        return "\n".join(lines)
