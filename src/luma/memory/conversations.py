"""Local per-user conversation history; no cloud synchronization."""

from __future__ import annotations

import sqlite3
import uuid
from collections.abc import Callable
from contextlib import closing
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from pathlib import Path

from luma.knowledge import Citation, trusted_source_url
from luma.paths import data_directory

MAX_MESSAGE_LENGTH = 20_000
RETENTION_DAYS = (0, 30, 90, 365)


def _validate_content(content: str) -> None:
    if not content.strip() or len(content) > MAX_MESSAGE_LENGTH:
        raise ValueError(f"Message must contain between 1 and {MAX_MESSAGE_LENGTH:,} characters.")


@dataclass(frozen=True, slots=True)
class Conversation:
    id: str
    title: str
    created_at: str
    updated_at: str


@dataclass(frozen=True, slots=True)
class Message:
    id: int
    conversation_id: str
    role: str
    content: str
    created_at: str
    citation: Citation | None = None


class ConversationStore:
    """Each operation owns its SQLite connection for thread-safe access."""

    def __init__(self, path: Path | None = None) -> None:
        self.path = Path(path) if path is not None else data_directory() / "conversations.sqlite3"
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self._initialize()

    def _connect(self) -> sqlite3.Connection:
        conn = sqlite3.connect(self.path, timeout=10)
        conn.execute("PRAGMA foreign_keys=ON")
        conn.execute("PRAGMA secure_delete=ON")
        return conn

    def _initialize(self) -> None:
        with closing(self._connect()) as conn, conn:
            conn.executescript("""
                CREATE TABLE IF NOT EXISTS conversations (
                    id TEXT PRIMARY KEY,
                    title TEXT NOT NULL,
                    created_at TEXT NOT NULL,
                    updated_at TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS messages (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    conversation_id TEXT NOT NULL REFERENCES conversations(id) ON DELETE CASCADE,
                    role TEXT NOT NULL CHECK (role IN ('user', 'assistant')),
                    content TEXT NOT NULL,
                    created_at TEXT NOT NULL
                );
                CREATE INDEX IF NOT EXISTS idx_messages_conversation
                    ON messages(conversation_id, id);
                CREATE TABLE IF NOT EXISTS message_citations (
                    message_id INTEGER PRIMARY KEY REFERENCES messages(id) ON DELETE CASCADE,
                    title TEXT NOT NULL,
                    url TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS history_preferences (
                    id INTEGER PRIMARY KEY CHECK (id = 1),
                    retention_days INTEGER NOT NULL
                );
            """)

    def create(self, title: str = "New conversation", *, first_message: str | None = None) -> Conversation:
        if first_message is not None:
            _validate_content(first_message)
        now = datetime.now(UTC).isoformat()
        conversation = Conversation(uuid.uuid4().hex, title[:120] or "New conversation", now, now)
        with closing(self._connect()) as conn, conn:
            conn.execute(
                "INSERT INTO conversations (id,title,created_at,updated_at) VALUES (?,?,?,?)",
                (conversation.id, conversation.title, now, now),
            )
            if first_message is not None:
                conn.execute(
                    "INSERT INTO messages(conversation_id,role,content,created_at) VALUES (?,?,?,?)",
                    (conversation.id, "user", first_message, now),
                )
        return conversation

    def list_conversations(self, query: str = "") -> list[Conversation]:
        term = query.strip().casefold()
        condition = ""
        parameters = ()
        if term:
            condition = """
                WHERE instr(casefold(c.title), ?) > 0 OR EXISTS (
                    SELECT 1 FROM messages m
                    WHERE m.conversation_id=c.id AND instr(casefold(m.content), ?) > 0
                )
            """
            parameters = (term, term)
        with closing(self._connect()) as conn:
            if term:
                conn.create_function("casefold", 1, str.casefold, deterministic=True)
            rows = conn.execute(
                "SELECT id,title,created_at,updated_at FROM conversations c "
                + condition + "ORDER BY updated_at DESC, rowid DESC",
                parameters,
            ).fetchall()
        return [Conversation(*row) for row in rows]

    def write_transcript(self, conversation_id: str, write: Callable[[str], None]) -> None:
        """Export the full conversation from one consistent read transaction."""
        with closing(self._connect()) as conn, conn:
            conn.execute("BEGIN")
            row = conn.execute("SELECT title FROM conversations WHERE id=?", (conversation_id,)).fetchone()
            if row is None:
                raise ValueError("Conversation no longer exists.")
            write(row[0] + "\n\n")
            messages = conn.execute(
                "SELECT m.role,m.content,c.title,c.url FROM messages m "
                "LEFT JOIN message_citations c ON m.id=c.message_id WHERE m.conversation_id=? ORDER BY m.id",
                (conversation_id,),
            )
            for role, content, title, url in messages:
                author = "You" if role == "user" else "Luma"
                write(f"{author}: {content}\n")
                if url is not None and trusted_source_url(url):
                    write(f"Source: {title}\n{url}\n")
                write("\n")

    def append(
        self, conversation_id: str, role: str, content: str, *, citation: Citation | None = None,
    ) -> Message:
        if role not in {"user", "assistant"}:
            raise ValueError("Unsupported conversation role.")
        _validate_content(content)
        if citation is not None and (role != "assistant" or not trusted_source_url(citation.url)):
            raise ValueError("Unsupported conversation citation.")
        now = datetime.now(UTC).isoformat()
        with closing(self._connect()) as conn, conn:
            cursor = conn.execute(
                "INSERT INTO messages(conversation_id,role,content,created_at) VALUES (?,?,?,?)",
                (conversation_id, role, content, now),
            )
            conn.execute(
                "UPDATE conversations SET updated_at=? WHERE id=?",
                (now, conversation_id),
            )
            message_id = cursor.lastrowid
            if message_id is None:
                raise RuntimeError("Could not save message.")
            if citation is not None:
                conn.execute(
                    "INSERT INTO message_citations(message_id, title, url) VALUES (?,?,?)",
                    (message_id, citation.title, citation.url),
                )
        return Message(message_id, conversation_id, role, content, now, citation)

    def messages(self, conversation_id: str, limit: int = 40) -> list[Message]:
        if not 1 <= limit <= 500:
            raise ValueError("History limit must be between 1 and 500.")
        with closing(self._connect()) as conn:
            rows = conn.execute(
                "SELECT m.id,m.conversation_id,m.role,m.content,m.created_at,c.title,c.url FROM "
                "(SELECT id,conversation_id,role,content,created_at FROM messages "
                "WHERE conversation_id=? ORDER BY id DESC LIMIT ?) m "
                "LEFT JOIN message_citations c ON m.id=c.message_id ORDER BY m.id ASC",
                (conversation_id, limit),
            ).fetchall()
        return [
            Message(
                identifier, conversation_id, role, content, created_at,
                Citation(title, url) if url is not None and trusted_source_url(url) else None,
            )
            for identifier, conversation_id, role, content, created_at, title, url in rows
        ]

    def delete(self, conversation_id: str) -> bool:
        with closing(self._connect()) as conn, conn:
            cursor = conn.execute("DELETE FROM conversations WHERE id=?", (conversation_id,))
            return cursor.rowcount > 0

    def clear_all(self) -> None:
        with closing(self._connect()) as conn, conn:
            conn.execute("DELETE FROM conversations")

    def retention_days(self) -> int:
        with closing(self._connect()) as conn:
            row = conn.execute("SELECT retention_days FROM history_preferences WHERE id=1").fetchone()
            return row[0] if row and row[0] in RETENTION_DAYS else 0

    def set_retention(self, days: int) -> int:
        if days not in RETENTION_DAYS:
            raise ValueError("Choose a supported retention period.")
        with closing(self._connect()) as conn, conn:
            conn.execute("INSERT OR REPLACE INTO history_preferences VALUES (1, ?)", (days,))
            return self._prune(conn, days)

    def prune_expired(self) -> int:
        with closing(self._connect()) as conn, conn:
            conn.execute("BEGIN IMMEDIATE")
            row = conn.execute("SELECT retention_days FROM history_preferences WHERE id=1").fetchone()
            return self._prune(conn, row[0]) if row and row[0] in RETENTION_DAYS else 0

    @staticmethod
    def _prune(conn: sqlite3.Connection, days: int) -> int:
        if days == 0:
            return 0
        cutoff = (datetime.now(UTC) - timedelta(days=days)).isoformat()
        return conn.execute("DELETE FROM conversations WHERE updated_at < ?", (cutoff,)).rowcount
