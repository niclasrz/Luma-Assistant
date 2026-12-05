"""Short answers about the calendar: a day, a week, the next event or free time.

Each answer starts with a headline such as “Today, Thu 3 Dec · 3 events”, then one line per
event or day, then at most a few notes: what is next, overlaps, days without a break and the
longest free stretches. The card for the Dynamic Island repeats the headline and three rows.
"""

from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass
from datetime import date, datetime, time, timedelta

from luma.agenda.request import AgendaQuery, EventDraft
from luma.core.presentation import ResultCard
from luma.integrations.google_calendar import Event

# Free time is looked for within these hours.
DAY_START, DAY_END = time(9), time(18)
_MAX_LINES = 8
_EN_DAYS = ("Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun")
_EN_FULL = ("Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday", "Sunday")
_EN_MONTHS = ("Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec")
_DE_DAYS = ("Mo", "Di", "Mi", "Do", "Fr", "Sa", "So")
_DE_FULL = ("Montag", "Dienstag", "Mittwoch", "Donnerstag", "Freitag", "Samstag", "Sonntag")
_DE_MONTHS = ("Jan", "Feb", "März", "Apr", "Mai", "Juni", "Juli", "Aug", "Sep", "Okt", "Nov", "Dez")
_WORDS = {
    "today": ("Today", "Heute"), "tomorrow": ("Tomorrow", "Morgen"), "event": ("event", "Termin"),
    "events": ("events", "Termine"), "nothing": ("nothing planned", "nichts geplant"), "free": ("free", "frei"),
    "all day": ("All day", "Ganztägig"), "next": ("Next", "Als Nächstes"), "now": ("Now", "Jetzt"),
    "until": ("until", "bis"), "more": ("more", "weitere"), "week": ("Your week", "Deine Woche"),
    "next week": ("Next week", "Nächste Woche"), "weekend": ("This weekend", "Dieses Wochenende"),
    "done": ("Nothing else today.", "Heute steht nichts mehr an."), "at": ("at", "um"),
    "busiest": ("Busiest", "Am vollsten"), "overlap": ("Overlap", "Überschneidung"),
    "no break": ("No break", "Ohne Pause"), "focus": ("Free for focus", "Frei für Fokuszeit"),
    "none soon": ("Nothing on your calendar in the next 30 days.", "In den nächsten 30 Tagen steht nichts an."),
    "block": ("Say “block focus time {day} morning” to reserve it.",
              "Sag „blocke Fokuszeit {day} vormittag“, um sie zu reservieren."),
    "yes free": ("Yes, you're free {when}.", "Ja, {when} bist du frei."),
    "no free": ("No, {when} you have {what}.", "Nein, {when} hast du {what}."),
    "free at": ("You're free {spans}.", "Frei: {spans}."), "fully booked": ("No free time between 09:00 and 18:00.",
                                                                          "Zwischen 09:00 und 18:00 ist nichts frei."),
    "whole day free": ("{day} is free.", "{day} ist frei."), "free time": ("Free time", "Freie Zeit"),
    "in": ("in", "in"), "and": ("and", "und"), "then": ("then", "dann"),
}


def _w(key: str, german: bool) -> str:
    return _WORDS[key][1 if german else 0]


def short_day(day: date, german: bool = False) -> str:
    """“Thu 3 Dec”, or “Do 3. Dez” in German."""
    if german:
        return f"{_DE_DAYS[day.weekday()]} {day.day}. {_DE_MONTHS[day.month - 1]}"
    return f"{_EN_DAYS[day.weekday()]} {day.day} {_EN_MONTHS[day.month - 1]}"


def _weekday(day: date, german: bool) -> str:
    return (_DE_FULL if german else _EN_FULL)[day.weekday()]


def _relative(day: date, today: date, german: bool) -> str:
    if day == today:
        return _w("today", german)
    if day == today + timedelta(days=1):
        return _w("tomorrow", german)
    return _weekday(day, german)


def _headline_day(day: date, today: date, german: bool) -> str:
    relative = _relative(day, today, german)
    if german:
        return f"{relative}, {day.day}. {_DE_MONTHS[day.month - 1]}"
    return f"{relative}, {short_day(day)}" if relative in ("Today", "Tomorrow") else f"{relative}, {day.day} {_EN_MONTHS[day.month - 1]}"


def _count(number: int, german: bool) -> str:
    return f"{number} {_w('event' if number == 1 else 'events', german)}"


