"""Google Desktop OAuth with a short-lived loopback listener and PKCE."""

import base64
import hashlib
import json
import os
import re
import secrets
import time
from collections.abc import Callable
from dataclasses import asdict, dataclass
from http.server import BaseHTTPRequestHandler
from pathlib import Path
from socketserver import TCPServer
from urllib.parse import parse_qs, urlencode, urlsplit

from luma.integrations.credentials import read_secret, remove_secret, save_secret
from luma.integrations.http import HttpError, check_cancel, request_object
from luma.paths import resource_path

CALENDAR_LIST = "https://www.googleapis.com/auth/calendar.calendarlist.readonly"
EVENTS_READ = "https://www.googleapis.com/auth/calendar.events.readonly"
EVENTS_OWNED = "https://www.googleapis.com/auth/calendar.events.owned"
_ACCOUNT_SLOT = "google-calendar"
_CLIENT_SLOT = "google-oauth-client"
# A Desktop app client placed here before building is bundled, so Connect opens Google's sign-in directly.
BUNDLED_CLIENT = resource_path("config", "google_oauth_client.json")
_AUTHORIZE = "https://accounts.google.com/o/oauth2/v2/auth"
_TOKEN = "https://oauth2.googleapis.com/token"
_REVOKE = "https://oauth2.googleapis.com/revoke"
# Sign-in can include two-step verification and Google's unverified-app notice.
SIGN_IN_SECONDS = 600


class GoogleAuthError(RuntimeError):
    """Calendar authorization could not be completed."""


class ReauthorizationRequired(GoogleAuthError):
    """Google no longer accepts the saved grant; the user must sign in again."""


@dataclass(frozen=True, slots=True)
class DesktopClient:
    client_id: str
    client_secret: str

    def __post_init__(self) -> None:
        if not (
            re.fullmatch(r"[a-zA-Z0-9_-]{10,200}\.apps\.googleusercontent\.com", self.client_id)
            and re.fullmatch(r"[a-zA-Z0-9_-]{8,200}", self.client_secret)
        ):
            raise GoogleAuthError("Choose a valid Google OAuth Desktop app client JSON file.")

    @classmethod
    def from_file(cls, path: Path) -> "DesktopClient":
        try:
            with path.open("rb") as stream:
                data = json.loads(stream.read(16_384))
            installed = data["installed"]
            return cls(installed["client_id"], installed["client_secret"])
        except (OSError, KeyError, TypeError, ValueError, RecursionError) as error:
            raise GoogleAuthError("Choose a valid Google OAuth Desktop app client JSON file.") from error

    def fields(self) -> dict[str, str]:
        return {"client_id": self.client_id, "client_secret": self.client_secret}


def builtin_client() -> DesktopClient | None:
    """The Desktop client to sign in with, or None when the user has to provide one.

    Checked in order: a client the user chose before, a file named by LUMA_GOOGLE_OAUTH_CLIENT_FILE,
    and one bundled with this build.
    """
    saved = read_secret(_CLIENT_SLOT)
    if saved:
        try:
            data = json.loads(saved)
            return DesktopClient(data["client_id"], data["client_secret"])
        except (KeyError, TypeError, ValueError, RecursionError, GoogleAuthError):
            pass
    name = os.environ.get("LUMA_GOOGLE_OAUTH_CLIENT_FILE", "").strip()
    for path in (*([Path(name)] if name else []), BUNDLED_CLIENT):
        if path.is_file():
            try:
                return DesktopClient.from_file(path)
            except GoogleAuthError:
                continue
    return None


def remember_client(client: DesktopClient) -> None:
    """Keep a chosen client so later connections and reconnections need no file."""
    save_secret(_CLIENT_SLOT, json.dumps(client.fields()))


@dataclass(frozen=True, slots=True)
class GoogleConnection:
    client: DesktopClient
    refresh_token: str
    can_write: bool


def save_connection(connection: GoogleConnection) -> None:
    save_secret(_ACCOUNT_SLOT, json.dumps(asdict(connection)))


def saved_connection() -> GoogleConnection | None:
    value = read_secret(_ACCOUNT_SLOT)
    if value is None:
        return None
    try:
        data = json.loads(value)
        token = data["refresh_token"]
        if not isinstance(token, str) or not token:
            raise ValueError("missing refresh token")
        return GoogleConnection(DesktopClient(**data["client"]), token, data["can_write"] is True)
    except (KeyError, TypeError, ValueError, RecursionError) as error:
        raise GoogleAuthError("The saved connection is invalid. Remove it and connect again.") from error


def disconnect(connection: GoogleConnection) -> None:
    request_object("POST", _REVOKE, form={"token": connection.refresh_token})
    forget_connection()


def forget_connection() -> None:
    remove_secret(_ACCOUNT_SLOT)


