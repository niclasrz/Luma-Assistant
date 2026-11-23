"""Local per-user conversation history; no cloud synchronization."""

from __future__ import annotations

import sqlite3
import uuid
from contextlib import closing
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path

from luma.paths import data_directory

MAX_MESSAGE_LENGTH = 20_000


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


class ConversationStore:
    """Each operation owns its SQLite connection for thread-safe access."""

    def __init__(self, path: Path | None = None) -> None:
        self.path = Path(path) if path is not None else data_directory() / "conversations.sqlite3"
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self._initialize()

    def _connect(self) -> sqlite3.Connection:
        conn = sqlite3.connect(self.path, timeout=10)
        conn.execute("PRAGMA foreign_keys=ON")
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

    def list_conversations(self) -> list[Conversation]:
        with closing(self._connect()) as conn:
            rows = conn.execute(
                "SELECT id,title,created_at,updated_at FROM conversations "
                "ORDER BY updated_at DESC, rowid DESC"
            ).fetchall()
        return [Conversation(*row) for row in rows]

    def append(self, conversation_id: str, role: str, content: str) -> Message:
        if role not in {"user", "assistant"}:
            raise ValueError("Unsupported conversation role.")
        _validate_content(content)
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
        return Message(message_id, conversation_id, role, content, now)

    def messages(self, conversation_id: str, limit: int = 40) -> list[Message]:
        if not 1 <= limit <= 500:
            raise ValueError("History limit must be between 1 and 500.")
        with closing(self._connect()) as conn:
            rows = conn.execute(
                "SELECT id,conversation_id,role,content,created_at FROM "
                "(SELECT id,conversation_id,role,content,created_at FROM messages "
                "WHERE conversation_id=? ORDER BY id DESC LIMIT ?) "
                "ORDER BY id ASC",
                (conversation_id, limit),
            ).fetchall()
        return [Message(*row) for row in rows]

    def delete(self, conversation_id: str) -> bool:
        with closing(self._connect()) as conn, conn:
            cursor = conn.execute("DELETE FROM conversations WHERE id=?", (conversation_id,))
            return cursor.rowcount > 0

    def clear_all(self) -> None:
        with closing(self._connect()) as conn, conn:
            conn.execute("DELETE FROM conversations")
