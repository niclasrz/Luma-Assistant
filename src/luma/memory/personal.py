"""Explicitly saved notes for local chat, stored separately from history."""

import sqlite3
from contextlib import closing
from dataclasses import dataclass
from pathlib import Path

from luma.paths import data_directory

MAX_NOTES = 50
MAX_NOTE_LENGTH = 200


@dataclass(frozen=True, slots=True)
class SavedNote:
    id: int
    text: str


class PersonalMemory:
    def __init__(self, path: Path | None = None) -> None:
        self.path = path if path is not None else data_directory() / "memory.sqlite3"
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with closing(self._connect()) as conn, conn:
            conn.executescript("""
                CREATE TABLE IF NOT EXISTS preferences (
                    id INTEGER PRIMARY KEY CHECK (id = 1),
                    enabled INTEGER NOT NULL CHECK (enabled IN (0, 1))
                );
                CREATE TABLE IF NOT EXISTS notes (
                    id INTEGER PRIMARY KEY,
                    text TEXT NOT NULL
                );
            """)

    def _connect(self) -> sqlite3.Connection:
        conn = sqlite3.connect(self.path, timeout=3)
        conn.execute("PRAGMA secure_delete=ON")
        return conn

    def is_enabled(self) -> bool:
        with closing(self._connect()) as conn:
            return conn.execute("SELECT 1 FROM preferences WHERE id=1 AND enabled=1").fetchone() is not None

    def set_enabled(self, enabled: bool) -> None:
        with closing(self._connect()) as conn, conn:
            conn.execute("INSERT OR REPLACE INTO preferences VALUES (1, ?)", (int(enabled),))

    def notes(self) -> list[SavedNote]:
        with closing(self._connect()) as conn:
            return [SavedNote(*row) for row in conn.execute("SELECT id,text FROM notes ORDER BY id DESC")]

    def local_context(self) -> tuple[str, ...]:
        with closing(self._connect()) as conn:
            rows = conn.execute("""
                SELECT text FROM notes WHERE EXISTS (
                    SELECT 1 FROM preferences WHERE id=1 AND enabled=1
                ) ORDER BY id DESC LIMIT 5
            """)
            return tuple(text for (text,) in rows)

    def save(self, text: str, note_id: int | None = None) -> None:
        text = text.strip()
        if not text or len(text) > MAX_NOTE_LENGTH or "\x00" in text:
            raise ValueError(f"Enter a note of 1 to {MAX_NOTE_LENGTH} characters.")
        with closing(self._connect()) as conn, conn:
            conn.execute("BEGIN IMMEDIATE")
            if note_id is None:
                count, = conn.execute("SELECT count(*) FROM notes").fetchone()
                if count >= MAX_NOTES:
                    raise ValueError(f"Delete a note before adding more than {MAX_NOTES}.")
                conn.execute("INSERT INTO notes(text) VALUES (?)", (text,))
            elif conn.execute("UPDATE notes SET text=? WHERE id=?", (text, note_id)).rowcount != 1:
                raise ValueError("This note has been deleted.")

    def delete(self, note_id: int | None = None) -> None:
        with closing(self._connect()) as conn, conn:
            if note_id is None:
                conn.execute("DELETE FROM notes")
            else:
                conn.execute("DELETE FROM notes WHERE id=?", (note_id,))
