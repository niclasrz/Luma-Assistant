"""Google Calendar through its private iCal address: free, read-only, expanded on this computer."""

import time
from datetime import datetime
from threading import Event
from zoneinfo import ZoneInfo

import pytest

from luma.integrations import google_oauth as oauth
from luma.integrations import ical

ZURICH = ZoneInfo("Europe/Zurich")
ADDRESS = "https://calendar.google.com/calendar/ical/alex%40example.com/private-0123456789abcdef0123456789abcdef/basic.ics"
FEED = """BEGIN:VCALENDAR\r
VERSION:2.0\r
X-WR-CALNAME:Work\r
X-WR-TIMEZONE:Europe/Zurich\r
BEGIN:VEVENT\r
UID:standup\r
DTSTART;TZID=Europe/Zurich:20261130T090000\r
DTEND;TZID=Europe/Zurich:20261130T091500\r
RRULE:FREQ=WEEKLY;BYDAY=MO,WE,FR;COUNT=6\r
EXDATE;TZID=Europe/Zurich:20261202T090000\r
SUMMARY:Stand-up\r
END:VEVENT\r
BEGIN:VEVENT\r
UID:standup\r
RECURRENCE-ID;TZID=Europe/Zurich:20261204T090000\r
DTSTART;TZID=Europe/Zurich:20261204T100000\r
DTEND;TZID=Europe/Zurich:20261204T101500\r
SUMMARY:Stand-up (moved)\r
END:VEVENT\r
BEGIN:VEVENT\r
UID:holiday\r
DTSTART;VALUE=DATE:20261203\r
DTEND;VALUE=DATE:20261204\r
SUMMARY:Day off\\, final\r
 ly\r
END:VEVENT\r
BEGIN:VEVENT\r
UID:dentist\r
DTSTART:20261203T140000Z\r
DURATION:PT1H\r
SUMMARY:Dentist\r
END:VEVENT\r
BEGIN:VEVENT\r
UID:cancelled\r
DTSTART:20261203T150000Z\r
DTEND:20261203T160000Z\r
STATUS:CANCELLED\r
SUMMARY:Cancelled meeting\r
END:VEVENT\r
BEGIN:VEVENT\r
UID:club\r
DTSTART;TZID=Europe/Zurich:20260908T180000\r
DTEND;TZID=Europe/Zurich:20260908T190000\r
RRULE:FREQ=MONTHLY;BYDAY=2TU\r
SUMMARY:Book club\r
END:VEVENT\r
BEGIN:VEVENT\r
UID:broken\r
SUMMARY:No start\r
END:VEVENT\r
END:VCALENDAR\r
"""


def _window(first: int, last: int) -> tuple[datetime, datetime]:
    return datetime(2026, 12, first, tzinfo=ZURICH), datetime(2026, 12, last, tzinfo=ZURICH)


def test_repeating_events_are_expanded_with_exceptions_and_changes():
    feed = ical.parse(FEED)
    assert (feed.name, feed.timezone) == ("Work", "Europe/Zurich")
    events = ical.occurrences(feed, *_window(1, 9))
    assert [(event.title, event.start.isoformat()) for event in events] == [
        ("Day off, finally", "2026-12-03"),
        ("Dentist", "2026-12-03T14:00:00+00:00"),
        ("Stand-up (moved)", "2026-12-04T10:00:00+01:00"),
        ("Stand-up", "2026-12-07T09:00:00+01:00"),
        ("Book club", "2026-12-08T18:00:00+01:00"),
    ]
    assert all(not event.can_edit for event in events)
    dentist = events[1]
    assert isinstance(dentist.start, datetime) and isinstance(dentist.end, datetime)
    assert (dentist.end - dentist.start).total_seconds() == 3600


def test_counted_rules_end_and_search_stays_on_this_computer():
    feed = ical.parse(FEED)
    later = ical.occurrences(feed, *_window(10, 31))
    # Six stand-ups in all: 30 Nov, 2 Dec (removed), 4 Dec (moved), 7, 9 and 11 Dec.
    assert [event.start.day for event in later if event.title == "Stand-up"] == [11]
    assert [event.title for event in ical.occurrences(feed, *_window(1, 9), query="stand")] == [
        "Stand-up (moved)", "Stand-up",
    ]


def test_a_day_view_includes_all_day_events_of_that_day_only():
    events = ical.occurrences(ical.parse(FEED), *_window(3, 4))
    assert [event.title for event in events] == ["Day off, finally", "Dentist"]


@pytest.mark.parametrize("value", [ADDRESS, " " + ADDRESS.replace("https://", "webcal://") + " "])
def test_the_private_address_is_accepted(value):
    assert ical.link_address(value) == ADDRESS


