import hashlib
import http.client
import time
from datetime import UTC, datetime, timedelta
from threading import Thread
from urllib.parse import parse_qs, urlsplit

import pytest

from luma.gui.calendar_panel import CalendarPanel, EventEditor
from luma.gui.command_center import CommandCenter
from luma.integrations import google_calendar as api
from luma.integrations import google_oauth as oauth
from luma.integrations.http import HttpError

CLIENT = oauth.DesktopClient("123456789-fixture.apps.googleusercontent.com", "fixture_public_client")


def test_oauth_loopback_rejects_wrong_state_and_uses_s256():
    responses: list[int] = []
    expected: list[str] = []
    browser_threads: list[Thread] = []

    def browser(url: str) -> None:
        parsed = urlsplit(url)
        fields = parse_qs(parsed.query)
        assert parsed.hostname == "accounts.google.com"
        assert fields["code_challenge_method"] == ["S256"]
        assert fields["scope"][0].split() == [oauth.CALENDAR_LIST, oauth.EVENTS_READ]
        expected.append(fields["code_challenge"][0])
        callback = urlsplit(fields["redirect_uri"][0])
        assert callback.hostname == "127.0.0.1"

        def deliver() -> None:
            for state in ("wrong-synthetic-state", fields["state"][0]):
                conn = http.client.HTTPConnection("127.0.0.1", callback.port, timeout=3)
                try:
                    conn.request("GET", callback.path + f"?state={state}&code=fixture-code")
                    with conn.getresponse() as response:
                        responses.append(response.status)
                        response.read()
                finally:
                    conn.close()

        thread = Thread(target=deliver)
        browser_threads.append(thread)
        thread.start()

    deadline = time.monotonic() + 5
    code, _, verifier = oauth._receive_grant(CLIENT, False, browser, lambda: time.monotonic() > deadline)
    browser_threads[0].join(3)
    assert code == "fixture-code"
    assert responses == [400, 200]
    import base64

    assert expected == [base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest()).decode().rstrip("=")]


def test_token_exchange_preserves_read_only_when_write_scope_is_declined(monkeypatch):
    monkeypatch.setattr(oauth, "_receive_grant", lambda *args: ("fixture-code", "loopback", "verifier"))

    def exchange(method, url, *, form, **kwargs):
        assert method == "POST"
        assert url == "https://oauth2.googleapis.com/token"
        assert form["code_verifier"] == "verifier"
        return {"refresh_token": "fixture-refresh", "scope": f"{oauth.CALENDAR_LIST} {oauth.EVENTS_READ}"}

    monkeypatch.setattr(oauth, "request_object", exchange)
    assert not oauth.authorize(CLIENT, True, lambda url: None).can_write


@pytest.fixture
def calendar_client(monkeypatch):
    requests: list[tuple[str, str, dict]] = []

    def request(method, url, **kwargs):
        requests.append((method, url, kwargs))
        if "/calendarList" in url:
            return {"items": [
                {"id": "test@example.invalid", "summary": "Personal", "primary": True, "accessRole": "owner"},
                {"id": "shared@example.invalid", "summary": "Shared", "accessRole": "reader"},
            ]}
        return {"items": [{
            "id": "event_20261125", "summary": "Recurring", "etag": '"current"',
            "start": {"dateTime": "2026-11-25T13:00:00+01:00"},
            "end": {"dateTime": "2026-11-25T13:30:00+01:00"},
            "recurringEventId": "series",
        }]}

    monkeypatch.setattr(api, "request_object", request)
    monkeypatch.setattr(api, "access_token", lambda *args: ("fixture-token", time.monotonic() + 60))
    client = api.GoogleCalendar(oauth.GoogleConnection(CLIENT, "fixture-refresh", True))
    return client, requests


