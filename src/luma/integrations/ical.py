"""Read-only Google Calendar through the calendar's secret address in iCal format.

Google Calendar shows each calendar's private iCal address under Settings → Integrate calendar.
Luma keeps that address in the system credential vault, downloads the feed when asked and expands
repeating events on this computer. It needs no Google Cloud project and cannot change events.
"""

from __future__ import annotations

import re
from collections.abc import Callable, Iterator
from dataclasses import dataclass, field
from datetime import UTC, date, datetime, time, timedelta, tzinfo
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from luma.integrations.credentials import read_secret, remove_secret, save_secret
from luma.integrations.google_calendar import Calendar, CalendarError, Event

Stop = Callable[[], bool] | None

LINK_SLOT = "google-calendar-ical"
# Google Calendar's settings, where "Secret address in iCal format" can be copied.
SETTINGS_URL = "https://calendar.google.com/calendar/u/0/r/settings"
CALENDAR_ID = "ical"
_ADDRESS = re.compile(
    r"https://calendar\.google\.com/calendar/ical/[A-Za-z0-9%._@+-]{3,300}/(?:private-[0-9a-f]{16,64}|public)/basic\.ics"
)
_FEED_LIMIT = 16 * 1024 * 1024
# Bounds for expanding one repeating event, so a malformed rule cannot run away.
_MAX_STEPS = 40_000
_MAX_EVENTS = 500
_DAYS = {"MO": 0, "TU": 1, "WE": 2, "TH": 3, "FR": 4, "SA": 5, "SU": 6}
_DURATION = re.compile(r"([+-])?P(?:(\d+)W)?(?:(\d+)D)?(?:T(?:(\d+)H)?(?:(\d+)M)?(?:(\d+)S)?)?")


def link_address(value: str) -> str:
    """The calendar's iCal address, or ValueError when the text is not one."""
    address = value.strip().strip("<>\"'")
    if address.startswith("webcal://"):
        address = "https://" + address.removeprefix("webcal://")
    if not _ADDRESS.fullmatch(address):
        raise ValueError(
            "Paste the “Secret address in iCal format” from Google Calendar's settings. "
            "It starts with https://calendar.google.com/calendar/ical/."
        )
    return address


def save_link(address: str) -> None:
    save_secret(LINK_SLOT, link_address(address))


def saved_link() -> str | None:
    return read_secret(LINK_SLOT)


def forget_link() -> None:
    remove_secret(LINK_SLOT)


@dataclass(slots=True)
class _Item:
    uid: str
    title: str
    start: date | datetime
    end: date | datetime
    rule: dict[str, str] = field(default_factory=dict)
    excluded: set[date | datetime] = field(default_factory=set)
    # For a changed occurrence of a repeating event: the start it replaces.
    replaces: date | datetime | None = None
    cancelled: bool = False


@dataclass(frozen=True, slots=True)
class Feed:
    name: str
    timezone: str
    items: tuple[_Item, ...]


def _unfold(text: str) -> list[str]:
    lines: list[str] = []
    for raw in text.replace("\r\n", "\n").replace("\r", "\n").split("\n"):
        if raw[:1] in (" ", "\t") and lines:
            lines[-1] += raw[1:]
        elif raw:
            lines.append(raw)
    return lines


def _property(line: str) -> tuple[str, dict[str, str], str]:
    head, _, value = line.partition(":")
    name, *parts = head.split(";")
    parameters = {}
    for part in parts:
        key, _, setting = part.partition("=")
        parameters[key.upper()] = setting.strip('"')
    return name.upper(), parameters, value


def _text(value: str) -> str:
    return re.sub(r"\\([nN,;\\])", lambda match: "\n" if match[1] in "nN" else match[1], value).strip()


def _zone(name: str, fallback: tzinfo) -> tzinfo:
    try:
        return ZoneInfo(name) if name else fallback
    except (ZoneInfoNotFoundError, ValueError):
        return fallback


def _moment(value: str, parameters: dict[str, str], zone: tzinfo) -> date | datetime:
    value = value.strip()
    if parameters.get("VALUE") == "DATE" or re.fullmatch(r"\d{8}", value):
        return datetime.strptime(value[:8], "%Y%m%d").date()
    moment = datetime.strptime(value.rstrip("Z")[:15], "%Y%m%dT%H%M%S")
    if value.endswith("Z"):
        return moment.replace(tzinfo=UTC)
    return moment.replace(tzinfo=_zone(parameters.get("TZID", ""), zone))


def _duration(value: str) -> timedelta:
    match = _DURATION.fullmatch(value.strip())
    if not match:
        raise ValueError("Invalid duration")
    weeks, days, hours, minutes, seconds = (int(part or 0) for part in match.groups()[1:])
    length = timedelta(weeks=weeks, days=days, hours=hours, minutes=minutes, seconds=seconds)
    return -length if match[1] == "-" else length


