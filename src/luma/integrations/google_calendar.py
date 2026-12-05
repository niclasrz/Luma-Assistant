"""Typed Google Calendar reads and confirmed mutations for owned calendars."""

import re
import time
import uuid
from collections.abc import Callable, Iterator
from dataclasses import dataclass
from datetime import date, datetime
from typing import Literal
from urllib.parse import quote, urlencode

from luma.integrations.google_oauth import GoogleConnection, access_token
from luma.integrations.http import HttpError, check_cancel, request_object

_API = "https://www.googleapis.com/calendar/v3"
Stop = Callable[[], bool] | None


class CalendarError(RuntimeError):
    """An invalid, ambiguous or unavailable Calendar operation."""


@dataclass(frozen=True, slots=True)
class Calendar:
    id: str
    name: str
    timezone: str
    primary: bool
    owned: bool
    # Shown in Google Calendar's own list; Luma's answers read only these.
    selected: bool = True


@dataclass(frozen=True, slots=True)
class Event:
    id: str
    calendar_id: str
    title: str
    start: date | datetime
    end: date | datetime
    etag: str
    recurring: bool
    can_edit: bool


def _event_time(value: object) -> date | datetime:
    if isinstance(value, dict):
        timestamp = value.get("dateTime")
        day = value.get("date")
        if isinstance(timestamp, str):
            parsed = datetime.fromisoformat(timestamp)
            if parsed.utcoffset() is not None:
                return parsed
        if isinstance(day, str):
            return date.fromisoformat(day)
    raise ValueError("Invalid Calendar time.")


@dataclass(frozen=True, slots=True)
class EventTimes:
    start: datetime
    end: datetime
    timezone: str

    def payload(self) -> dict[str, object]:
        if self.start.utcoffset() is None or self.end.utcoffset() is None or self.end <= self.start:
            raise CalendarError("Choose a valid start and later end time with a time zone.")
        if not re.fullmatch(r"[a-zA-Z0-9_+/-]{1,100}", self.timezone):
            raise CalendarError("Choose a valid time zone.")
        return {
            "start": {"dateTime": self.start.isoformat(), "timeZone": self.timezone},
            "end": {"dateTime": self.end.isoformat(), "timeZone": self.timezone},
        }


@dataclass(frozen=True, slots=True)
class EventDays:
    """An all-day event; the end day is the first day after it."""

    start: date
    end: date

    def payload(self) -> dict[str, object]:
        if self.end <= self.start:
            raise CalendarError("Choose a later end day.")
        return {"start": {"date": self.start.isoformat()}, "end": {"date": self.end.isoformat()}}


@dataclass(frozen=True, slots=True)
class EventChange:
    action: Literal["create", "reschedule", "delete"]
    account_id: str
    calendar: Calendar
    title: str
    times: EventTimes | EventDays | None = None
    event: Event | None = None
    recurrence: Literal["DAILY", "WEEKLY"] | None = None
    idempotency_id: str = ""

    @classmethod
    def new(
        cls, account_id: str, calendar: Calendar, title: str, times: EventTimes | EventDays,
        recurrence: Literal["DAILY", "WEEKLY"] | None = None, *, request_id: str = "",
    ) -> "EventChange":
        return cls("create", account_id, calendar, title, times,
                   recurrence=recurrence, idempotency_id=request_id or uuid.uuid4().hex)


