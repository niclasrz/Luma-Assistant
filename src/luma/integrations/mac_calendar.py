"""The calendars in this Mac's Calendar app, read and written through EventKit.

Google, iCloud, Exchange and other accounts added under System Settings › Internet Accounts all
appear here, so Luma can read them and add events without a Google Cloud project. macOS asks
once for calendar access; nothing leaves this computer except through the accounts' own sync.
"""

from __future__ import annotations

import sys
import threading
from collections.abc import Callable
from dataclasses import dataclass
from datetime import date, datetime, time, timedelta
from importlib import import_module
from typing import Any, Literal

from luma.integrations.google_calendar import Calendar, CalendarError, Event

Stop = Callable[[], bool] | None
Repeat = Literal["DAILY", "WEEKLY"]

CALENDAR_ID_ALL = "mac-all"
# System Settings pages for adding an account and for calendar access.
ACCOUNTS_URL = "x-apple.systempreferences:com.apple.Internet-Accounts-Settings.extension"
PRIVACY_URL = "x-apple.systempreferences:com.apple.preference.security?Privacy_Calendars"
# EKAuthorizationStatus
_NOT_DETERMINED, _RESTRICTED, _DENIED, _FULL_ACCESS, _WRITE_ONLY = 0, 1, 2, 3, 4
_ACCESS_WAIT_SECONDS = 120.0


class AccessDenied(CalendarError):
    """Calendar access is off for Luma in System Settings."""


def available() -> bool:
    return sys.platform == "darwin"


def _kit() -> Any:
    return import_module("EventKit")


def _ns_date(moment: datetime) -> Any:
    return import_module("Foundation").NSDate.dateWithTimeIntervalSince1970_(moment.timestamp())


def _moment(value: Any) -> datetime:
    return datetime.fromtimestamp(float(value.timeIntervalSince1970())).astimezone()


@dataclass(frozen=True, slots=True)
class Added:
    """An event Luma saved, so it can be removed again with Undo."""

    identifier: str
    calendar: str
    repeating: bool