@pytest.mark.parametrize("value", [
    "https://calendar.google.com/calendar/u/0/r/settings", "https://example.com/basic.ics",
    "http://calendar.google.com/calendar/ical/a/private-0123456789abcdef/basic.ics", "",
])
def test_other_addresses_are_refused(value):
    with pytest.raises(ValueError, match="Secret address in iCal format"):
        ical.link_address(value)


def test_something_other_than_a_calendar_is_reported():
    with pytest.raises(ical.CalendarError, match="something other than a calendar"):
        ical.parse("<html>Sign in</html>")


def _wait_idle(panel) -> None:
    from PySide6.QtTest import QTest

    deadline = time.monotonic() + 5
    while panel.busy and time.monotonic() < deadline:
        QTest.qWait(10)
    assert not panel.busy


def test_without_a_sign_in_client_connect_offers_the_private_address(app, monkeypatch):
    from PySide6.QtTest import QTest
    from PySide6.QtWidgets import QDialog

    from luma.gui import calendar_panel
    from luma.gui.calendar_panel import CalendarPanel, ConnectDialog

    opened, saved = [], []
    release = Event()
    run = calendar_panel.CalendarWorker.run

    def keep_worker_running(worker):
        run(worker)
        release.wait(3)

    monkeypatch.setattr(oauth, "saved_connection", lambda: None)
    monkeypatch.setattr(oauth, "builtin_client", lambda: None)
    monkeypatch.setattr(oauth, "authorize", lambda *args: pytest.fail("No sign-in without a client"))
    monkeypatch.setattr(calendar_panel.QFileDialog, "getOpenFileName", lambda *args: pytest.fail("No file dialog"))
    monkeypatch.setattr(ical, "save_link", saved.append)
    monkeypatch.setattr(ical, "saved_link", lambda: saved[-1] if saved else None)
    monkeypatch.setattr(ical.ICalCalendar, "_download", lambda self, stop: ical.parse(FEED))

    def answer(dialog: ConnectDialog) -> QDialog.DialogCode:
        buttons = [button for button in dialog.findChildren(calendar_panel.QPushButton)
                   if button.text() == "Open Google Calendar settings"]
        buttons[0].click()
        dialog.address.setText(ADDRESS.replace("https://", "webcal://"))
        dialog.accept()
        return QDialog.DialogCode(dialog.result())

    monkeypatch.setattr(ConnectDialog, "exec", answer)
    monkeypatch.setattr(calendar_panel.CalendarWorker, "run", keep_worker_running)
    panel = CalendarPanel()
    monkeypatch.setattr(panel, "_open_browser", opened.append)
    panel.connect_button.click()
    try:
        deadline = time.monotonic() + 2
        while panel.status.text() != "Connect to see your upcoming events." and time.monotonic() < deadline:
            QTest.qWait(10)
        assert panel.status.text() == "Connect to see your upcoming events."
        QTest.qWait(25)
        assert panel.busy and not opened
    finally:
        release.set()
    deadline = time.monotonic() + 5
    while (not panel.connected or panel.busy) and time.monotonic() < deadline:
        QTest.qWait(10)
    assert opened == [ical.SETTINGS_URL]
    assert saved == [ADDRESS]
    assert panel.connected and isinstance(panel.client, ical.ICalCalendar)
    assert panel.status.text() == "Connected, read-only. Select Fetch events."
    assert not panel.add.isEnabled()
    # A later session reads the saved address again.
    later = CalendarPanel()
    later.days.setCurrentIndex(4)
    later.refresh()
    _wait_idle(later)
    assert later.calendars.currentText() == "Work" and later.agenda.count() > 0


def test_a_bundled_or_saved_client_signs_in_through_the_browser_directly(app, monkeypatch):
    from luma.gui.calendar_panel import CalendarPanel, ConnectDialog

    client = oauth.DesktopClient("fixture-client.apps.googleusercontent.com", "fixture-secret")
    connection = oauth.GoogleConnection(client, "fresh", False)
    stored = []
    monkeypatch.setattr(oauth, "saved_connection", lambda: None)
    monkeypatch.setattr(oauth, "builtin_client", lambda: client)
    monkeypatch.setattr(oauth, "save_connection", stored.append)
    monkeypatch.setattr(ConnectDialog, "exec", lambda self: pytest.fail("No dialog when a client exists"))

    def authorize(found, writable, open_browser, stop):
        open_browser("https://accounts.google.com/o/oauth2/v2/auth?client_id=fixture")
        return connection

    monkeypatch.setattr(oauth, "authorize", authorize)
    panel = CalendarPanel()
    opened = []
    monkeypatch.setattr(panel, "_open_browser", opened.append)
    panel.connect_button.click()
    _wait_idle(panel)
    assert opened and opened[0].startswith("https://accounts.google.com/")
    assert stored == [connection] and panel.connected
