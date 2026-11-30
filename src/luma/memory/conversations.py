"""Local per-user conversation history; no cloud synchronization."""

from __future__ import annotations

import json
import re
import sqlite3
import uuid
from collections.abc import Callable, Iterator
from contextlib import closing
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import BinaryIO

from luma.knowledge import Citation, retrieved_source_url, trusted_source_url
from luma.paths import data_directory

MAX_MESSAGE_LENGTH = 20_000
RETENTION_DAYS = (0, 30, 90, 365)
MAX_ARCHIVE_BYTES = 32_000_000
_MAX_ARCHIVE_LINE = 256_000
_ARCHIVE_FORMAT = "luma-assistant/history/1"
MAX_SOURCES = 8


def _validate_content(content: str) -> None:
    if not content.strip() or len(content) > MAX_MESSAGE_LENGTH:
        raise ValueError(f"Message must contain between 1 and {MAX_MESSAGE_LENGTH:,} characters.")


def _check_archive_cancel(stop_requested: Callable[[], bool] | None) -> None:
    if stop_requested is not None and stop_requested():
        raise InterruptedError("Conversation archive cancelled.")


def _read_archive(stream: BinaryIO, stop_requested: Callable[[], bool] | None) -> Iterator[object]:
    total = 0
    while line := stream.readline(_MAX_ARCHIVE_LINE + 1):
        _check_archive_cancel(stop_requested)
        total += len(line)
        if total > MAX_ARCHIVE_BYTES or len(line) > _MAX_ARCHIVE_LINE:
            raise ValueError("The conversation backup exceeds the supported size.")
        try:
            record = json.loads(line)
        except (ValueError, RecursionError) as error:
            raise ValueError("The conversation backup contains an invalid record.") from error
        yield record


def _archive_date(value: str) -> str:
    if len(value) > 40:
        raise ValueError("The backup has an invalid timestamp.")
    dt = datetime.fromisoformat(value)
    if dt.tzinfo is None:
        raise ValueError("The backup has a timestamp without a time zone.")
    try:
        return dt.astimezone(UTC).isoformat()
    except OverflowError as error:
        raise ValueError("The backup has a timestamp outside the supported range.") from error


def _restore_citation(value: object, role: str) -> Citation | None:
    match value:
        case None:
            return None
        case [str(title), str(url)] if (
            role == "assistant" and 0 < len(title) <= 240 and len(url) <= 2048 and trusted_source_url(url)
        ):
            return Citation(title, url)
    raise ValueError("The backup has an unsupported citation.")


def _web_source(value: object) -> Citation:
    """Validate a web source from storage or a backup."""
    match value:
        case [str(title), str(url), str(site), str(published), str(retrieved), bool(read)] if (
            0 < len(title) <= 240 and len(site) <= 120 and len(published) <= 10 and 0 < len(retrieved) <= 40
            and retrieved_source_url(url)
        ):
            if published:
                datetime.fromisoformat(published)
            if datetime.fromisoformat(retrieved).tzinfo is None:
                raise ValueError("A web source has a retrieval time without a time zone.")
            return Citation(title, url, site, published, retrieved, read)
    raise ValueError("Unsupported web source.")