class MacCalendar:
    """Read every calendar in Calendar and add events to the default calendar for new events."""

    account_id = "This Mac"
    can_write = True

    def __init__(self, kit: Any = None, store: Any = None) -> None:
        self._kit = kit
        self._store = store
        self._calendars: dict[str, Any] = {}

    @property
    def kit(self) -> Any:
        if self._kit is None:
            self._kit = _kit()
        return self._kit

    @property
    def store(self) -> Any:
        if self._store is None:
            self._store = self.kit.EKEventStore.alloc().init()
        return self._store

    def status(self) -> int:
        return int(self.kit.EKEventStore.authorizationStatusForEntityType_(self.kit.EKEntityTypeEvent))

    def request_access(self, stop: Stop = None) -> None:
        """Ask macOS for full calendar access once; raise AccessDenied when it is off."""
        state = self.status()
        if state == _FULL_ACCESS:
            return
        if state in (_DENIED, _RESTRICTED, _WRITE_ONLY):
            raise AccessDenied(
                "Calendar access for Luma is off. Turn it on in System Settings › Privacy & Security › Calendars."
            )
        answered = threading.Event()
        result: list[bool] = []

        def handler(granted: bool, _error: object) -> None:
            result.append(bool(granted))
            answered.set()

        store = self.store
        if hasattr(store, "requestFullAccessToEventsWithCompletion_"):
            store.requestFullAccessToEventsWithCompletion_(handler)
        else:
            store.requestAccessToEntityType_completion_(self.kit.EKEntityTypeEvent, handler)
        waited = 0.0
        while not answered.wait(0.25):
            waited += 0.25
            if (stop is not None and stop()) or waited >= _ACCESS_WAIT_SECONDS:
                raise InterruptedError("Calendar access was not answered.")
        if not result or not result[0]:
            raise AccessDenied("Calendar access was not allowed. You can turn it on in System Settings › Privacy & "
                               "Security › Calendars.")
        # A store made before access was granted sees no calendars; start a fresh one.
        self._store = None

    def _event_calendars(self) -> list[Any]:
        return list(self.store.calendarsForEntityType_(self.kit.EKEntityTypeEvent) or [])

    def calendars(self, stop: Stop = None) -> tuple[Calendar, ...]:
        self.request_access(stop)
        self.store.refreshSourcesIfNecessary()
        found = {}
        default = self.store.defaultCalendarForNewEvents()
        default_id = str(default.calendarIdentifier()) if default is not None else ""
        for item in self._event_calendars():
            identifier = str(item.calendarIdentifier())
            found[identifier] = item
        self._calendars = found
        listed = [Calendar(CALENDAR_ID_ALL, "All calendars", "", True, False)]
        listed += [
            Calendar(identifier, self._label(item), "", identifier == default_id, bool(item.allowsContentModifications()))
            for identifier, item in found.items()
        ]
        return tuple(listed)

    @staticmethod
    def _label(item: Any) -> str:
        title = str(item.title() or "Calendar")[:120]
        source = item.source()
        account = str(source.title() or "") if source is not None else ""
        return f"{title} · {account}" if account and account != title else title

    def accounts(self, stop: Stop = None) -> tuple[str, ...]:
        """The accounts that hold calendars, such as “iCloud” or a Google address."""
        self.request_access(stop)
        names: list[str] = []
        for item in self._event_calendars():
            source = item.source()
            name = str(source.title() or "") if source is not None else ""
            if name and name not in names:
                names.append(name)
        return tuple(names)

    def events(
        self, calendar_id: str, start: datetime, end: datetime, query: str = "", *, stop: Stop = None,
    ) -> tuple[Event, ...]:
        self.request_access(stop)
        if start.utcoffset() is None or end.utcoffset() is None or end <= start:
            raise CalendarError("Choose a valid date range.")
        if not self._calendars:
            self.calendars(stop)
        chosen = None if calendar_id in ("", CALENDAR_ID_ALL) else [self._calendars[calendar_id]] \
            if calendar_id in self._calendars else None
        if calendar_id not in ("", CALENDAR_ID_ALL) and chosen is None:
            raise CalendarError("Select a calendar from this Mac.")
        predicate = self.store.predicateForEventsWithStartDate_endDate_calendars_(_ns_date(start), _ns_date(end), chosen)
        needle = query.strip().casefold()
        events = []
        for item in list(self.store.eventsMatchingPredicate_(predicate) or []):
            if stop is not None and stop():
                raise InterruptedError("Calendar read cancelled.")
            if int(item.status()) == 3:  # EKEventStatusCanceled
                continue
            title = str(item.title() or "").strip() or "Untitled event"
            if needle and needle not in title.casefold():
                continue
            events.append(self._event(item, title))
        events.sort(key=lambda event: (_sort_key(event.start), event.title.casefold()))
        return tuple(events)

    @staticmethod
    def _event(item: Any, title: str) -> Event:
        begin, finish = _moment(item.startDate()), _moment(item.endDate())
        start: date | datetime = begin
        end: date | datetime = finish
        if bool(item.isAllDay()):
            # EventKit ends an all-day event at 23:59:59 of its last day; Luma uses the next midnight.
            start = begin.date()
            end = (finish - timedelta(seconds=1)).date() + timedelta(days=1)
            end = max(end, start + timedelta(days=1))
        calendar = item.calendar()
        calendar_id = str(calendar.calendarIdentifier()) if calendar is not None else ""
        return Event(
            str(item.eventIdentifier() or ""), calendar_id, title[:200], start, end, "",
            bool(item.hasRecurrenceRules()), False,
        )

    def writable_name(self, stop: Stop = None) -> str:
        return self.writable_target(stop)[1]

    def writable_target(self, stop: Stop = None) -> tuple[str, str]:
        """The identifier and label of the configured default for new events."""
        self.request_access(stop)
        calendar = self.store.defaultCalendarForNewEvents()
        if calendar is None or not bool(calendar.allowsContentModifications()):
            raise CalendarError("Calendar has no default calendar for new events. Choose one in Calendar › Settings.")
        return str(calendar.calendarIdentifier()), self._label(calendar)

    def add(self, title: str, start: datetime, end: datetime, *, all_day: bool, repeat: Repeat | None = None,
            stop: Stop = None, calendar_id: str = "") -> Added:
        self.request_access(stop)
        if not title.strip() or len(title) > 160 or end <= start:
            raise CalendarError("Enter a title and a later end time.")
        kit, store = self.kit, self.store
        calendar = store.defaultCalendarForNewEvents()
        if calendar is None or not bool(calendar.allowsContentModifications()):
            raise CalendarError("Calendar has no default calendar for new events. Choose one in Calendar › Settings.")
        if calendar_id and str(calendar.calendarIdentifier()) != calendar_id:
            raise CalendarError("The default calendar changed. Ask again to add this event.")
        event = kit.EKEvent.eventWithEventStore_(store)
        event.setTitle_(title.strip())
        event.setCalendar_(calendar)
        event.setAllDay_(all_day)
        if all_day:
            first = datetime.combine(start.date(), time()).astimezone()
            event.setStartDate_(_ns_date(first))
            event.setEndDate_(_ns_date(datetime.combine(end.date(), time()).astimezone() - timedelta(seconds=1)))
        else:
            event.setStartDate_(_ns_date(start))
            event.setEndDate_(_ns_date(end))
        if repeat is not None:
            frequency = kit.EKRecurrenceFrequencyDaily if repeat == "DAILY" else kit.EKRecurrenceFrequencyWeekly
            event.addRecurrenceRule_(kit.EKRecurrenceRule.alloc().initRecurrenceWithFrequency_interval_end_(frequency, 1, None))
        if stop is not None and stop():
            raise InterruptedError("Calendar change cancelled.")
        saved, error = store.saveEvent_span_commit_error_(event, kit.EKSpanThisEvent, True, None)
        if not saved:
            reason = str(error.localizedDescription()) if error is not None else "Calendar did not save the event."
            raise CalendarError(reason)
        identifier = str(event.eventIdentifier() or "")
        if not identifier:
            raise CalendarError("Calendar did not verify this event. Check your calendar before trying again.")
        return Added(identifier, self._label(calendar), repeat is not None)

    def remove(self, added: Added, stop: Stop = None) -> None:
        self.request_access(stop)
        kit, store = self.kit, self.store
        event = store.eventWithIdentifier_(added.identifier) if added.identifier else None
        if event is None:
            raise CalendarError("That event is no longer in Calendar.")
        span = kit.EKSpanFutureEvents if added.repeating else kit.EKSpanThisEvent
        removed, error = store.removeEvent_span_commit_error_(event, span, True, None)
        if not removed:
            reason = str(error.localizedDescription()) if error is not None else "Calendar did not remove the event."
            raise CalendarError(reason)


def _sort_key(value: date | datetime) -> datetime:
    if isinstance(value, datetime):
        return value
    return datetime.combine(value, time()).astimezone()