def _hm(moment: datetime | time) -> str:
    return f"{moment.hour:02d}:{moment.minute:02d}"


def _span(start: datetime | time, end: datetime | time) -> str:
    return f"{_hm(start)}–{_hm(end)}"


@dataclass(frozen=True, slots=True)
class Item:
    """An event in local time. An all-day event runs from midnight to midnight."""

    title: str
    start: datetime
    end: datetime
    all_day: bool


def _local(value: date | datetime) -> datetime:
    if isinstance(value, datetime):
        return value.astimezone()
    return datetime.combine(value, time()).astimezone()


def items(events: Iterable[Event]) -> list[Item]:
    """Local, sorted and without duplicates that two calendars may share."""
    seen: set[tuple[str, datetime]] = set()
    found = []
    for event in events:
        start, end = _local(event.start), _local(event.end)
        if end <= start:
            end = start + (timedelta(days=1) if not isinstance(event.start, datetime) else timedelta(minutes=1))
        key = (event.title.casefold(), start)
        if key in seen:
            continue
        seen.add(key)
        found.append(Item(event.title, start, end, not isinstance(event.start, datetime)))
    found.sort(key=lambda item: (not item.all_day, item.start, item.title.casefold()))
    return found


def _bounds(day: date) -> tuple[datetime, datetime]:
    return datetime.combine(day, time()).astimezone(), datetime.combine(day + timedelta(days=1), time()).astimezone()


def on_day(found: list[Item], day: date) -> list[Item]:
    begin, finish = _bounds(day)
    return [item for item in found if item.start < finish and item.end > begin]


def _whole_day(item: Item, day: date) -> bool:
    begin, finish = _bounds(day)
    return item.all_day or (item.start <= begin and item.end >= finish)


def _line(item: Item, day: date, german: bool) -> str:
    if _whole_day(item, day):
        return f"{_w('all day', german)} · {item.title}"
    begin, finish = _bounds(day)
    if item.start < begin:
        return f"{_w('until', german)} {_hm(item.end)} · {item.title}"
    end = item.end if item.end <= finish else finish - timedelta(minutes=1)
    return f"{_span(item.start, end)} {item.title}"


def _in(minutes: int, german: bool) -> str:
    if minutes < 60:
        return f"{_w('in', german)} {max(minutes, 1)} min"
    hours, rest = divmod(minutes, 60)
    return f"{_w('in', german)} {hours} h" + (f" {rest} min" if rest else "")


def _upcoming(found: list[Item], now: datetime) -> tuple[Item | None, Item | None]:
    """The timed event happening now, if any, and the next timed one."""
    timed = [item for item in found if not item.all_day]
    current = next((item for item in timed if item.start <= now < item.end), None)
    following = next((item for item in timed if item.start > now), None)
    return current, following