def parse(text: str, local: tzinfo | None = None) -> Feed:
    """Read the calendar name, its time zone and every event. Unreadable events are skipped."""
    local = local or datetime.now().astimezone().tzinfo or UTC
    lines = _unfold(text)
    if not lines or lines[0].strip().upper() != "BEGIN:VCALENDAR":
        raise CalendarError("Google returned something other than a calendar. Check the iCal address.")
    name, zone_name = "Google Calendar", ""
    for line in lines:
        key, _parameters, value = _property(line)
        if key == "X-WR-CALNAME" and value.strip():
            name = _text(value)[:200]
        elif key == "X-WR-TIMEZONE":
            zone_name = value.strip()
        elif key == "BEGIN" and value.upper() == "VEVENT":
            break
    zone = _zone(zone_name, local)
    items: list[_Item] = []
    current: dict[str, tuple[dict[str, str], str]] | None = None
    exdates: list[tuple[dict[str, str], str]] = []
    for line in lines:
        key, parameters, value = _property(line)
        if key == "BEGIN" and value.upper() == "VEVENT":
            current, exdates = {}, []
        elif key == "END" and value.upper() == "VEVENT" and current is not None:
            if (item := _item(current, exdates, zone)) is not None:
                items.append(item)
            current = None
        elif current is not None:
            if key == "EXDATE":
                exdates.append((parameters, value))
            elif key not in current:
                current[key] = (parameters, value)
    return Feed(name, zone_name or str(zone), tuple(items))


def _item(fields: dict[str, tuple[dict[str, str], str]], exdates, zone: tzinfo) -> _Item | None:
    try:
        start = _moment(fields["DTSTART"][1], fields["DTSTART"][0], zone)
        if "DTEND" in fields:
            end = _moment(fields["DTEND"][1], fields["DTEND"][0], zone)
        elif "DURATION" in fields:
            end = start + _duration(fields["DURATION"][1])
        else:
            end = start + timedelta(days=1) if not isinstance(start, datetime) else start
        if type(end) is not type(start) or end < start:
            end = start
        rule: dict[str, str] = {}
        if "RRULE" in fields:
            for part in fields["RRULE"][1].upper().split(";"):
                key, _, setting = part.partition("=")
                if key and setting:
                    rule[key] = setting
        excluded = {
            _moment(value, parameters, zone)
            for parameters, values in exdates for value in values.split(",") if value.strip()
        }
        replaces = _moment(fields["RECURRENCE-ID"][1], fields["RECURRENCE-ID"][0], zone) if "RECURRENCE-ID" in fields else None
    except (KeyError, ValueError, OverflowError):
        return None
    title = _text(fields.get("SUMMARY", ({}, ""))[1])[:200] or "Untitled event"
    uid = fields.get("UID", ({}, ""))[1].strip()[:1024]
    cancelled = fields.get("STATUS", ({}, ""))[1].strip().upper() == "CANCELLED"
    return _Item(uid, title, start, end, rule, excluded, replaces, cancelled)