def _source_fields(source: Citation) -> tuple[str, str, str, str, str, bool]:
    return source.title, source.url, source.site, source.published, source.retrieved, source.read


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
    sources: tuple[Citation, ...] = ()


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
                CREATE TABLE IF NOT EXISTS message_sources (
                    message_id INTEGER NOT NULL REFERENCES messages(id) ON DELETE CASCADE,
                    position INTEGER NOT NULL,
                    title TEXT NOT NULL,
                    url TEXT NOT NULL,
                    site TEXT NOT NULL,
                    published TEXT NOT NULL,
                    retrieved TEXT NOT NULL,
                    read INTEGER NOT NULL,
                    PRIMARY KEY (message_id, position)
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
                "SELECT m.id,m.role,m.content,c.title,c.url FROM messages m "
                "LEFT JOIN message_citations c ON m.id=c.message_id WHERE m.conversation_id=? ORDER BY m.id",
                (conversation_id,),
            )
            for identifier, role, content, title, url in messages.fetchall():
                author = "You" if role == "user" else "Luma"
                write(f"{author}: {content}\n")
                if url is not None and trusted_source_url(url):
                    write(f"Source: {title}\n{url}\n")
                for position, source in enumerate(self._sources(conn, identifier), 1):
                    published = f", published {source.published}" if source.published else ""
                    write(f"[{position}] {source.title} ({source.site}{published}, retrieved {source.retrieved})\n{source.url}\n")
                write("\n")

    @staticmethod
    def _sources(conn: sqlite3.Connection, message_id: int) -> tuple[Citation, ...]:
        rows = conn.execute(
            "SELECT title,url,site,published,retrieved,read FROM message_sources WHERE message_id=? ORDER BY position",
            (message_id,),
        )
        sources = []
        for title, url, site, published, retrieved, read in rows:
            try:
                sources.append(_web_source([title, url, site, published, retrieved, bool(read)]))
            except ValueError:
                continue
        return tuple(sources)

    @staticmethod
    def _insert_sources(conn: sqlite3.Connection, message_id: int, sources: tuple[Citation, ...]) -> None:
        conn.executemany(
            "INSERT INTO message_sources(message_id,position,title,url,site,published,retrieved,read) "
            "VALUES (?,?,?,?,?,?,?,?)",
            [(message_id, position, *_source_fields(source)) for position, source in enumerate(sources)],
        )

    def append(
        self, conversation_id: str, role: str, content: str, *, citation: Citation | None = None,
        sources: tuple[Citation, ...] = (),
    ) -> Message:
        if role not in {"user", "assistant"}:
            raise ValueError("Unsupported conversation role.")
        _validate_content(content)
        if citation is not None and (role != "assistant" or not trusted_source_url(citation.url)):
            raise ValueError("Unsupported conversation citation.")
        if sources and (role != "assistant" or len(sources) > MAX_SOURCES):
            raise ValueError("Unsupported web sources.")
        sources = tuple(_web_source(list(_source_fields(source))) for source in sources)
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
            self._insert_sources(conn, message_id, sources)
        return Message(message_id, conversation_id, role, content, now, citation, sources)

    def write_archive(
        self, write: Callable[[bytes], int | None], stop_requested: Callable[[], bool] | None = None,
    ) -> int:
        """Write a versioned, consistent snapshot without loading the full history."""
        total = 0

        def write_line(record: object) -> None:
            nonlocal total
            _check_archive_cancel(stop_requested)
            line = (json.dumps(record, separators=(",", ":")) + "\n").encode("ascii")
            total += len(line)
            if total > MAX_ARCHIVE_BYTES or len(line) > _MAX_ARCHIVE_LINE:
                raise ValueError("History exceeds the 32 MB backup limit. Export individual conversations instead.")
            written = write(line)
            if written is not None and written != len(line):
                raise OSError("Could not write the complete conversation backup.")

        write_line(_ARCHIVE_FORMAT)
        count = 0
        with closing(self._connect()) as conn, conn:
            conn.execute("BEGIN")
            for conversation in conn.execute("SELECT id,title,created_at,updated_at FROM conversations ORDER BY rowid"):
                write_line(("conversation", *conversation))
                count += 1
                for identifier, role, content, created, title, url in conn.execute(
                    "SELECT m.id,m.role,m.content,m.created_at,c.title,c.url FROM messages m "
                    "LEFT JOIN message_citations c ON m.id=c.message_id WHERE m.conversation_id=? ORDER BY m.id",
                    (conversation[0],),
                ).fetchall():
                    source = (title, url) if url and trusted_source_url(url) else None
                    record: tuple[object, ...] = ("message", role, content, created, source)
                    # Web sources are an optional sixth field, so earlier backups stay valid.
                    if sources := self._sources(conn, identifier):
                        record += ([_source_fields(item) for item in sources],)
                    write_line(record)
        write_line(("end", count))
        return count

    def restore_archive(
        self, backup: Path, stop_requested: Callable[[], bool] | None = None,
    ) -> tuple[int, int]:
        """Add archived conversations atomically and skip IDs already present on this device."""
        if backup.is_symlink() or not backup.is_file():
            raise ValueError("Choose a conversation backup file.")
        if backup.stat().st_size > MAX_ARCHIVE_BYTES:
            raise ValueError("Choose a conversation backup up to 32 MB.")
        with backup.open("rb") as stream, closing(self._connect()) as conn, conn:
            records = _read_archive(stream, stop_requested)
            if next(records, None) != _ARCHIVE_FORMAT:
                raise ValueError("Choose a Luma conversation backup in a supported format.")
            conn.execute("BEGIN IMMEDIATE")
            seen: set[str] = set()
            current: str | None = None
            added = skipped = 0
            restoring = False
            for record in records:
                match record:
                    case ["end", int(count)] if count == len(seen):
                        break
                    case ["conversation", str(identifier), str(title), str(created), str(updated)]:
                        if identifier in seen or not re.fullmatch(r"[0-9a-f]{32}", identifier) or not 1 <= len(title) <= 120:
                            raise ValueError("The backup has an invalid or repeated conversation.")
                        current = identifier
                        seen.add(identifier)
                        cursor = conn.execute(
                            "INSERT INTO conversations VALUES (?,?,?,?) ON CONFLICT(id) DO NOTHING",
                            (identifier, title, _archive_date(created), _archive_date(updated)),
                        )
                        restoring = cursor.rowcount == 1
                        added += int(restoring)
                        skipped += int(not restoring)
                    case ["message", str(role), str(content), str(created), source, *extra] if (
                        current is not None and len(extra) <= 1
                    ):
                        if role not in {"user", "assistant"}:
                            raise ValueError("The backup has an unsupported message role.")
                        _validate_content(content)
                        citation = _restore_citation(source, role)
                        web = extra[0] if extra else []
                        if not isinstance(web, list) or len(web) > MAX_SOURCES or web and role != "assistant":
                            raise ValueError("The backup has unsupported web sources.")
                        sources = tuple(_web_source(item) for item in web)
                        timestamp = _archive_date(created)
                        if not restoring:
                            continue
                        cursor = conn.execute(
                            "INSERT INTO messages(conversation_id,role,content,created_at) VALUES (?,?,?,?)",
                            (current, role, content, timestamp),
                        )
                        if citation is not None:
                            conn.execute(
                                "INSERT INTO message_citations(message_id,title,url) VALUES (?,?,?)",
                                (cursor.lastrowid, citation.title, citation.url),
                            )
                        if sources and cursor.lastrowid is not None:
                            self._insert_sources(conn, cursor.lastrowid, sources)
                    case _:
                        raise ValueError("The backup has an unrecognized record.")
            else:
                raise ValueError("The conversation backup is incomplete.")
            if any(True for _record in records):
                raise ValueError("The conversation backup contains unexpected trailing records.")
            _check_archive_cancel(stop_requested)
            return added, skipped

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
                    self._sources(conn, identifier) if role == "assistant" else (),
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
