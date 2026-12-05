"""Authenticated loopback bridge for the optional, site-scoped browser extension."""

import json
import re
from collections.abc import Callable
from hmac import compare_digest
from http.server import BaseHTTPRequestHandler
from queue import Empty, Queue
from socketserver import TCPServer
from time import monotonic

from PySide6.QtCore import QThread, Signal

from luma.playback import PAUSE, PLAY, Playback, caption, seconds

PORT = 45891
_SOURCES = {"youtube": "YouTube", "youtube-music": "YouTube Music", "spotify-web": "Spotify Web Player"}
_KEY = re.compile(r"[a-z0-9_-]{12,80}")


def parse_update(payload: object) -> tuple[str, Playback | None] | None:
    if not isinstance(payload, dict):
        return None
    key = payload.get("session")
    source = payload.get("source")
    if not isinstance(key, str) or _KEY.fullmatch(key) is None or not isinstance(source, str) or source not in _SOURCES:
        return None
    session = "browser:" + key
    playing = payload.get("playing")
    title = caption(payload.get("title"))
    if payload.get("closed") is True:
        return session, None
    if not title or not isinstance(playing, bool):
        return None
    return session, Playback(session, _SOURCES[source], title, caption(payload.get("artist")), playing,
                             seconds(payload.get("position")), seconds(payload.get("duration")),
                             (PAUSE if playing else PLAY,), seek=payload.get("seek") is True)


class _LoopbackServer(TCPServer):
    # An IPv4 loopback listener has no need to resolve a hostname at startup.
    allow_reuse_address = True


class BrowserBridge(QThread):
    updated = Signal(str, object)
    unavailable = Signal()

    def __init__(self, token: str, parent=None) -> None:
        super().__init__(parent)
        self._authorization = "Bearer " + token
        self._commands: Queue[tuple[str, str, float | None, float]] = Queue(maxsize=24)

    def send(self, key: str, action: str, fraction: float | None) -> None:
        if not self._commands.full():
            self._commands.put_nowait((key, action, fraction, monotonic() + 8))

    def run(self) -> None:
        pending: dict[str, tuple[str, float | None, float]] = {}

        def receive(payload: object) -> dict:
            parsed = parse_update(payload)
            if self.isInterruptionRequested() or parsed is None:
                return {}
            key, media = parsed
            self.updated.emit(key, media)
            now = monotonic()
            try:
                while True:
                    identifier, action, fraction, until = self._commands.get_nowait()
                    pending[identifier] = action, fraction, until
            except Empty:
                pass
            for identifier in list(pending):
                if pending[identifier][2] <= now:
                    del pending[identifier]
            command = pending.pop(key, None)
            if command is None or media is None or (command[0] not in media.actions and not (
                command[0] == "Seek" and media.seek
            )):
                return {"connected": True}
            return {"connected": True, "command": command[0], "fraction": command[1]}

        handler = _handler(self._authorization, receive)
        try:
            with _LoopbackServer(("127.0.0.1", PORT), handler) as server:
                server.timeout = 0.3
                while not self.isInterruptionRequested():
                    server.handle_request()
        except OSError:
            self.unavailable.emit()


def _handler(authorization: str, receive: Callable[[object], dict]) -> type[BaseHTTPRequestHandler]:
    class Handler(BaseHTTPRequestHandler):
        def setup(self):
            self.request.settimeout(0.45)
            super().setup()

        def log_message(self, _format, *args) -> None:
            pass

        def do_POST(self) -> None:
            supplied = self.headers.get("Authorization", "")
            if (self.path != "/playback" or self.headers.get("Host") != f"127.0.0.1:{PORT}"
                    or not compare_digest(supplied.encode(), authorization.encode())):
                self.send_error(403)
                return
            try:
                size = int(self.headers.get("Content-Length", "0"))
                if not 1 <= size <= 4096:
                    self.send_error(400)
                    return
                payload = json.loads(self.rfile.read(size))
            except (ValueError, OSError):
                self.send_error(400)
                return
            body = json.dumps(receive(payload)).encode()
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Cache-Control", "no-store")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

    return Handler
