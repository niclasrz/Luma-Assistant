import contextlib
import sqlite3
from pathlib import Path

from luma.search.database import initialize_database


def index_directory(directory: Path, db_path: Path) -> int:
    """Recursively index files in the SQLite database."""
    initialize_database(db_path)

    inserted = 0

    with contextlib.closing(sqlite3.connect(db_path)) as connection, connection:
        # Include nested directories.
        for file_path in directory.rglob("*"):
            if not file_path.is_file():
                continue

            cursor = connection.execute(
                "INSERT OR IGNORE INTO files (name, path) VALUES (?, ?)",
                (file_path.name, str(file_path.resolve())),
            )

            inserted += cursor.rowcount

    return inserted