def test_calendar_reads_recurring_instances_and_validates_changes(calendar_client):
    client, requests = calendar_client
    owned, shared = client.calendars()
    start = datetime(2026, 11, 25, tzinfo=UTC)
    end = start + timedelta(days=1)
    event, = client.events(owned.id, start, end, "Recurring")
    assert event.recurring
    params = parse_qs(urlsplit(requests[-1][1]).query)
    assert params["singleEvents"] == ["true"]
    assert params["q"] == ["Recurring"]
    with pytest.raises(api.CalendarError, match="Confirm"):
        client.apply(api.EventChange("delete", owned.id, owned, event.title, event=event), approved=False)
    with pytest.raises(api.CalendarError, match="no approved write"):
        client.apply(api.EventChange("delete", owned.id, shared, event.title, event=event), approved=True)
    with pytest.raises(api.CalendarError, match="no approved write"):
        client.apply(api.EventChange("delete", "another-account", owned, event.title, event=event), approved=True)
    assert len(requests) == 2

    times = api.EventTimes(start + timedelta(hours=14), start + timedelta(hours=15), "Europe/Zurich")
    client.apply(api.EventChange("reschedule", owned.id, owned, event.title, times, event), approved=True)
    verb, url, kwargs = requests[-1]
    assert verb == "PATCH"
    assert f"/events/{event.id}?sendUpdates=none" in url
    assert kwargs["headers"]["If-Match"] == '"current"'
    assert kwargs["body"]["start"]["timeZone"] == "Europe/Zurich"

    change = api.EventChange.new(owned.id, owned, "Focused work", times, "WEEKLY")
    client.apply(change, approved=True)
    assert requests[-1][2]["body"]["id"] == change.idempotency_id
    assert requests[-1][2]["body"]["recurrence"] == ["RRULE:FREQ=WEEKLY"]


def test_stale_event_is_not_replayed(calendar_client, monkeypatch):
    client, _ = calendar_client
    owned, _ = client.calendars()
    start = datetime(2026, 11, 25, tzinfo=UTC)
    event, = client.events(owned.id, start, start + timedelta(days=1))
    calls = []

    def stale(*args, **kwargs):
        calls.append(args)
        raise HttpError(412)

    monkeypatch.setattr(api, "request_object", stale)
    with pytest.raises(api.CalendarError, match="Reload"):
        client.apply(api.EventChange("delete", owned.id, owned, event.title, event=event), approved=True)
    assert len(calls) == 1


def test_calendar_opens_offline_and_event_editor_keeps_the_calendar_zone(app, monkeypatch):
    def unexpected():
        raise AssertionError("Startup must not access the credential vault")

    monkeypatch.setattr(oauth, "saved_connection", unexpected)
    panel = CalendarPanel()
    assert panel.connect_button.isEnabled()
    assert panel.agenda_view.isHidden() and panel.disconnect_button.isHidden()
    assert not panel.add.isEnabled()
    assert not panel.reload.isEnabled()
    editor = EventEditor(api.Calendar("id", "Calendar", "Europe/Zurich", True, True), panel)
    times = editor.times()
    assert times.timezone == "Europe/Zurich"
    assert times.end - times.start == timedelta(minutes=30)
    assert times.start.utcoffset() in (timedelta(hours=1), timedelta(hours=2))


def test_a_calendar_question_in_chat_without_a_connection_offers_to_connect(app, monkeypatch):
    import time

    from luma.agenda import sources
    from luma.core import controller

    def unexpected():
        raise AssertionError("A calendar question routes without the model")

    def not_connected(*_args):
        raise sources.NotConnected("Connect your calendar first.")

    monkeypatch.setattr(controller, "get_interpreter", unexpected)
    monkeypatch.setattr(controller, "calendar_events", not_connected)
    started = []
    monkeypatch.setattr(CalendarPanel, "start_connect", lambda self: started.append(True))
    center = CommandCenter()
    center.chat.question.setText("What's on my calendar tomorrow?")
    center.chat.send_button.click()
    worker = center.chat.worker
    assert worker is not None and worker.wait(5000)
    deadline = time.monotonic() + 5
    while not started and time.monotonic() < deadline:
        app.processEvents()
    assert center.is_selected(center.calendar)
    assert started == [True]
    center.close()


def test_a_question_shows_the_choices_and_never_opens_a_sign_in_page_by_itself(app, monkeypatch):
    from luma.gui import calendar_panel

    shown = []
    monkeypatch.setattr(calendar_panel.ConnectDialog, "exec", lambda dialog: shown.append(dialog.windowTitle()) or 0)
    monkeypatch.setattr(CalendarPanel, "_connect", lambda *_args: pytest.fail("A question started a sign-in"))
    panel = CalendarPanel()
    panel.connected = False
    panel.start_connect()
    deadline = time.monotonic() + 2
    while not shown and time.monotonic() < deadline:
        app.processEvents()
    assert len(shown) == 1 and shown[0].startswith("Connect ")
    panel.connected = True
    panel.start_connect()
    app.processEvents()
    assert len(shown) == 1
    panel.deleteLater()


