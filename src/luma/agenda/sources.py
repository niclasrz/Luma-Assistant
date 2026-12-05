"""Read and add events through the calendar connected in Luma's Calendar panel.

Luma connects in one of three ways: this Mac's Calendar (every account added to macOS, read and
write), Google sign-in (read, and write when allowed) or Google Calendar's private address
(read-only). When the connection cannot add events, Luma opens Google Calendar's own new-event
page with the details filled in, and the user saves it there.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Literal
from urllib.parse import urlencode

from luma.agenda.request import EventDraft
from luma.integrations import google_oauth, ical, mac_calendar
from luma.integrations.google_calendar import (
    Calendar,
    CalendarError,
    Event,
    EventChange,
    EventDays,
    EventTimes,
    GoogleCalendar,
)
from luma.paths import application_settings

Stop = Callable[[], bool] | None
Kind = Literal["google", "ical", "mac"]
CONNECTED_KEY = "integrations/google_calendar/connected"
# "google" for browser sign-in, "ical" for the calendar's private address, "mac" for this Mac's Calendar.
SOURCE_KEY = "integrations/google_calendar/source"
DIRECT_CREATION_KEY = "integrations/calendar/create_directly"
_GOOGLE_NEW_EVENT = "https://calendar.google.com/calendar/render"
# Google returns at most this many calendars for one answer; more would slow every question down.
_MAX_CALENDARS = 12


class NotConnected(CalendarError):
    """No calendar is connected yet."""


def connected(settings=None) -> Kind | None:
    settings = settings or application_settings()
    if settings.value(CONNECTED_KEY, False, type=bool) is not True:
        return None
    kind = settings.value(SOURCE_KEY, "google", type=str)
    return kind if kind in ("google", "ical", "mac") else "google"


def remember(kind: Kind | None, settings=None) -> None:
    settings = settings or application_settings()
    settings.setValue(CONNECTED_KEY, kind is not None)
    if kind is not None:
        settings.setValue(SOURCE_KEY, kind)


def _not_connected() -> NotConnected:
    if mac_calendar.available():
        return NotConnected("Connect your calendar first. In Luma's Calendar, choose Connect, then “Use this Mac's "
                            "Calendar” to read and add events for free.")
    return NotConnected("Connect your calendar first in Luma's Calendar.")


def _google() -> GoogleCalendar:
    connection = google_oauth.saved_connection()
    if connection is None:
        raise NotConnected("The Google sign-in is no longer saved. Connect again in Luma's Calendar.")
    return GoogleCalendar(connection)


def read(start: datetime, end: datetime, stop: Stop = None, *, kind: Kind | None = None) -> tuple[Event, ...]:
    """Every event between start and end in the connected calendars, sorted by start."""
    kind = kind or connected()
    if kind is None:
        raise _not_connected()
    if kind == "mac":
        return mac_calendar.MacCalendar().events(mac_calendar.CALENDAR_ID_ALL, start, end, stop=stop)
    if kind == "ical":
        address = ical.saved_link()
        if address is None:
            raise NotConnected("The calendar address is no longer saved. Connect again in Luma's Calendar.")
        client = ical.ICalCalendar(address)
        calendars = client.calendars(stop)
        return tuple(event for calendar in calendars for event in client.events(calendar.id, start, end, stop=stop))
    google = _google()
    calendars = [calendar for calendar in google.calendars(stop) if calendar.selected][:_MAX_CALENDARS]
    return tuple(event for calendar in calendars for event in google.events(calendar.id, start, end, stop=stop))


@dataclass(frozen=True, slots=True)
class Target:
    """The calendar selected for the request, or Google Calendar's browser form."""

    kind: Literal["google", "mac", "browser"]
    name: str
    calendar_id: str = ""
    account_id: str = ""


def _primary(google: GoogleCalendar, stop: Stop) -> Calendar:
    calendars = google.calendars(stop)
    primary = next((calendar for calendar in calendars if calendar.primary and calendar.owned), None)
    if primary is None:
        raise CalendarError("The connected Google account has no calendar Luma may change.")
    return primary