def _authorization_url(
    client: DesktopClient, redirect: str, state: str, verifier: str, writable: bool,
) -> str:
    digest = hashlib.sha256(verifier.encode("ascii")).digest()
    challenge = base64.urlsafe_b64encode(digest).decode("ascii").rstrip("=")
    scopes = [CALENDAR_LIST, EVENTS_READ]
    if writable:
        scopes.append(EVENTS_OWNED)
    return _AUTHORIZE + "?" + urlencode({
        "client_id": client.client_id, "redirect_uri": redirect, "response_type": "code",
        "access_type": "offline", "prompt": "consent select_account", "scope": " ".join(scopes),
        "state": state, "code_challenge": challenge, "code_challenge_method": "S256",
    })


def _receive_grant(
    client: DesktopClient, writable: bool, open_browser: Callable[[str], None],
    stop_requested: Callable[[], bool] | None,
) -> tuple[str, str, str]:
    check_cancel(stop_requested)
    verifier = secrets.token_urlsafe(64)
    state = secrets.token_urlsafe(32)
    code = ""
    declined = False

    class Callback(BaseHTTPRequestHandler):
        def setup(self) -> None:
            super().setup()
            self.connection.settimeout(1)

        def log_message(self, _format: str, *args: object) -> None:
            pass

        def do_GET(self) -> None:
            nonlocal code, declined
            try:
                target = urlsplit(self.path) if len(self.path) <= 4096 else urlsplit("/")
                query = parse_qs(target.query, max_num_fields=16) if target.path == "/oauth2/callback" else {}
            except ValueError:
                self.send_error(400, "Invalid authorization callback")
                return
            received = query.get("state", [])
            if (
                self.headers.get("Host") != authority or len(received) != 1 or not received[0].isascii()
                or not secrets.compare_digest(received[0], state)
            ):
                self.send_error(400, "Invalid authorization callback")
                return
            codes = query.get("code", [])
            if len(codes) == 1 and codes[0] and "error" not in query:
                code = codes[0]
            elif "error" in query:
                declined = True
            else:
                self.send_error(400, "Authorization code missing")
                return
            self.send_response(200)
            self.send_header("Content-Type", "text/plain; charset=utf-8")
            self.send_header("Cache-Control", "no-store")
            self.send_header("Referrer-Policy", "no-referrer")
            self.end_headers()
            self.wfile.write(b"Return to Luma Assistant to see the result. You can close this tab.")

    with TCPServer(("127.0.0.1", 0), Callback) as server:
        authority = f"127.0.0.1:{server.server_address[1]}"
        redirect = f"http://{authority}/oauth2/callback"
        server.timeout = 0.25
        open_browser(_authorization_url(client, redirect, state, verifier, writable))
        deadline = time.monotonic() + SIGN_IN_SECONDS
        while not code and not declined:
            check_cancel(stop_requested)
            if time.monotonic() >= deadline:
                raise GoogleAuthError("Google sign-in timed out. Try connecting again.")
            server.handle_request()
    if declined:
        raise GoogleAuthError("Calendar access was declined in your browser.")
    return code, redirect, verifier


def authorize(
    client: DesktopClient, writable: bool, open_browser: Callable[[str], None],
    stop_requested: Callable[[], bool] | None = None,
) -> GoogleConnection:
    code, redirect, verifier = _receive_grant(client, writable, open_browser, stop_requested)
    try:
        result = request_object("POST", _TOKEN, form={
            **client.fields(), "code": code, "redirect_uri": redirect, "code_verifier": verifier,
            "grant_type": "authorization_code",
        }, stop_requested=stop_requested)
    except HttpError as error:
        raise GoogleAuthError("Google rejected the authorization code or desktop client. Connect again.") from error
    token = result.get("refresh_token")
    scopes = result.get("scope")
    if not isinstance(token, str) or not token or not isinstance(scopes, str):
        raise GoogleAuthError("Google did not grant a reusable Calendar connection.")
    granted = set(scopes.split())
    if not {CALENDAR_LIST, EVENTS_READ} <= granted:
        raise GoogleAuthError("Approve access to your calendar list and events to continue.")
    return GoogleConnection(client, token, writable and EVENTS_OWNED in granted)


def access_token(connection: GoogleConnection, stop_requested: Callable[[], bool] | None) -> tuple[str, float]:
    try:
        result = request_object("POST", _TOKEN, form={
            **connection.client.fields(), "refresh_token": connection.refresh_token, "grant_type": "refresh_token",
        }, stop_requested=stop_requested)
    except HttpError as error:
        if error.status in (400, 401):
            raise ReauthorizationRequired(
                "Google Calendar access expired or was revoked. Select Reconnect Google Calendar to sign in again."
            ) from error
        raise
    token = result.get("access_token")
    lifetime = result.get("expires_in")
    if not isinstance(token, str) or not re.fullmatch(r"[!-~]{1,4096}", token) or not isinstance(lifetime, int):
        raise GoogleAuthError("Google returned an invalid access token.")
    return token, time.monotonic() + max(0, lifetime - 60)