def test_calendar_has_no_browser_shortcut_and_still_signs_in_through_the_browser(app):
    from PySide6.QtWidgets import QPushButton

    panel = CalendarPanel()
    labels = [button.text() for button in panel.findChildren(QPushButton)]
    assert "Open in browser" not in labels
    assert panel.connect_button.text() == "Connect Google Calendar"
    assert panel.worker is None


class Vault:
    """An in-memory stand-in for the system credential vault."""

    def __init__(self) -> None:
        self.items: dict[tuple[str, str], str] = {}

    def get_password(self, service, user):
        return self.items.get((service, user))

    def set_password(self, service, user, secret):
        self.items[(service, user)] = secret

    def delete_password(self, service, user):
        del self.items[(service, user)]


def test_complete_desktop_sign_in_round_trip(monkeypatch):
    from luma.integrations import credentials

    vault = Vault()
    monkeypatch.setattr(credentials, "_vault", lambda: vault)
    exchanges: list[dict[str, str]] = []
    deliveries: list[Thread] = []
    granted = f"{oauth.CALENDAR_LIST} {oauth.EVENTS_READ} {oauth.EVENTS_OWNED}"

    def token_endpoint(method: str, url: str, *, form: dict[str, str], **kwargs) -> dict:
        assert (method, url) == ("POST", "https://oauth2.googleapis.com/token")
        exchanges.append(form)
        if form["grant_type"] == "authorization_code":
            return {"refresh_token": "fixture-refresh", "scope": granted}
        return {"access_token": "fixture-access", "expires_in": 3600}

    def browser(url: str) -> None:
        fields = parse_qs(urlsplit(url).query)
        assert fields["access_type"] == ["offline"]
        callback = urlsplit(fields["redirect_uri"][0])

        def approve() -> None:
            conn = http.client.HTTPConnection("127.0.0.1", callback.port, timeout=3)
            try:
                conn.request("GET", f"{callback.path}?state={fields['state'][0]}&code=fixture-code&scope=calendar")
                with conn.getresponse() as response:
                    assert response.status == 200
                    response.read()
            finally:
                conn.close()

        deliveries.append(Thread(target=approve))
        deliveries[-1].start()

    monkeypatch.setattr(oauth, "request_object", token_endpoint)
    connection = oauth.authorize(CLIENT, True, browser)
    deliveries[0].join(3)
    assert connection.can_write and connection.refresh_token == "fixture-refresh"
    code_exchange = exchanges[0]
    assert code_exchange["code"] == "fixture-code" and code_exchange["redirect_uri"].startswith("http://127.0.0.1:")
    assert len(code_exchange["code_verifier"]) >= 43

    oauth.save_connection(connection)
    restored = oauth.saved_connection()
    assert restored is not None and restored == connection
    stored = next(iter(vault.items))
    assert stored == ("com.niclasrz.lumaassistant.google-calendar", "google-calendar")

    calls = []
    monkeypatch.setattr(api, "request_object", lambda method, url, **kwargs: calls.append(kwargs) or {"items": [
        {"id": "test@example.invalid", "summary": "Personal", "primary": True, "accessRole": "owner"},
    ]})
    calendar, = api.GoogleCalendar(restored).calendars()
    assert calendar.owned and calls[0]["headers"]["Authorization"] == "Bearer fixture-access"
    assert exchanges[-1] == {**CLIENT.fields(), "refresh_token": "fixture-refresh", "grant_type": "refresh_token"}


def test_rejected_refresh_token_requires_reauthorization(monkeypatch):
    def rejected(*args, **kwargs):
        raise HttpError(400)

    monkeypatch.setattr(oauth, "request_object", rejected)
    with pytest.raises(oauth.ReauthorizationRequired, match="Reconnect"):
        oauth.access_token(oauth.GoogleConnection(CLIENT, "revoked", False), None)


def test_waiting_for_browser_sign_in_can_be_cancelled():
    cancel_at = time.monotonic() + 0.3
    started = time.monotonic()
    with pytest.raises(InterruptedError):
        oauth._receive_grant(CLIENT, False, lambda url: None, lambda: time.monotonic() > cancel_at)
    assert time.monotonic() - started < 2
    assert oauth.SIGN_IN_SECONDS >= 300


