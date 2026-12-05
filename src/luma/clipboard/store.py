"""An encrypted, bounded SQLite store for explicitly saved clipboard items."""

import base64
import hmac
import os
import sqlite3
import time
from collections.abc import Callable
from contextlib import closing
from dataclasses import dataclass
from pathlib import Path

from luma.clipboard import (
    MAX_IMAGE_BYTES,
    MAX_TEXT_BYTES,
    TTL_DAYS,
    ClipboardError,
    Item,
    Kind,
)

MAX_ITEMS = 100
MAX_STORED_BYTES = 32 * 1024 * 1024
DAY = 86_400
_SLOT = "clipboard-history-v1"


@dataclass(frozen=True, slots=True)
class Entry:
    id: int
    kind: Kind
    preview: str


def local_store(path: Path) -> "ClipboardStore":
    from filelock import FileLock

    from luma.integrations.credentials import read_secret, save_secret

    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    with FileLock(path.with_suffix(".lock"), timeout=3):
        saved = read_secret(_SLOT)
        if saved is None:
            if path.exists():
                raise ClipboardError("The clipboard history key is unavailable.")
            saved = base64.b64encode(os.urandom(32)).decode("ascii")
            save_secret(_SLOT, saved)
        key = base64.b64decode(saved, validate=True)
        if len(key) != 32:
            raise ClipboardError("The clipboard history key is unavailable.")
        return ClipboardStore(path, key)


class ClipboardStore:
    def __init__(self, path: Path, key: bytes, now: Callable[[], float] = time.time) -> None:
        from cryptography.hazmat.primitives.ciphers.aead import AESGCM

        self.path = path
        self.now = now
        self._cipher = AESGCM(hmac.digest(key, b"luma-clipboard-encryption-v1", "sha256"))
        self._digest_key = hmac.digest(key, b"luma-clipboard-dedup-v1", "sha256")
        with closing(self._connect()) as db, db:
            db.executescript("""
                CREATE TABLE IF NOT EXISTS entries(
                    id INTEGER PRIMARY KEY AUTOINCREMENT, kind TEXT NOT NULL CHECK(kind IN ('text','link','image')),
                    created INTEGER NOT NULL, seen INTEGER NOT NULL, digest BLOB UNIQUE NOT NULL,
                    sealed BLOB NOT NULL
                );
                CREATE TABLE IF NOT EXISTS clock(id INTEGER PRIMARY KEY CHECK(id=1), high INTEGER NOT NULL);
                CREATE INDEX IF NOT EXISTS entries_seen ON entries(seen DESC,id DESC);
            """)

    def _connect(self) -> sqlite3.Connection:
        db = sqlite3.connect(self.path, timeout=2)
        db.execute("PRAGMA secure_delete=ON")
        db.execute("PRAGMA max_page_count=12288")
        db.execute("PRAGMA journal_size_limit=0")
        return db

    def _prune(self, db: sqlite3.Connection, days: int) -> int:
        if days not in TTL_DAYS:
            raise ValueError("Choose a supported clipboard retention period.")
        db.execute("BEGIN IMMEDIATE")
        db.execute(
            "INSERT INTO clock VALUES (1,?) ON CONFLICT(id) DO UPDATE SET high=excluded.high WHERE excluded.high > high",
            (int(self.now()),),
        )
        now, = db.execute("SELECT high FROM clock WHERE id=1").fetchone()
        db.execute("DELETE FROM entries WHERE created<=?", (now - days * DAY,))
        return now

    def prune(self, days: int) -> None:
        with closing(self._connect()) as db, db:
            self._prune(db, days)

    def save(self, item: Item, days: int) -> None:
        limit = MAX_IMAGE_BYTES if item.kind == "image" else MAX_TEXT_BYTES
        if not 0 < len(item.data) <= limit:
            raise ClipboardError("Clipboard item exceeds its storage limit.")
        associated = item.kind.encode("ascii")
        digest = hmac.digest(self._digest_key, associated + b"\0" + item.data, "sha256")
        with closing(self._connect()) as db, db:
            now = self._prune(db, days)
            seen, = db.execute("SELECT coalesce(max(seen),0)+1 FROM entries").fetchone()
            if db.execute("UPDATE entries SET seen=? WHERE digest=?", (seen, digest)).rowcount:
                return
            nonce = os.urandom(12)
            sealed = nonce + self._cipher.encrypt(nonce, item.data, associated + digest)
            kept = db.execute("SELECT id,length(sealed) FROM entries ORDER BY seen DESC,id DESC").fetchall()
            used = len(sealed)
            for index, (entry, size) in enumerate(kept):
                used += size
                if index >= MAX_ITEMS - 1 or used > MAX_STORED_BYTES:
                    db.execute("DELETE FROM entries WHERE id=?", (entry,))
            db.execute(
                "INSERT INTO entries(kind,created,seen,digest,sealed) VALUES(?,?,?,?,?)",
                (item.kind, now, seen, digest, sealed),
            )

    def _open(self, kind: Kind, digest: bytes, sealed: bytes) -> bytes:
        from cryptography.exceptions import InvalidTag

        try:
            return self._cipher.decrypt(sealed[:12], sealed[12:], kind.encode("ascii") + digest)
        except (InvalidTag, ValueError) as error:
            raise ClipboardError("Clipboard history could not be authenticated.") from error

    def search(self, query: str, days: int) -> list[Entry]:
        term = query.casefold()
        entries = []
        with closing(self._connect()) as db, db:
            self._prune(db, days)
            rows = db.execute("""
                SELECT id,kind,digest,CASE WHEN kind='image' THEN NULL ELSE sealed END
                FROM entries ORDER BY seen DESC,id DESC LIMIT ?
            """, (MAX_ITEMS,))
            for entry, kind, digest, sealed in rows:
                if kind == "image":
                    text = "Clipboard image"
                else:
                    text = self._open(kind, digest, sealed).decode("utf-8")
                if term in text.casefold():
                    entries.append(Entry(entry, kind, " ".join(text.split())[:120]))
        return entries

    def fetch(self, entry: int, days: int) -> Item | None:
        with closing(self._connect()) as db, db:
            self._prune(db, days)
            row = db.execute("SELECT kind,digest,sealed FROM entries WHERE id=?", (entry,)).fetchone()
            if row is None:
                return None
            kind, digest, sealed = row
            return Item(kind, self._open(kind, digest, sealed))

    def delete(self, entry: int) -> None:
        with closing(self._connect()) as db, db:
            db.execute("DELETE FROM entries WHERE id=?", (entry,))

    def clear(self) -> None:
        with closing(self._connect()) as db, db:
            db.execute("DELETE FROM entries")
