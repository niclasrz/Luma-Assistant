import os
import sqlite3
from pathlib import Path

from luma.search.database import initialize_database
from luma.search.matcher import find_exact_file, find_file, find_fuzzy_file


def _setup_index(tmp_path, name: str) -> tuple[Path, Path]:
    """Create a fresh index in tmp_path containing a single entry.

    Returns (db_path, stored_path).
    """
    db_path = tmp_path / "luma.db"
    initialize_database(db_path)

    stored_path = tmp_path / name
    stored_path.touch()

    with sqlite3.connect(db_path) as conn:
        conn.execute(
            "INSERT INTO files (name, path) VALUES (?, ?)",
            (name, str(stored_path)),
        )

    return db_path, stored_path


def test_find_exact_file_returns_path(tmp_path):
    db_path, stored_path = _setup_index(tmp_path, "Laser.pdf")

    result = find_exact_file("Laser.pdf", db_path)

    assert result == stored_path
    assert isinstance(result, Path)


def test_find_exact_file_is_case_insensitive(tmp_path):
    db_path, stored_path = _setup_index(tmp_path, "Laser.pdf")

    result = find_exact_file("laser.pdf", db_path)

    assert result == stored_path


def test_find_exact_file_returns_none_for_missing(tmp_path):
    db_path, _ = _setup_index(tmp_path, "Laser.pdf")

    result = find_exact_file("Missing.pdf", db_path)

    assert result is None



def test_find_fuzzy_file_finds_typo(tmp_path):
    db_path, stored_path = _setup_index(tmp_path, "Laser.pdf")

    result = find_fuzzy_file("Lasr.pdf", db_path)

    assert result == stored_path
    assert isinstance(result, Path)


def test_find_fuzzy_file_is_case_insensitive(tmp_path):
    db_path, stored_path = _setup_index(tmp_path, "Laser.pdf")

    result = find_fuzzy_file("LASR.PDF", db_path)

    assert result == stored_path


def test_find_fuzzy_file_returns_none_for_unrelated(tmp_path):
    db_path, _ = _setup_index(tmp_path, "Laser.pdf")

    result = find_fuzzy_file("VoelligAnders.pdf", db_path)

    assert result is None


def test_find_fuzzy_file_respects_high_score_cutoff(tmp_path):
    db_path, _ = _setup_index(tmp_path, "Laser.pdf")

    result = find_fuzzy_file("Lasr.pdf", db_path, score_cutoff=99)

    assert result is None
    
def test_find_file_exact_match(tmp_path):
    db_path, stored_path = _setup_index(tmp_path, "Laser.pdf")

    result = find_file("Laser.pdf", db_path)

    assert result == stored_path
    assert isinstance(result, Path)
    
def test_find_file_uses_fuzzy_fallback(tmp_path):
    db_path, stored_path = _setup_index(tmp_path, "Laser.pdf")

    result = find_file("Lasr.pdf", db_path)

    assert result == stored_path


def test_find_file_returns_none_when_no_match(tmp_path):
    db_path, _ = _setup_index(tmp_path, "Laser.pdf")

    result = find_file("CompletelyWrong.xyz", db_path)

    assert result is None

def test_date_search_preserves_exact_filename_and_uses_modified_time(tmp_path):
    import os
    from datetime import datetime, timedelta

    from luma.search.matcher import search_files

    db, recent = _setup_index(tmp_path, "Laser 02.pdf")
    older_folder = tmp_path / "archive"
    older_folder.mkdir()
    older = older_folder / recent.name
    older.touch()
    yesterday = (datetime.now() - timedelta(days=1)).timestamp()
    os.utime(older, (yesterday, yesterday))
    with sqlite3.connect(db) as connection:
        connection.execute("INSERT INTO files(name,path) VALUES (?,?)", (older.name, str(older)))

    assert search_files(recent.name, db).direct is None
    for query, expected in (
        ("the newest Laser 02.pdf", recent),
        ("oldest Laser 02.pdf", older),
        ("the Laser 02 file from yesterday", older),
    ):
        match = search_files(query, db).direct
        assert match is not None
        assert match.path == expected


def test_unique_exact_wins_and_retains_alternatives(tmp_path):
    from luma.search.matcher import search_files

    db, exact = _setup_index(tmp_path, "Laser.pdf")
    similar = tmp_path / "Laser 2.pdf"
    similar.touch()
    with sqlite3.connect(db) as connection:
        connection.execute("INSERT INTO files(name,path) VALUES (?,?)", (similar.name, str(similar)))
    search = search_files("Laser.pdf", db)
    assert search.direct is not None
    assert search.direct.path == exact
    assert [match.path for match in search.matches] == [exact, similar]


def test_missing_or_inaccessible_exact_never_auto_opens_a_near_match(tmp_path, monkeypatch):
    from luma.search import matcher

    db, exact = _setup_index(tmp_path, "Laser.pdf")
    similar = tmp_path / "Laser 2.pdf"
    similar.touch()
    with sqlite3.connect(db) as connection:
        connection.execute("INSERT INTO files(name,path) VALUES (?,?)", (similar.name, str(similar)))
    monkeypatch.setattr(matcher.os, "access", lambda path, mode: path != exact)
    search = matcher.search_files("Laser.pdf", db)
    assert search.direct is None
    assert [match.path for match in search.matches] == [similar]
    exact.unlink()
    assert matcher.search_files("Laser.pdf", db).direct is None


def test_literal_filename_takes_precedence_over_spoken_punctuation(tmp_path):
    from luma.search.matcher import search_files

    db, path = _setup_index(tmp_path, "Laser 02.pdf")
    match = search_files("Laser 02.pdf.", db).direct
    assert match is not None
    assert match.path == path
    if os.name == "nt":
        return  # Windows does not support a distinct filename ending with a period.

    literal = tmp_path / "Laser 02.pdf."
    literal.touch()
    with sqlite3.connect(db) as connection:
        connection.execute("INSERT INTO files(name,path) VALUES (?,?)", (literal.name, str(literal)))
    match = search_files("Laser 02.pdf.", db).direct
    assert match is not None
    assert match.path == literal