def _wait_idle(panel: CalendarPanel) -> None:
    from PySide6.QtTest import QTest

    deadline = time.monotonic() + 5
    while panel.busy and time.monotonic() < deadline:
        QTest.qWait(10)
    assert not panel.busy


def test_revoked_access_offers_reconnect_with_the_saved_client(app, monkeypatch):
    from luma.gui import calendar_panel

    saved = oauth.GoogleConnection(CLIENT, "revoked", True)
    renewed = oauth.GoogleConnection(CLIENT, "renewed", True)
    stored = []
    monkeypatch.setattr(oauth, "saved_connection", lambda: saved)
    monkeypatch.setattr(oauth, "save_connection", stored.append)
    monkeypatch.setattr(api, "access_token", lambda *args: (_ for _ in ()).throw(
        oauth.ReauthorizationRequired("Google Calendar access expired or was revoked. Select Reconnect.")))
    monkeypatch.setattr(calendar_panel.QFileDialog, "getOpenFileName", lambda *args: pytest.fail("No file dialog"))
    authorized = []
    monkeypatch.setattr(oauth, "authorize", lambda client, writable, *args: authorized.append((client, writable)) or renewed)
    panel = CalendarPanel()
    panel.connected = True
    panel._update_buttons()
    assert panel.connect_button.isHidden()
    panel.refresh()
    _wait_idle(panel)
    assert panel.needs_reconnect and not panel.connect_button.isHidden()
    assert panel.connect_button.text() == "Reconnect Google Calendar"
    assert "expired or was revoked" in panel.status.text()
    panel.connect_button.click()
    _wait_idle(panel)
    assert authorized == [(CLIENT, False)] and stored == [renewed]
    assert panel.connected and not panel.needs_reconnect and panel.connect_button.isHidden()
    assert isinstance(panel.client, api.GoogleCalendar) and panel.client.connection == renewed


def test_connect_adopts_a_connection_already_in_the_vault(app, monkeypatch, tmp_path):
    saved = oauth.GoogleConnection(CLIENT, "existing", False)
    monkeypatch.setattr(oauth, "saved_connection", lambda: saved)
    monkeypatch.setattr(oauth, "authorize", lambda *args: pytest.fail("A saved connection must be reused"))
    monkeypatch.setenv("LUMA_GOOGLE_OAUTH_CLIENT_FILE", str(tmp_path / "client.json"))
    panel = CalendarPanel()
    panel.connect_button.click()
    _wait_idle(panel)
    assert panel.connected and isinstance(panel.client, api.GoogleCalendar) and panel.client.connection == saved
    assert panel.status.text() == "Connected. Select Fetch events."


def test_connecting_this_macs_calendar_lists_its_accounts(app, monkeypatch):
    import sys
    import time

    from luma.agenda import sources
    from luma.gui import calendar_panel
    from luma.integrations import mac_calendar

    class Mac(mac_calendar.MacCalendar):
        def calendars(self, stop=None):
            return (api.Calendar(mac_calendar.CALENDAR_ID_ALL, "All calendars", "", True, False),
                    api.Calendar("home", "Home · iCloud", "", True, True))

        def accounts(self, stop=None):
            return ("iCloud",)

    monkeypatch.setattr(calendar_panel, "MacCalendar", Mac)
    panel = CalendarPanel()
    panel._connect_mac()
    deadline = time.monotonic() + 5
    while panel.busy and time.monotonic() < deadline:
        app.processEvents()
    app.processEvents()
    assert isinstance(panel.client, Mac)
    assert sources.connected() == "mac"
    assert panel.status.text().startswith("Connected to this Mac's Calendar · iCloud.")
    assert "Add Google account to this Mac" in panel.status.text()
    assert panel.add.isEnabled()
    if sys.platform == "darwin":
        from PySide6.QtWidgets import QPushButton

        dialog = calendar_panel.ConnectDialog(panel, lambda _url: None)
        labels = [button.text() for button in dialog.findChildren(QPushButton)]
        assert labels[:2] == ["Use this Mac's Calendar", "Add Google account to this Mac…"]
        dialog.deleteLater()
    panel.deleteLater()