def _next_note(found: list[Item], now: datetime, german: bool) -> str:
    current, following = _upcoming(on_day(found, now.date()), now)
    if current is not None:
        note = f"{_w('now', german)}: {current.title} {_w('until', german)} {_hm(current.end)}"
        if following is not None:
            note += f", {_w('then', german)} {following.title} {_w('at', german)} {_hm(following.start)}"
        return note
    if following is not None:
        minutes = int((following.start - now).total_seconds() // 60)
        when = f" ({_in(minutes, german)})" if minutes < 6 * 60 else ""
        return f"{_w('next', german)}: {following.title} {_w('at', german)} {_hm(following.start)}{when}"
    return _w("done", german)


@dataclass(frozen=True, slots=True)
class Answer:
    text: str
    card: ResultCard


def _limit(lines: list[str], german: bool) -> list[str]:
    if len(lines) <= _MAX_LINES:
        return lines
    hidden = len(lines) - (_MAX_LINES - 1)
    return lines[:_MAX_LINES - 1] + [f"+{hidden} {_w('more', german)}"]


def _later(found: list[Item], after: datetime, german: bool, today: date) -> str:
    following = next((item for item in found if item.start >= after), None)
    if following is None:
        return ""
    day = following.start.date()
    when = _relative(day, today, german) if day <= today + timedelta(days=1) else short_day(day, german)
    clock = "" if following.all_day else f" {_w('at', german)} {_hm(following.start)}"
    return f"{_w('next', german)}: {following.title}, {when}{clock}"


def day_answer(query: AgendaQuery, events: Iterable[Event], now: datetime) -> Answer:
    german = query.german
    found = items(events)
    today = now.date()
    day = query.first
    listed = on_day(found, day)
    headline = _headline_day(day, today, german)
    if not listed:
        text = f"{headline} · {_w('nothing', german)}"
        note = _later(found, _bounds(day)[1], german, today)
        lines = [text] + ([note] if note else [])
        return Answer("\n".join(lines), ResultCard(f"{headline} · {_w('free', german)}", tuple(lines[1:2])))
    lines = _limit([_line(item, day, german) for item in listed], german)
    if day == today:
        lines.append(_next_note(found, now, german))
    if query.plan:
        lines += _day_notes(listed, day, german)
    title = f"{headline} · {_count(len(listed), german)}"
    return Answer("\n".join([title, *lines]), ResultCard(title, tuple(lines[:3])))


def _overlaps(listed: list[Item]) -> list[tuple[Item, Item]]:
    timed = [item for item in listed if not item.all_day]
    pairs = []
    for index, first in enumerate(timed):
        for second in timed[index + 1:]:
            if second.start >= first.end:
                break
            pairs.append((first, second))
    return pairs


def free_spans(listed: list[Item], day: date, start: time = DAY_START, end: time = DAY_END) -> list[tuple[datetime, datetime]]:
    """Free stretches of at least 30 minutes between start and end on a day."""
    begin = datetime.combine(day, start).astimezone()
    finish = datetime.combine(day, end).astimezone()
    if any(_whole_day(item, day) and not item.all_day for item in listed):
        return []
    busy = sorted((max(item.start, begin), min(item.end, finish)) for item in listed
                  if not item.all_day and item.start < finish and item.end > begin)
    spans, cursor = [], begin
    for busy_start, busy_end in busy:
        if busy_start - cursor >= timedelta(minutes=30):
            spans.append((cursor, busy_start))
        cursor = max(cursor, busy_end)
    if finish - cursor >= timedelta(minutes=30):
        spans.append((cursor, finish))
    return spans


def _no_break(listed: list[Item]) -> tuple[datetime, datetime] | None:
    """A stretch of three or more events with less than ten minutes between them, lasting three hours or more."""
    best: tuple[datetime, datetime] | None = None
    run: tuple[datetime, datetime] | None = None
    count = 0
    for item in (item for item in listed if not item.all_day):
        if run is not None and item.start - run[1] < timedelta(minutes=10):
            run, count = (run[0], max(run[1], item.end)), count + 1
        else:
            run, count = (item.start, item.end), 1
        length = run[1] - run[0]
        if count >= 3 and length >= timedelta(hours=3) and (best is None or length > best[1] - best[0]):
            best = run
    return best


def _day_notes(listed: list[Item], day: date, german: bool) -> list[str]:
    notes = []
    for first, second in _overlaps(listed)[:2]:
        notes.append(f"{_w('overlap', german)}: {_hm(second.start)} · {first.title} {_w('and', german)} {second.title}")
    if (stretch := _no_break(listed)) is not None:
        notes.append(f"{_w('no break', german)}: {_span(*stretch)}")
    spans = free_spans(listed, day)
    if spans:
        notes.append(f"{_w('free time', german)}: " + ", ".join(_span(*span) for span in spans[:3]))
    return notes


def _week_title(query: AgendaQuery, german: bool) -> str:
    key = {"next week": "next week", "weekend": "weekend"}.get(query.label, "week")
    return _w(key, german)


def _week_line(listed: list[Item], day: date, german: bool) -> str:
    label = short_day(day, german).rsplit(" ", 1)[0] if german else " ".join(short_day(day).split()[:2])
    if not listed:
        return f"{label} · {_w('free', german)}"
    if len(listed) <= 2:
        parts = []
        for item in listed:
            if _whole_day(item, day):
                parts.append(f"{item.title} ({_w('all day', german).lower()})")
            else:
                parts.append(f"{item.title} {_hm(max(item.start, _bounds(day)[0]))}")
        return f"{label} · " + " · ".join(parts)
    timed = [item for item in listed if not _whole_day(item, day)]
    if timed:
        first = min(item.start for item in timed)
        last = max(item.end for item in timed)
        return f"{label} · {_count(len(listed), german)}, {_span(max(first, _bounds(day)[0]), last)}"
    return f"{label} · {_count(len(listed), german)}"


def week_answer(query: AgendaQuery, events: Iterable[Event], now: datetime) -> Answer:
    german = query.german
    found = items(events)
    days = [query.first + timedelta(days=offset) for offset in range(query.days)]
    per_day = {day: on_day(found, day) for day in days}
    total = len({(item.title, item.start) for listed in per_day.values() for item in listed})
    title = f"{_week_title(query, german)} · {_count(total, german)}"
    lines = [_week_line(per_day[day], day, german) for day in days]
    if query.plan:
        lines += _week_notes(per_day, german)
    busy_rows = [line for line, day in zip(lines, days) if per_day[day]]
    return Answer("\n".join([title, *lines]), ResultCard(title, tuple((busy_rows or lines)[:3])))


def _week_notes(per_day: dict[date, list[Item]], german: bool) -> list[str]:
    notes = []
    busiest = max(per_day, key=lambda day: (sum((min(item.end, _bounds(day)[1]) - max(item.start, _bounds(day)[0])
                                                 for item in per_day[day] if not item.all_day), timedelta()),
                                            len(per_day[day])), default=None)
    if busiest is not None and per_day[busiest]:
        booked = sum((min(item.end, _bounds(busiest)[1]) - max(item.start, _bounds(busiest)[0])
                      for item in per_day[busiest] if not item.all_day), timedelta())
        hours = booked.total_seconds() / 3600
        amount = f", {hours:.1f} h".replace(".0 h", " h") if hours >= 1 else ""
        notes.append(f"{_w('busiest', german)}: {short_day(busiest, german)} · {_count(len(per_day[busiest]), german)}{amount}")
    for day, listed in per_day.items():
        for first, second in _overlaps(listed)[:1]:
            notes.append(f"{_w('overlap', german)}: {short_day(day, german)} {_hm(second.start)} · {first.title} "
                         f"{_w('and', german)} {second.title}")
        if (stretch := _no_break(listed)) is not None:
            notes.append(f"{_w('no break', german)}: {short_day(day, german)} {_span(*stretch)}")
    workdays = [day for day in per_day if day.weekday() < 5]
    blocks = []
    for day in workdays:
        spans = free_spans(per_day[day], day)
        if spans:
            longest = max(spans, key=lambda span: span[1] - span[0])
            if longest[1] - longest[0] >= timedelta(hours=2):
                blocks.append((longest[1] - longest[0], day, longest))
    blocks.sort(key=lambda block: (-block[0], block[1]))
    if blocks:
        chosen = sorted(blocks[:2], key=lambda block: block[1])
        notes.append(f"{_w('focus', german)}: " + ", ".join(
            f"{short_day(day, german).split(' ')[0]} {_span(*span)}" for _, day, span in chosen))
        first_day, first_span = chosen[0][1], chosen[0][2]
        if first_span[0].time() < time(12):
            notes.append(_w("block", german).format(day=_weekday(first_day, german)))
    return notes


def _when_words(query: AgendaQuery, today: date) -> str:
    relative = _relative(query.first, today, query.german)
    if relative in ("Today", "Tomorrow", "Heute", "Morgen"):
        relative = relative.lower()
    elif not query.german:
        relative = f"on {relative}"
    else:
        relative = f"am {relative}"
    if query.start is not None and query.end is not None:
        return f"{relative} {_span(query.start, query.end)}"
    return relative


def free_answer(query: AgendaQuery, events: Iterable[Event], now: datetime) -> Answer:
    german = query.german
    found = items(events)
    today = now.date()
    if query.days > 1:
        lines = []
        for offset in range(query.days):
            day = query.first + timedelta(days=offset)
            spans = free_spans(on_day(found, day), day)
            if spans:
                lines.append(f"{' '.join(short_day(day, german).split()[:2])} · " + ", ".join(_span(*span) for span in spans[:2]))
        title = f"{_week_title(query, german)} · {_w('free time', german).lower()}"
        lines = lines or [_w("fully booked", german)]
        return Answer("\n".join([title, *lines]), ResultCard(title, tuple(lines[:3])))
    day = query.first
    listed = on_day(found, day)
    when = _when_words(query, today)
    headline = _headline_day(day, today, german)
    if query.start is not None and query.end is not None:
        begin = datetime.combine(day, query.start).astimezone()
        finish = datetime.combine(day, query.end).astimezone()
        if finish <= begin:
            finish = begin + timedelta(hours=1)
        clashes = [item for item in listed if not item.all_day and item.start < finish and item.end > begin]
        if not clashes:
            text = _w("yes free", german).format(when=when)
            later = next((item for item in listed if not item.all_day and item.start >= finish), None)
            lines = [text] + ([f"{_w('next', german)}: {later.title} {_w('at', german)} {_hm(later.start)}"] if later else [])
            return Answer("\n".join(lines), ResultCard(f"{headline} · {_w('free', german)}", (_span(begin, finish),)))
        what = f" {_w('and', german)} ".join(f"{item.title} ({_span(item.start, item.end)})" for item in clashes[:2])
        text = _w("no free", german).format(when=when, what=what)
        lines = [text]
        if finish - begin > timedelta(hours=1):
            spans = free_spans(listed, day, query.start, query.end)
            if spans:
                lines.append(_w("free at", german).format(spans=", ".join(_span(*span) for span in spans)))
        return Answer("\n".join(lines), ResultCard(headline, tuple(lines[:3])))
    timed = [item for item in listed if not item.all_day]
    if not timed:
        text = _w("whole day free", german).format(day=_relative(day, today, german))
        return Answer(text, ResultCard(f"{headline} · {_w('free', german)}", ()))
    spans = free_spans(listed, day)
    title = f"{headline} · {_count(len(listed), german)}"
    lines = [_w("free at", german).format(spans=", ".join(_span(*span) for span in spans)) if spans
             else _w("fully booked", german)]
    lines += _limit([_line(item, day, german) for item in listed], german)
    return Answer("\n".join([title, *lines]), ResultCard(title, tuple(lines[:3])))


def next_answer(query: AgendaQuery, events: Iterable[Event], now: datetime) -> Answer:
    german = query.german
    found = items(events)
    current, following = _upcoming(found, now)
    if current is None and following is None:
        following = next((item for item in found if item.start >= now), None)
    if current is None and following is None:
        text = _w("none soon", german)
        return Answer(text, ResultCard(_w("next", german), ()))
    lines = []
    if current is not None:
        lines.append(f"{_w('now', german)}: {current.title} {_w('until', german)} {_hm(current.end)}")
    if following is not None:
        day = following.start.date()
        relative = _relative(day, now.date(), german)
        when = relative.lower() if relative in ("Today", "Tomorrow") else relative if german else (
            f"on {short_day(day)}" if day > now.date() + timedelta(days=6) else f"on {relative}")
        if german and day > now.date() + timedelta(days=6):
            when = f"am {short_day(day, True)}"
        clock = "" if following.all_day else f" {_w('at', german)} {_hm(following.start)}"
        minutes = int((following.start - now).total_seconds() // 60)
        soon = f" ({_in(minutes, german)})" if 0 <= minutes < 6 * 60 and not following.all_day else ""
        lines.append(f"{_w('next', german)}: {following.title}, {when}{clock}{soon}")
    return Answer("\n".join(lines), ResultCard(_w("next", german), tuple(lines[:3])))


def answer(query: AgendaQuery, events: Iterable[Event], now: datetime) -> Answer:
    if query.kind == "next":
        return next_answer(query, events, now)
    if query.kind == "free":
        return free_answer(query, events, now)
    if query.kind == "week":
        return week_answer(query, events, now)
    return day_answer(query, events, now)


def draft_rows(draft: EventDraft, calendar: str) -> tuple[str, str, str]:
    """The approval card: title, when, and the calendar it goes to."""
    german = draft.german
    if draft.repeat == "WEEKLY":
        day = (f"Jeden {_weekday(draft.day, True)} ab {draft.day.day}. {_DE_MONTHS[draft.day.month - 1]}" if german
               else f"Every {_EN_FULL[draft.day.weekday()]} from {draft.day.day} {_EN_MONTHS[draft.day.month - 1]}")
    elif draft.repeat == "DAILY":
        day = (f"Täglich ab {short_day(draft.day, True)}" if german else f"Daily from {short_day(draft.day)}")
    else:
        day = short_day(draft.day, german)
    if draft.start is None:
        when = f"{day} · {_w('all day', german).lower()}"
    else:
        begin, finish = draft.moments()
        when = f"{day} · {_span(begin, finish)}"
    return draft.title, when, calendar


def draft_sentence(draft: EventDraft, calendar: str) -> str:
    title, when, _calendar = draft_rows(draft, calendar)
    if draft.german:
        return f"„{title}“ am {when} in {calendar} eintragen?"
    return f"Add “{title}” on {when} to {calendar}?"