def _nth_weekday(year: int, month: int, weekday: int, nth: int) -> date | None:
    if nth > 0:
        first = date(year, month, 1)
        day = first + timedelta(days=(weekday - first.weekday()) % 7 + 7 * (nth - 1))
    else:
        following = date(year + month // 12, month % 12 + 1, 1)
        last = following - timedelta(days=1)
        day = last - timedelta(days=(last.weekday() - weekday) % 7 + 7 * (-nth - 1))
    return day if day.month == month else None


def _shift(start: date | datetime, day: date) -> date | datetime:
    if isinstance(start, datetime):
        return start.replace(year=day.year, month=day.month, day=day.day)
    return day


def _candidates(start: date | datetime, rule: dict[str, str]) -> Iterator[date | datetime]:
    """Occurrence starts in order, beginning with the first. Supports Google Calendar's repeat options."""
    frequency = rule.get("FREQ", "")
    interval = max(1, int(rule.get("INTERVAL", "1") or 1))
    first = start.date() if isinstance(start, datetime) else start
    by_day = [part for part in rule.get("BYDAY", "").split(",") if part]
    if frequency == "DAILY":
        step = 0
        while True:
            yield _shift(start, first + timedelta(days=step * interval))
            step += 1
    elif frequency == "WEEKLY":
        weekdays = sorted({_DAYS[part[-2:]] for part in by_day if part[-2:] in _DAYS}) or [first.weekday()]
        week = first - timedelta(days=first.weekday())
        while True:
            for weekday in weekdays:
                day = week + timedelta(days=weekday)
                if day >= first:
                    yield _shift(start, day)
            week += timedelta(weeks=interval)
    elif frequency == "MONTHLY":
        year, month = first.year, first.month
        while True:
            days: list[date] = []
            for part in by_day:
                match = re.fullmatch(r"([+-]?\d)?(MO|TU|WE|TH|FR|SA|SU)", part)
                if match and (found := _nth_weekday(year, month, _DAYS[match[2]], int(match[1] or 1))) is not None:
                    days.append(found)
            if not by_day:
                for value in rule.get("BYMONTHDAY", str(first.day)).split(","):
                    try:
                        days.append(date(year, month, int(value)))
                    except ValueError:
                        continue
            for day in sorted(days):
                if day >= first:
                    yield _shift(start, day)
            month += interval
            year, month = year + (month - 1) // 12, (month - 1) % 12 + 1
    elif frequency == "YEARLY":
        year = first.year
        while True:
            try:
                yield _shift(start, first.replace(year=year))
            except ValueError:
                pass
            year += interval
    else:
        yield start


def _starts(item: _Item, until: datetime, zone: tzinfo) -> Iterator[date | datetime]:
    if not item.rule:
        yield item.start
        return
    count = int(item.rule["COUNT"]) if item.rule.get("COUNT", "").isdigit() else None
    last = None
    if limit := item.rule.get("UNTIL"):
        try:
            last = _moment(limit, {}, zone)
        except ValueError:
            last = None
    # COUNT includes occurrences that EXDATE later removes.
    for step, candidate in enumerate(_candidates(item.start, item.rule)):
        if step >= _MAX_STEPS or _as_moment(candidate, zone) >= until:
            return
        if last is not None and _as_moment(candidate, zone) > _as_moment(last, zone):
            return
        if count is not None and step >= count:
            return
        if candidate not in item.excluded:
            yield candidate


def _length(item: _Item) -> timedelta:
    start, end = item.start, item.end
    if isinstance(start, datetime) and isinstance(end, datetime):
        return end - start
    if not isinstance(start, datetime) and not isinstance(end, datetime):
        return end - start
    return timedelta()


def _as_moment(value: date | datetime, zone: tzinfo) -> datetime:
    return value if isinstance(value, datetime) else datetime.combine(value, time(), zone)


def occurrences(feed: Feed, start: datetime, end: datetime, query: str = "", local: tzinfo | None = None) -> tuple[Event, ...]:
    """Events overlapping [start, end), with repeating events expanded and changed occurrences applied."""
    zone = _zone(feed.timezone, local or start.tzinfo or UTC)
    changed = {(item.uid, _as_moment(item.replaces, zone)) for item in feed.items if item.replaces is not None}
    needle = query.strip().casefold()
    found: list[tuple[datetime, Event]] = []
    for index, item in enumerate(feed.items):
        if item.cancelled or needle and needle not in item.title.casefold():
            continue
        length = _length(item)
        for begin in _starts(item, end, zone):
            if item.replaces is None and item.rule and (item.uid, _as_moment(begin, zone)) in changed:
                continue
            finish = begin + length
            opens, closes = _as_moment(begin, zone), _as_moment(finish, zone)
            # An event overlaps the window; one without length counts when it starts inside it.
            if not (opens < end and (closes > start if closes > opens else opens >= start)):
                continue
            key = f"{item.uid or index}:{opens.isoformat()}"
            found.append((opens, Event(key, CALENDAR_ID, item.title, begin, finish, "", bool(item.rule or item.replaces),
                                       False)))
            if len(found) >= _MAX_EVENTS * 4:
                break
    found.sort(key=lambda pair: pair[0])
    return tuple(event for _opens, event in found[:_MAX_EVENTS])


class ICalCalendar:
    """The same reads as GoogleCalendar, from the calendar's secret iCal address."""

    can_write = False

    def __init__(self, address: str) -> None:
        self.address = link_address(address)
        self.account_id = ""
        self._feed: Feed | None = None

    def _download(self, stop: Stop) -> Feed:
        from luma.web.network import FetchError, fetch

        try:
            response = fetch(self.address, stop=stop, accept=frozenset({"text/calendar", "text/plain"}),
                             limit=_FEED_LIMIT, follow=False, timeout=8.0)
        except FetchError as error:
            raise CalendarError(
                "Could not download your calendar. Check the connection, or copy the iCal address again "
                "if you reset it in Google Calendar."
            ) from error
        return parse(response.body.decode(response.charset, errors="replace"))

    def calendars(self, stop: Stop = None) -> tuple[Calendar, ...]:
        self._feed = self._download(stop)
        return (Calendar(CALENDAR_ID, self._feed.name, self._feed.timezone, True, False),)

    def events(
        self, calendar_id: str, start: datetime, end: datetime, query: str = "", *, stop: Stop = None,
    ) -> tuple[Event, ...]:
        if calendar_id != CALENDAR_ID:
            raise CalendarError("Select the connected calendar.")
        if start.utcoffset() is None or end.utcoffset() is None or end <= start:
            raise CalendarError("Choose a valid date range.")
        feed = self._feed or self._download(stop)
        return occurrences(feed, start, end, query)