def target(stop: Stop = None, *, kind: Kind | None = None) -> Target:
    kind = kind or connected()
    if kind is None:
        raise _not_connected()
    if kind == "mac":
        calendar_id, name = mac_calendar.MacCalendar().writable_target(stop)
        return Target("mac", name, calendar_id)
    if kind == "google":
        google = _google()
        if google.can_write:
            primary = _primary(google, stop)
            return Target("google", primary.name, primary.id, google.account_id)
    return Target("browser", "Google Calendar")


@dataclass(frozen=True, slots=True)
class Saved:
    """An event Luma added, with what Undo needs to remove it again."""

    kind: Literal["google", "mac"]
    calendar: str
    identifier: str
    calendar_id: str = ""
    etag: str = ""
    repeating: bool = False
    account_id: str = ""


def add(draft: EventDraft, stop: Stop = None, *, kind: Kind | None = None,
        target: Target | None = None, request_id: str = "") -> Saved:
    """Save an authorized event and keep its provider identifier for Undo."""
    kind = kind or connected()
    if target is not None and target.calendar_id and (kind != target.kind or connected() != kind):
        raise CalendarError("Your calendar connection changed. Ask again to add this event.")
    begin, finish = draft.moments()
    if kind == "mac":
        added = mac_calendar.MacCalendar().add(
            draft.title, begin, finish, all_day=draft.all_day, repeat=draft.repeat, stop=stop,
            calendar_id=target.calendar_id if target is not None else "",
        )
        return Saved("mac", added.calendar, added.identifier, repeating=added.repeating)
    if kind != "google":
        raise CalendarError("This calendar connection is read-only.")
    google = _google()
    calendar = _primary(google, stop)
    if target is not None and target.calendar_id and (
        calendar.id != target.calendar_id or google.account_id != target.account_id
    ):
        raise CalendarError("The default Google calendar changed. Ask again to add this event.")
    times = EventDays(draft.day, draft.day + timedelta(days=1)) if draft.all_day else EventTimes(begin, finish, calendar.timezone)
    change = EventChange.new(google.account_id, calendar, draft.title, times, draft.repeat, request_id=request_id)
    created = google.apply(change, approved=True, stop=stop)
    identifier, etag = created.get("id"), created.get("etag")
    if not isinstance(identifier, str) or identifier != change.idempotency_id or not isinstance(etag, str) or not etag:
        raise CalendarError("Google did not verify this event. Check your calendar before trying again.")
    return Saved("google", calendar.name, identifier, calendar.id, etag, draft.repeat is not None, google.account_id)


def undo(saved: Saved, title: str, stop: Stop = None) -> None:
    """Remove an event Luma has just added."""
    if saved.kind == "mac":
        mac_calendar.MacCalendar().remove(mac_calendar.Added(saved.identifier, saved.calendar, saved.repeating), stop)
        return
    google = _google()
    calendar = next((item for item in google.calendars(stop) if item.id == saved.calendar_id), None)
    if calendar is None or not saved.etag or (saved.account_id and google.account_id != saved.account_id):
        raise CalendarError("That event can no longer be removed from here. Remove it in Google Calendar.")
    now = datetime.now().astimezone()
    event = Event(saved.identifier, calendar.id, title, now, now, saved.etag, False, True)
    google.apply(EventChange("delete", google.account_id, calendar, title, event=event), approved=True, stop=stop)


def new_event_page(draft: EventDraft) -> str:
    """Google Calendar's new-event page with the title and time filled in; nothing is saved until the user does."""
    if draft.all_day:
        dates = f"{draft.day:%Y%m%d}/{draft.day + timedelta(days=1):%Y%m%d}"
    else:
        begin, finish = draft.moments()
        dates = f"{begin.astimezone(UTC):%Y%m%dT%H%M%SZ}/{finish.astimezone(UTC):%Y%m%dT%H%M%SZ}"
    parameters = {"action": "TEMPLATE", "text": draft.title, "dates": dates}
    if draft.repeat is not None:
        parameters["recur"] = f"RRULE:FREQ={draft.repeat}"
    return f"{_GOOGLE_NEW_EVENT}?{urlencode(parameters)}"