class GoogleCalendar:
    def __init__(self, connection: GoogleConnection) -> None:
        self.connection = connection
        self.account_id = ""
        self._calendars: dict[str, Calendar] = {}
        self._token = ""
        self._expires = 0.0

    @property
    def can_write(self) -> bool:
        return self.connection.can_write

    def _request(
        self, method: str, url: str, *, body: dict[str, object] | None = None, etag: str = "",
        stop: Stop = None,
    ) -> dict:
        check_cancel(stop)
        for attempt in range(2):
            if not self._token or time.monotonic() >= self._expires:
                self._token, self._expires = access_token(self.connection, stop)
            headers = {"Authorization": f"Bearer {self._token}"}
            if etag:
                headers["If-Match"] = etag
            try:
                return request_object(method, url, headers=headers, body=body, stop_requested=stop)
            except HttpError as error:
                if error.status == 401 and not attempt:
                    self._token = ""
                    continue
                if error.status in (409, 412):
                    raise CalendarError("The calendar changed. Reload it before attempting the change again.") from error
                if error.status in (403, 404):
                    raise CalendarError("Google denied access or the selected calendar or event no longer exists.") from error
                raise
        raise CalendarError("Google Calendar did not accept the current connection.")

    def _items(self, path: str, filters: dict[str, str], stop: Stop) -> Iterator[dict]:
        token = ""
        for _ in range(10):
            query = {**filters, "pageToken": token} if token else filters
            result = self._request("GET", _API + path + "?" + urlencode(query), stop=stop)
            items = result.get("items", [])
            if not isinstance(items, list):
                raise CalendarError("Google sent an unreadable calendar list.")
            yield from (item for item in items if isinstance(item, dict))
            next_page = result.get("nextPageToken")
            if not isinstance(next_page, str) or not next_page:
                return
            token = next_page
        raise CalendarError("Too many results. Use a smaller date range or a more specific search.")

    def calendars(self, stop: Stop = None) -> tuple[Calendar, ...]:
        calendars = {}
        for item in self._items("/users/me/calendarList", {"maxResults": "100", "showHidden": "false"}, stop):
            identifier = item.get("id")
            if not isinstance(identifier, str) or not 0 < len(identifier) <= 1024:
                continue
            name = item.get("summaryOverride") or item.get("summary")
            timezone = item.get("timeZone")
            calendars[identifier] = Calendar(
                identifier, name[:200] if isinstance(name, str) else identifier,
                timezone if isinstance(timezone, str) else "UTC",
                item.get("primary") is True, item.get("accessRole") == "owner",
                item.get("selected") is True or item.get("primary") is True,
            )
        self._calendars = calendars
        self.account_id = next((calendar.id for calendar in calendars.values() if calendar.primary), "")
        return tuple(calendars.values())

    def events(
        self, calendar_id: str, start: datetime, end: datetime, query: str = "", *, stop: Stop = None,
    ) -> tuple[Event, ...]:
        if calendar_id not in self._calendars:
            raise CalendarError("Select a calendar from the connected account.")
        if start.utcoffset() is None or end.utcoffset() is None or end <= start:
            raise CalendarError("Choose a valid date range.")
        parameters = {
            "singleEvents": "true", "orderBy": "startTime", "maxResults": "100",
            "timeMin": start.isoformat(), "timeMax": end.isoformat(),
            "fields": "nextPageToken,items(id,summary,start,end,etag,status,recurringEventId,attendees,attendeesOmitted,eventType)",
        }
        if query.strip():
            parameters["q"] = query.strip()[:150]
        path = f"/calendars/{quote(calendar_id, safe='')}/events"
        return tuple(
            event for item in self._items(path, parameters, stop)
            if (event := self._parse_event(calendar_id, item)) is not None
        )

    @staticmethod
    def _parse_event(calendar_id: str, item: dict) -> Event | None:
        identifier, etag = item.get("id"), item.get("etag")
        if not isinstance(identifier, str) or item.get("status") == "cancelled":
            return None
        try:
            start, end = _event_time(item.get("start")), _event_time(item.get("end"))
        except ValueError:
            return None
        title = item.get("summary")
        return Event(
            identifier, calendar_id, title[:200] if isinstance(title, str) and title else "Untitled event",
            start, end, etag if isinstance(etag, str) else "", bool(item.get("recurringEventId")),
            not item.get("attendees") and not item.get("attendeesOmitted") and item.get("eventType", "default") == "default",
        )

    def apply(self, change: EventChange, *, approved: bool, stop: Stop = None) -> dict:
        """Apply an approved change; for a new event, return Google's copy with its id and etag."""
        if not approved:
            raise CalendarError("Confirm the event change before applying it.")
        calendar = self._calendars.get(change.calendar.id)
        if not (
            self.connection.can_write and self.account_id and change.account_id == self.account_id
            and calendar is not None and calendar == change.calendar and calendar.owned
        ):
            raise CalendarError("This account has no approved write access to the selected calendar.")
        base = f"{_API}/calendars/{quote(calendar.id, safe='')}/events"
        if change.action == "create":
            if (
                not change.title.strip() or len(change.title) > 160 or change.times is None
                or not re.fullmatch(r"[0-9a-f]{32}", change.idempotency_id)
                or change.recurrence not in (None, "DAILY", "WEEKLY")
            ):
                raise CalendarError("Enter a title, time and supported recurrence.")
            body = {"summary": change.title.strip(), "id": change.idempotency_id, **change.times.payload()}
            if change.recurrence is not None:
                body["recurrence"] = [f"RRULE:FREQ={change.recurrence}"]
            return self._request("POST", base + "?sendUpdates=none", body=body, stop=stop)
        event = change.event
        if event is None or event.calendar_id != calendar.id or not event.etag or not event.can_edit:
            raise CalendarError("Select an editable event without guests in the approved calendar.")
        url = f"{base}/{quote(event.id, safe='')}?sendUpdates=none"
        if change.action == "delete":
            return self._request("DELETE", url, etag=event.etag, stop=stop)
        if change.action == "reschedule" and isinstance(change.times, EventTimes) and isinstance(event.start, datetime):
            return self._request("PATCH", url, body=change.times.payload(), etag=event.etag, stop=stop)
        raise CalendarError("Only timed events can be rescheduled here.")
