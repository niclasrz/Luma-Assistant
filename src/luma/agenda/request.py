"""Understand calendar questions and new events in everyday English and German.

`parse_query` reads questions such as “what's up today”, “how does my week look” or “am I free
tomorrow at 3”. `parse_draft` reads new events such as “add dentist tomorrow at 3 pm” or “trag
Zahnarzt am Freitag um 15 Uhr ein”. Times without am or pm follow common usage: “at 3” is 15:00
and “at 9” is 09:00. Every new event is shown for approval before it is saved.
"""

from __future__ import annotations

import json
import re
import time as clock
from dataclasses import asdict, dataclass, replace
from datetime import date, datetime, time, timedelta
from typing import Literal

Kind = Literal["day", "week", "next", "free"]
Repeat = Literal["DAILY", "WEEKLY"]

_WEEKDAYS = {
    "monday": 0, "tuesday": 1, "wednesday": 2, "thursday": 3, "friday": 4, "saturday": 5, "sunday": 6,
    "montag": 0, "dienstag": 1, "mittwoch": 2, "donnerstag": 3, "freitag": 4, "samstag": 5, "sonnabend": 5,
    "sonntag": 6,
}
_MONTHS = {
    "january": 1, "jan": 1, "januar": 1, "jänner": 1, "february": 2, "feb": 2, "februar": 2, "march": 3,
    "mar": 3, "märz": 3, "maerz": 3, "april": 4, "apr": 4, "may": 5, "mai": 5, "june": 6, "jun": 6, "juni": 6,
    "july": 7, "jul": 7, "juli": 7, "august": 8, "aug": 8, "september": 9, "sep": 9, "sept": 9, "october": 10,
    "oct": 10, "oktober": 10, "okt": 10, "november": 11, "nov": 11, "december": 12, "dec": 12, "dezember": 12,
    "dez": 12,
}
_NUMBERS = {"a": 1, "an": 1, "one": 1, "two": 2, "three": 3, "four": 4, "five": 5, "six": 6, "seven": 7,
            "eine": 1, "einen": 1, "einem": 1, "einer": 1, "zwei": 2, "drei": 3, "vier": 4, "fünf": 5}
# The hours Luma checks or reserves for a part of the day.
PARTS = {"morning": (9, 12), "afternoon": (13, 17), "evening": (18, 21), "night": (19, 22)}
_PART_WORDS = {
    "morning": "morning", "früh": "morning", "vormittag": "morning", "vormittags": "morning", "morgens": "morning",
    "afternoon": "afternoon", "nachmittag": "afternoon", "nachmittags": "afternoon",
    "evening": "evening", "abend": "evening", "abends": "evening", "night": "night", "tonight": "night",
}
_DAY_NAMES = "|".join(sorted(_WEEKDAYS, key=len, reverse=True))
_MONTH_NAMES = "|".join(sorted(_MONTHS, key=len, reverse=True))
_GERMAN = re.compile(
    r"\b(?:heute|morgen|übermorgen|ich|mein|meine|meinem|meinen|habe|hab|termin|termine|kalender|woche|"
    r"wochenende|um|uhr|am|trag|trage|füge|erstelle|frei|zeit|was|wie|steht|ein|hinzu|nächste[nrm]?)\b"
)
_ENGLISH = re.compile(r"\b(?:the|my|what|is|am|i|do|have|add|on|at|today|tomorrow|week|free)\b")

_WAKE = re.compile(r"^(?:(?:hey|hi|ok|okay)\s+)?luma[,:]?\s+")
_POLITE = re.compile(r"^(?:please|bitte|can you|could you|would you|will you|kannst du|könntest du)\s+")


def _normalize(text: str) -> str:
    lowered = text.strip().replace("’", "'").replace("‘", "'").lower()
    lowered = _WAKE.sub("", lowered)
    lowered = _POLITE.sub("", lowered)
    lowered = re.sub(r"\s+", " ", lowered)
    return lowered.rstrip(" .!?")


def is_german(text: str) -> bool:
    lowered = text.lower()
    return len(_GERMAN.findall(lowered)) > len(_ENGLISH.findall(lowered))


@dataclass(frozen=True, slots=True)
class _Found:
    start: int
    end: int


@dataclass(slots=True)
class _When:
    """What a sentence says about time, with the spans that said it."""

    day: date | None = None
    days: int = 1
    label: str = ""
    week: bool = False
    part: str = ""
    start: time | None = None
    end: time | None = None
    minutes: int | None = None
    repeat: Repeat | None = None
    spans: list[_Found] | None = None
    # A bare “at 7” that could be morning or evening.
    flexible: bool = False

    def take(self, match: re.Match[str]) -> None:
        if self.spans is None:
            self.spans = []
        self.spans.append(_Found(match.start(), match.end()))


def _blank(text: str, match: re.Match[str]) -> str:
    return text[:match.start()] + " " * (match.end() - match.start()) + text[match.end():]


def _next_weekday(today: date, weekday: int, *, following_week: bool = False) -> date:
    ahead = (weekday - today.weekday()) % 7
    day = today + timedelta(days=ahead)
    if following_week and day.isocalendar()[:2] == today.isocalendar()[:2]:
        day += timedelta(days=7)
    return day


def _calendar_date(today: date, day: int, month: int, year: int | None) -> date | None:
    try:
        found = date(year if year else today.year, month, day)
    except ValueError:
        return None
    if year is None and found < today:
        try:
            found = date(today.year + 1, month, day)
        except ValueError:
            return None
    return found


def _year(value: str | None) -> int | None:
    if not value:
        return None
    number = int(value)
    return number + 2000 if number < 100 else number


_DAY_PATTERNS: tuple[tuple[re.Pattern[str], str], ...] = tuple((re.compile(pattern), kind) for pattern, kind in (
    (r"\b(?:the\s+)?day\s+after\s+tomorrow\b|\bübermorgen\b", "+2"),
    (r"\bheute\s+(?:morgen|früh|vormittag|nachmittag|abend)\b", "today-part"),
    (r"\bmorgen\s+(?:früh|vormittag|nachmittag|abend)\b", "tomorrow-part"),
    (r"\b(?:tomorrow|tmrw|tomorow)(?:\s+(?:morning|afternoon|evening|night))?\b|\bmorgen\b", "tomorrow"),
    (r"\btonight\b|\bthis\s+(?:morning|afternoon|evening)\b|\btoday(?:\s+(?:morning|afternoon|evening))?\b|\bheute\b",
     "today"),
    (r"\b(?:on\s+|am\s+)?(?:the\s+)?(?P<d>\d{1,2})(?:st|nd|rd|th|\.)?\s+(?:of\s+)?(?P<m>" + _MONTH_NAMES
     + r")\b(?:,?\s+(?P<y>\d{4}))?", "date"),
    (r"\b(?:on\s+)?(?P<m>" + _MONTH_NAMES + r")\s+(?P<d>\d{1,2})(?:st|nd|rd|th)?\b(?:,?\s+(?P<y>\d{4}))?", "date"),
    (r"\b(?P<y>\d{4})-(?P<mn>\d{1,2})-(?P<d>\d{1,2})\b", "numeric"),
    (r"(?:\bon\s+|\bam\s+)?\b(?P<d>\d{1,2})\.(?P<mn>\d{1,2})\.(?P<y>\d{2,4})?(?!\d)", "numeric"),
    (r"\b(?:on\s+)?the\s+(?P<d>\d{1,2})(?:st|nd|rd|th)\b|\bam\s+(?P<d2>\d{1,2})\.(?!\d)", "ordinal"),
    (r"\bin\s+(?P<n>\d{1,3}|a|one|two|three|four|five|six|seven)\s+days?\b|\bin\s+(?P<n2>\d{1,3}|zwei|drei|vier|fünf)\s+tagen\b",
     "in-days"),
    (r"\b(?:(?P<mod>on|this|next|coming|am|diesen|nächsten|kommenden)\s+)?(?:(?:on|am)\s+)?(?P<w>" + _DAY_NAMES
     + r")s?\b(?:\s+(?P<part>morning|afternoon|evening|night|früh|vormittag|nachmittag|abend))?", "weekday"),
))
_WEEK_PATTERNS: tuple[tuple[re.Pattern[str], str], ...] = tuple((re.compile(pattern), kind) for pattern, kind in (
    (r"\b(?:the\s+|this\s+|my\s+)?weekend\b|\b(?:am|dieses|diesem|übers)\s+wochenende\b|\bwochenende\b", "weekend"),
    (r"\bnext\s+week\b|\bnächste[nr]?\s+woche\b|\bkommende[nr]?\s+woche\b", "next-week"),
    (r"\b(?:this|my|the|current|whole)\s+week\b|\b(?:diese|meine|der|die)\s+woche\b|\bweek\b|\bwoche\b", "week"),
    (r"\bmy\s+day\b|\bmein(?:en)?\s+tag\b", "my-day"),
))
_T = r"(?P<{n}h>\d{{1,2}})(?:[:.](?P<{n}m>\d{{2}}))?\s*(?P<{n}x>a\.?m\.?|p\.?m\.?)?"
_RANGE = re.compile(
    r"\b(?:from|between|von|zwischen)\s+" + _T.format(n="a") + r"\s*(?:-|–|to|until|till|and|bis|und)\s*"
    + _T.format(n="b") + r"(?:\s*uhr)?\b|"
    r"\b" + _T.format(n="c") + r"\s*(?:-|–|to|bis)\s*" + _T.format(n="d") + r"(?:\s*(?P<uhr>uhr))?\b"
)
_AT = re.compile(
    r"(?:\b(?:at|um|ab|for)\s+|@\s*|(?<![\d.:]))(?:(?P<word>noon|midday|midnight|mittag|mitternacht)\b|"
    + _T.format(n="t") + r"(?:\s*(?P<uhr>uhr|o'clock))?(?![\d.:])(?!\s*(?:minutes?|mins?|hours?|hrs?|stunden?|minuten|days?|tage)))"
)
_DURATION = re.compile(
    r"\b(?:for|für|lasting|dauert)\s+(?:an\s+hour\s+and\s+a\s+half|anderthalb\s+stunden|eineinhalb\s+stunden)\b|"
    r"\b(?:for|für)\s+(?P<half>half\s+an\s+hour|eine\s+halbe\s+stunde)\b|"
    r"\b(?:(?:for|für|lasting)\s+)?(?P<n>\d{1,3}(?:[.,]\d)?|an?|one|two|three|four|five|eine[nm]?|zwei|drei|vier|fünf)\s+"
    r"(?P<unit>hours?|hrs?|h|minutes?|mins?|min|stunden?|minuten)\b"
)
_STANDALONE_PART = re.compile(
    r"\b(?:in\s+the\s+|this\s+)(?P<part>morning|afternoon|evening)\b|\b(?P<adv>tonight|morgens|vormittags|nachmittags|abends)\b|"
    r"\b(?:am\s+)(?P<de>vormittag|nachmittag|abend)\b"
)
_REPEAT = re.compile(
    r"\b(?:every\s+day|each\s+day|daily|jeden\s+tag|täglich)\b|"
    r"\b(?:every|each|jeden)\s+(?P<w>" + _DAY_NAMES + r")\b|\b(?:every\s+week|weekly|wöchentlich|jede\s+woche)\b"
)


def _clock(hour: int, minute: int, meridiem: str | None, *, evening: bool = False, padded: bool = False) -> time | None:
    if hour > 24 or minute > 59:
        return None
    marker = (meridiem or "").replace(".", "")
    if marker == "pm" and hour < 12:
        hour += 12
    elif marker == "am" and hour == 12:
        hour = 0
    elif not marker and hour < 12 and (evening or (1 <= hour <= 6 and not padded)):
        # “At 3” means mid-afternoon; nobody books “3” to mean 03:00 without saying so.
        hour += 12
    return time(0 if hour == 24 else hour, minute)


def _time_of(match: re.Match[str], name: str, evening: bool) -> time | None:
    hour = match[f"{name}h"]
    if hour is None:
        return None
    return _clock(int(hour), int(match[f"{name}m"] or 0), match[f"{name}x"], evening=evening, padded=hour.startswith("0"))


def _read_when(lowered: str, today: date, *, reading: bool) -> tuple[_When, str]:
    """Find the day, time, length and repetition in a sentence; return them and the text without them."""
    when = _When()
    text = lowered
    if match := _REPEAT.search(text):
        when.take(match)
        if match["w"]:
            when.repeat = "WEEKLY"
            when.day = _next_weekday(today, _WEEKDAYS[match["w"]])
            when.label = match["w"].title()
        else:
            when.repeat = "DAILY" if re.search(r"day|daily|tag|täglich", match[0]) else "WEEKLY"
        text = _blank(text, match)
    if reading:
        for pattern, kind in _WEEK_PATTERNS:
            if when.day is not None:
                break
            if match := pattern.search(text):
                when.take(match)
                text = _blank(text, match)
                if kind == "my-day":
                    when.day, when.label = today, "today"
                elif kind == "weekend":
                    saturday = _next_weekday(today, 5) if today.weekday() != 6 else today - timedelta(days=1)
                    when.day = max(saturday, today)
                    when.days = (saturday + timedelta(days=2) - when.day).days
                    when.label, when.week = "weekend", True
                elif kind == "next-week":
                    when.day = today + timedelta(days=7 - today.weekday())
                    when.days, when.label, when.week = 7, "next week", True
                else:
                    when.day, when.days, when.label, when.week = today, 7, "week", True
    for pattern, kind in _DAY_PATTERNS:
        if when.day is not None and when.repeat != "WEEKLY":
            break
        match = pattern.search(text)
        if match is None:
            continue
        found: date | None = None
        label = ""
        if kind == "+2":
            found, label = today + timedelta(days=2), "day after tomorrow"
        elif kind in ("today", "today-part"):
            found, label = today, "today"
        elif kind in ("tomorrow", "tomorrow-part"):
            found, label = today + timedelta(days=1), "tomorrow"
        elif kind == "date":
            found = _calendar_date(today, int(match["d"]), _MONTHS[match["m"]], _year(match["y"]))
        elif kind == "numeric":
            found = _calendar_date(today, int(match["d"]), int(match["mn"]), _year(match["y"]))
        elif kind == "ordinal":
            number = int(match["d"] or match["d2"])
            found = _calendar_date(today, number, today.month, None) if number >= today.day else None
            if found is None:
                following = (today.replace(day=1) + timedelta(days=32)).replace(day=1)
                found = _calendar_date(today, number, following.month, following.year)
        elif kind == "in-days":
            raw = match["n"] or match["n2"]
            count = int(raw) if raw.isdigit() else _NUMBERS.get(raw, 1)
            found = today + timedelta(days=count)
        elif kind == "weekday":
            if when.repeat == "WEEKLY" and when.day is not None:
                continue
            following = match["mod"] in ("next", "nächsten")
            found = _next_weekday(today, _WEEKDAYS[match["w"]], following_week=following)
            label = match["w"].title()
            if match["part"]:
                when.part = _PART_WORDS[match["part"]]
        if found is None:
            continue
        when.take(match)
        text = _blank(text, match)
        when.day, when.label = found, label
        if kind == "today-part" and match[0].endswith("morgen"):
            # “Heute Morgen” is this morning; “morgen” alone is tomorrow.
            when.part = "morning"
        elif kind != "weekday":
            for word, part in _PART_WORDS.items():
                if re.search(rf"\b{word}\b", match[0]):
                    when.part = part
        break
    if not when.part and (match := _STANDALONE_PART.search(text)):
        word = match["part"] or match["adv"] or match["de"]
        when.part = _PART_WORDS[word]
        when.take(match)
        text = _blank(text, match)
    evening = when.part in ("afternoon", "evening", "night")
    if match := _RANGE.search(text):
        first = _time_of(match, "a" if match["ah"] else "c", evening)
        second = _time_of(match, "b" if match["bh"] else "d", evening)
        explicit = match["ah"] is not None or match["am"] or match["cm"] or match["ax"] or match["cx"] or match["bx"] \
            or match["dx"] or match["uhr"]
        if first is not None and second is not None and explicit:
            if second <= first and second.hour < 12 and (second.hour + 12) * 60 + second.minute > first.hour * 60 + first.minute:
                second = time(second.hour + 12, second.minute)
            when.start, when.end = first, second
            when.take(match)
            text = _blank(text, match)
    for match in _AT.finditer(text) if when.start is None else ():
        lead = match[0].lstrip()
        if lead.startswith("for"):
            # “For 2 hours” is a length, handled below.
            continue
        if word := match["word"]:
            found_time: time | None = time(0, 0) if word in ("midnight", "mitternacht") else time(12, 0)
        elif lead.startswith(("at", "@", "um", "ab")) or match["tm"] or match["tx"] or match["uhr"]:
            found_time = _time_of(match, "t", evening)
            when.flexible = (not match["tx"] and not match["uhr"] and not evening and not match["th"].startswith("0")
                             and 7 <= int(match["th"]) <= 11)
        else:
            # A bare number such as “3” is not a time without “at”, a colon, am/pm or “Uhr”.
            continue
        if found_time is not None:
            when.start = found_time
            when.take(match)
            text = _blank(text, match)
            break
    if match := _DURATION.search(text):
        if match["half"]:
            minutes = 30
        elif match["unit"]:
            raw = match["n"].replace(",", ".")
            amount = float(raw) if raw[0].isdigit() else _NUMBERS.get(raw, 1)
            minutes = round(amount * (60 if match["unit"].startswith(("h", "stunde")) else 1))
        else:
            minutes = 90
        if 5 <= minutes <= 24 * 60:
            when.minutes = minutes
            when.take(match)
            text = _blank(text, match)
    return when, text


def _today(now: datetime | None) -> datetime:
    return now if now is not None else datetime.now().astimezone()


# Questions about the calendar ---------------------------------------------------------------

@dataclass(frozen=True, slots=True)
class AgendaQuery:
    kind: Kind
    first: date
    days: int
    label: str
    plan: bool = False
    german: bool = False
    # For “am I free …”: the moment or window asked about, in local time.
    start: time | None = None
    end: time | None = None


_BLOCKED = re.compile(
    r"\b(?:weather|rain|snow|temperature|forecast|stock|stocks|price|news|headlines|file|files|folder|email|"
    r"emails|mail|remind|reminder|timer|alarm|wetter|regen|schnee|temperatur|aktie|nachrichten|datei|dateien|"
    r"ordner|erinnere|wecker|translate|übersetze)\b"
)
_HOW_TO = re.compile(
    r"^(?:how\s+(?:do|can|could|should)\s+i|how\s+to|what\s+is\s+an?|what's\s+an?|explain|define|"
    r"wie\s+(?:kann|erstelle|mache)|was\s+ist\s+ein)\b"
)
_NEXT = re.compile(
    r"(?:what's|what\s+is|whats)\s+next(?:\s+(?:on\s+my\s+(?:calendar|schedule|agenda)|for\s+me|today))?|"
    r"(?:what's|what\s+is|whats|when's|when\s+is|where's|where\s+is)\s+my\s+next\s+(?:meeting|event|appointment|call)|"
    r"(?:show|tell)\s+me\s+my\s+next\s+(?:meeting|event|appointment)|(?:my\s+)?next\s+(?:meeting|event|appointment)|"
    r"(?:was|wann|wo)\s+ist\s+mein\s+nächster\s+termin|mein\s+nächster\s+termin|was\s+steht\s+als\s+nächstes\s+an"
)
_PLAN = re.compile(
    r"\b(?:organi[sz]e|plan|sort\s+out|go\s+through|walk\s+me\s+through|review|summari[sz]e|overview|"
    r"organisiere|plane|strukturiere|überblick|übersicht)\b"
)
_CALENDAR_WORD = re.compile(
    r"\b(?:calendar|schedule|agenda|meetings?|events?|appointments?|plans|plate|kalender|termine?|verabredungen?)\b"
)
# What is left of a question once its day and time are taken out.
_NOUNS = r"(?:calendar|schedule|agenda|events|meetings|appointments|plans|plate)"
_ASKS = tuple(re.compile(pattern) for pattern in (
    # “What's up today”, “what do I have tomorrow”, “anything on Friday”
    r"(?:what's|what\s+is|whats)\s+(?:up|on|happening|going\s+on|planned|scheduled)(?:\s+for\s+me)?",
    r"(?:what|anything)\s+(?:do|have|did)\s+i\s*(?:got|have)?(?:\s+(?:on|planned|going\s+on|to\s+do|scheduled))?",
    r"(?:do|did)\s+i\s+have\s+anything(?:\s+(?:on|planned|scheduled|going\s+on))?",
    r"(?:is\s+there\s+)?anything(?:\s+(?:on|planned|scheduled|happening))?",
    r"how\s+(?:does|do|is|are|'s)\s+(?:it\s+)?look(?:ing)?(?:\s+like)?|how's\s+(?:it\s+)?look(?:ing)?|how\s+is\s+looking",
    r"what\s+does\s+(?:it\s+)?look\s+like|what's\s+(?:it\s+)?like|what\s+is\s+(?:it\s+)?like",
    r"how\s+busy\s+(?:am\s+i|is\s+it)|am\s+i\s+busy",
    r"(?:show|read|tell|give)(?:\s+me)?\s+my\s+" + _NOUNS + r"|my\s+" + _NOUNS,
    r"(?:what's|what\s+is|whats)\s+(?:on|in)\s+my\s+" + _NOUNS + r"|(?:what's|what\s+is|whats)\s+my\s+" + _NOUNS
    + r"(?:\s+(?:like|looking\s+like))?",
    r"(?:check|open|show|read)(?:\s+me)?\s+(?:my\s+|the\s+)?(?:calendar|schedule|agenda)",
    (r"(?:do\s+i\s+have|have\s+i\s+got|are\s+there)\s+(?:any\s+)?(?:meetings|events|appointments|plans)"
    r"(?:\s+(?:on|planned|scheduled))?"),
    r"(?:what|which|how\s+many)\s+(?:meetings|events|appointments|plans)\s+(?:do\s+i\s+have|have\s+i\s+got|are\s+there)",
    r"was\s+steht(?:\s+(?:an|auf\s+dem\s+plan|in\s+meinem\s+kalender|auf\s+meinem\s+kalender))?(?:\s+an)?",
    r"was\s+hab(?:e)?\s+ich(?:\s+(?:vor|geplant|für\s+termine|an\s+terminen))?",
    r"was\s+ist(?:\s+los)?|was\s+(?:geht|läuft)|was\s+liegt\s+an|wie\s+sieht(?:\s+es)?\s+aus",
    (r"(?:welche|was\s+für)\s+termine\s+hab(?:e)?\s+ich|hab(?:e)?\s+ich\s+(?:termine|was|etwas)(?:\s+vor)?|"
    r"zeig(?:e)?(?:\s+mir)?\s+meine\s+termine|meine\s+termine|mein\s+kalender"),
))
_FREE_ASKS = tuple(re.compile(pattern) for pattern in (
    (r"(?:am\s+i|are\s+we|i'm|im)\s+(?:free|busy|available|booked)(?:\s+then)?|when\s+am\s+i\s+free|"
    r"(?:do\s+i\s+have|have\s+i\s+got)\s+(?:any\s+)?(?:time|free\s+time)|when\s+do\s+i\s+have\s+time"),
    (r"bin\s+ich\s+(?:frei|verfügbar|beschäftigt)|hab(?:e)?\s+ich\s+zeit|wann\s+hab(?:e)?\s+ich\s+zeit|"
    r"wann\s+bin\s+ich\s+frei"),
))
_PLAN_ASKS = tuple(re.compile(pattern) for pattern in (
    r"(?:help\s+me\s+)?(?:organi[sz]e|plan|sort\s+out|review|go\s+through|summari[sz]e)(?:\s+my)?",
    r"(?:give\s+me\s+|make\s+me\s+)?(?:an\s+)?overview(?:\s+of)?(?:\s+my)?|walk\s+me\s+through(?:\s+my)?",
    (r"(?:plane|organisiere|strukturiere)(?:\s+meine?n?)?|(?:gib\s+mir\s+)?(?:einen\s+|eine\s+)?(?:überblick|übersicht)"
    r"(?:\s+über)?(?:\s+meine?n?)?"),
))
_LEFTOVER_EDGE = re.compile(
    r"^(?:(?:so|and|also|then|und|also)\s+)+|(?:\s+(?:for|on|in|at|am|um|für|then|please|bitte|for\s+me|so\s+far|"
    r"again|nochmal))+$"
)


def _leftover(text: str) -> str:
    # “Show tomorrow's calendar” leaves “'s” behind once “tomorrow” is taken out.
    rest = re.sub(r"(?:^|\s)'s\b", " ", re.sub(r"[,;]", " ", text))
    rest = re.sub(r"\s+", " ", rest).strip()
    for _ in range(3):
        rest = _LEFTOVER_EDGE.sub("", rest).strip()
    return rest


def parse_query(text: str, now: datetime | None = None) -> AgendaQuery | None:
    """A question about the calendar, or None when the words ask for something else."""
    lowered = _normalize(text)
    if not lowered or len(lowered.split()) > 16 or _BLOCKED.search(lowered) or _HOW_TO.match(lowered):
        return None
    current = _today(now)
    today = current.date()
    german = is_german(lowered)
    if _NEXT.fullmatch(lowered):
        return AgendaQuery("next", today, 30, "next", german=german)
    when, remaining = _read_when(lowered, today, reading=True)
    rest = _leftover(remaining)
    asked = when.day is not None
    plan = asked and any(pattern.fullmatch(rest) for pattern in _PLAN_ASKS)
    free = any(pattern.fullmatch(rest) for pattern in _FREE_ASKS)
    general = any(pattern.fullmatch(rest) for pattern in _ASKS)
    if rest in ("what's", "what is", "whats") and re.search(r"\b(?:on|am)\b", lowered):
        # “What's on Friday”: the day took the “on” with it.
        general = True
    if not (plan or free or general):
        return None
    if not asked and not free and not _CALENDAR_WORD.search(rest):
        # “What's up” alone is a greeting; only a day or the calendar makes it a calendar question.
        return None
    first = when.day or today
    days = when.days if when.week else 1
    label = when.label or ("today" if first == today else "tomorrow" if first == today + timedelta(days=1) else "")
    if free:
        start, end = when.start, None
        if when.part:
            start, end = time(PARTS[when.part][0]), time(PARTS[when.part][1])
        elif when.start is not None:
            end_moment = datetime.combine(first, when.start) + timedelta(minutes=when.minutes or 60)
            end = end_moment.time() if end_moment.date() == first else time(23, 59)
        if when.end is not None:
            end = when.end
        return AgendaQuery("free", first, days, label, german=german, start=start, end=end)
    return AgendaQuery("week" if when.week else "day", first, days, label, plan=plan, german=german)


# New events -------------------------------------------------------------------------------

@dataclass(frozen=True, slots=True)
class EventDraft:
    """A new event as understood from the request, before the user approves it."""

    title: str
    day: date
    # None for an all-day event.
    start: time | None = None
    end: time | None = None
    repeat: Repeat | None = None
    german: bool = False

    @property
    def all_day(self) -> bool:
        return self.start is None

    def moments(self) -> tuple[datetime, datetime]:
        """The local start and end. An all-day event spans whole days."""
        if self.start is None:
            begin = datetime.combine(self.day, time()).astimezone()
            return begin, datetime.combine(self.day + timedelta(days=1), time()).astimezone()
        begin = datetime.combine(self.day, self.start).astimezone()
        finish = datetime.combine(self.day, self.end or self.start).astimezone()
        if finish <= begin:
            finish = datetime.combine(self.day + timedelta(days=1), self.end or self.start).astimezone()
            if self.end is None or finish - begin > timedelta(hours=23):
                finish = begin + timedelta(hours=1)
        return begin, finish

    def to_json(self) -> str:
        values = asdict(self)
        values["day"] = self.day.isoformat()
        values["start"] = self.start.isoformat(timespec="minutes") if self.start else None
        values["end"] = self.end.isoformat(timespec="minutes") if self.end else None
        return json.dumps(values, ensure_ascii=False)

    @classmethod
    def from_json(cls, text: str) -> EventDraft:
        values = json.loads(text)
        if not isinstance(values, dict):
            raise TypeError("Invalid event.")
        title = values.get("title")
        if not isinstance(title, str) or not 0 < len(title.strip()) <= 160:
            raise ValueError("Invalid event title.")
        repeat = values.get("repeat")
        if repeat not in (None, "DAILY", "WEEKLY"):
            raise ValueError("Invalid repetition.")

        def moment(key: str) -> time | None:
            value = values.get(key)
            return time.fromisoformat(value) if isinstance(value, str) else None

        return cls(title.strip(), date.fromisoformat(str(values.get("day"))), moment("start"), moment("end"), repeat,
                   values.get("german") is True)


@dataclass(frozen=True, slots=True)
class MissingTime:
    """An event with a title but no day or time; Luma asks when."""

    title: str
    german: bool = False
    day: date | None = None
    start: time | None = None
    end: time | None = None
    minutes: int | None = None
    repeat: Repeat | None = None
    all_day: bool = False
    automatic: bool = False


_ADD_VERB = re.compile(
    r"^(?:add|create|schedule|put|book|set\s+up|make|block(?:\s+out)?|reserve|plan|new|insert|"
    r"trag|trage|füge|erstelle|erstell|leg|lege|mach|plane|blocke|reserviere|neuer|neues|neue)\b"
)
_CALENDAR_PHRASE = re.compile(
    r"\s*\b(?:to|in|on|into|onto)\s+(?:my|the)\s+(?:google\s+|mac\s+)?calendar\b|"
    r"\s*\b(?:in|zu|im)\s+(?:meinen|meinem|den|dem)\s+kalender\b|\s*\bim\s+kalender\b"
)
_EVENT_NOUN = re.compile(
    r"^(?:(?:an?|the|einen|ein|eine|neuen|neues|neue)\s+)?(?:new\s+)?(?P<noun>calendar\s+event|event|appointment|entry|"
    r"termin|eintrag|ereignis)\b(?:\s+(?:called|named|titled|for|about|with\s+the\s+title|namens|mit\s+dem\s+titel)\b)?"
    r"\s*:?\s*"
)
_ARTICLE = re.compile(r"^(?:an?|the|einen|ein|eine|einem)\s+")
_EDGE = re.compile(
    r"^(?:[,:;\-–]\s*|(?:on|at|for|from|to|the|and|am|um|für|von|bis|und|ab|starting|beginning)\s+)+|"
    r"(?:\s*[,:;\-–]|\s+(?:on|at|for|from|to|the|and|am|um|für|von|bis|und|ab|starting|beginning|ein|hinzu|an|"
    r"please|bitte))+$"
)
# Titles that put a bare “at 7” in the evening.
_EVENING_TITLE = re.compile(
    r"\b(?:dinner|supper|drinks|party|date\s+night|concert|movie|cinema|theater|theatre|bar|pub|"
    r"abendessen|party|konzert|kino|theater|feier)\b"
)
_WHEN_ONLY = re.compile(r"^(?:(?:on|at|am|um|for|für|and|und|,)\s*)*$")


def wants_event(text: str) -> bool:
    """True for sentences that start like a new event, before the details are checked."""
    lowered = _normalize(text)
    return bool(_ADD_VERB.match(lowered)) and not _PLAN.fullmatch(lowered) and not _plan_query(lowered)


def _plan_query(lowered: str) -> bool:
    return re.match(
        r"^(?:plan|organi[sz]e|plane|organisiere)\s+(?:my|the|this|next|meine[nm]?|die|diese|nächste)?\s*"
        r"(?:week|day|weekend|schedule|calendar|woche|tag|wochenende|termine|kalender)\b", lowered,
    ) is not None


def parse_draft(text: str, now: datetime | None = None, *, direct: bool = False, clarify: bool = False) -> EventDraft | MissingTime | None:
    """Parse a draft, or require determinate details suitable for saving immediately."""
    original = text.strip().replace("’", "'").replace("‘", "'")
    lowered = original.lower()
    if len(lowered) != len(original):
        original = lowered
    wake = _WAKE.match(lowered)
    offset = wake.end() if wake else 0
    polite = _POLITE.match(lowered, offset)
    offset = polite.end() if polite else offset
    original, lowered = original[offset:], lowered[offset:]
    stripped = lowered.rstrip(" .!?")
    original, lowered = original[:len(stripped)], stripped
    if not _ADD_VERB.match(lowered) or _plan_query(lowered) or re.match(r"^remind\b", lowered):
        return None
    current = _today(now)
    german = is_german(lowered)
    all_day = re.search(r"\b(?:all[ -]day(?: event)?|ganztägig)\b", lowered)
    timing_text = _blank(lowered, all_day) if all_day else lowered
    when, remaining = _read_when(timing_text, current.date(), reading=False)
    automatic = _can_save_directly(lowered, remaining, when, current.date(), all_day=bool(all_day))
    if direct and not automatic:
        return None
    calendar_phrase = _CALENDAR_PHRASE.search(remaining)
    if calendar_phrase:
        remaining = _blank(remaining, calendar_phrase)
    verb = _ADD_VERB.match(remaining)
    title_start = verb.end() if verb else 0
    # Rebuild the title from the original letters, so names keep their capitals.
    kept = "".join(
        original[index] if remaining[index] != " " or lowered[index] == " " else " "
        for index in range(title_start, len(remaining))
    )
    title = re.sub(r"\s+", " ", kept).strip()
    title_lower = title.lower()
    noun = _EVENT_NOUN.match(title_lower)
    noun_word = ""
    if noun:
        noun_word = noun["noun"]
        title = title[noun.end():]
    else:
        article = _ARTICLE.match(title_lower)
        if article:
            title = title[article.end():]
    for _ in range(3):
        title = _EDGE.sub("", title).strip()
    if re.match(r"^(?:with|mit)\b", title, flags=re.IGNORECASE) and noun_word:
        title = f"{noun_word} {title}"
    has_details = when.day is not None or when.start is not None or when.part or when.repeat
    if not title or _WHEN_ONLY.fullmatch(title.lower()):
        return None
    if len(title) > 160:
        title = title[:160].rstrip()
    title = title[0].upper() + title[1:]
    explicit = has_details or noun or calendar_phrase or re.match(
        r"^(?:schedule|book|trag|trage|erstelle|termin|neuer)\b", lowered,
    )
    if clarify and explicit and (when.day is None or when.start is None and not when.part and not all_day):
        return MissingTime(
            title, german, when.day, when.start, when.end, when.minutes, when.repeat, bool(all_day),
            when.repeat is None and _safe_event_terms(lowered),
        )
    if not has_details:
        # “Add milk” is a shopping note, not an event; only an event word or the calendar makes it one.
        if noun or calendar_phrase or re.match(r"^(?:schedule|book|trag|trage|erstelle|termin|neuer)\b", lowered):
            return MissingTime(title, german)
        return None
    start, end = when.start, when.end
    if start is not None and when.flexible and _EVENING_TITLE.search(title.lower()):
        start = time(start.hour + 12, start.minute)
    if start is None and when.part:
        start = time(PARTS[when.part][0])
        if when.minutes is None:
            end = time(PARTS[when.part][1])
    if start is not None and end is None:
        length = when.minutes or 60
        finish = datetime.combine(date.min + timedelta(days=1), start) + timedelta(minutes=length)
        end = finish.time()
    day = when.day
    if day is None:
        day = current.date()
        if start is not None and datetime.combine(day, start).astimezone() <= current:
            day += timedelta(days=1)
    draft = EventDraft(title, day, start, end, when.repeat, german)
    if direct and (not valid_wall_times(draft, current) or all_day and start is not None):
        return None
    return draft


def valid_wall_times(draft: EventDraft, current: datetime) -> bool:
    if draft.start is None:
        return draft.day >= current.date()
    first = datetime.combine(draft.day, draft.start)
    end = draft.end or draft.start
    last = datetime.combine(draft.day + timedelta(days=int(end < draft.start)), end)
    return first != last and first.astimezone() > current.astimezone() and all(
        wall.astimezone().replace(tzinfo=None) == wall
        and wall.astimezone().utcoffset() == wall.replace(fold=1).astimezone().utcoffset()
        for wall in (first, last)
    )


def _safe_event_terms(text: str) -> bool:
    return re.search(
        r"\b(?:or|oder|around|about|approximately|roughly|gegen|ungefähr|circa|maybe|vielleicht|"
        r"invite|invitation(?:s)?|guests?|attendees?|einladen|einladung(?:en)?|gäste|teilnehmer|lade|"
        r"every|each|recurring|repeat|jeden|wiederholen|existing\s+event|reschedule|verschieben)\b",
        text,
    ) is None


def _can_save_directly(text: str, remaining: str, when: _When, today: date, *, all_day: bool = False) -> bool:
    if when.day is None or when.repeat is not None or not _safe_event_terms(text):
        return False
    extra, _ = _read_when(remaining, today, reading=False)
    if extra.spans or any(pattern.search(remaining) for pattern, _ in _DAY_PATTERNS):
        return False
    if when.start is not None or all_day:
        return True
    if when.part and when.minutes is not None:
        start, end = PARTS[when.part]
        return when.minutes <= (end - start) * 60
    return False


def complete(missing: MissingTime, text: str, now: datetime | None = None) -> EventDraft | None:
    """Combine a pending title with a reply such as “tomorrow at 3”."""
    lowered = _normalize(text)
    if not lowered or len(lowered.split()) > 10:
        return None
    current = _today(now)
    when, remaining = _read_when(lowered, current.date(), reading=False)
    if when.day is None and when.start is None and not when.part:
        return None
    if not _WHEN_ONLY.fullmatch(re.sub(r"\s+", " ", remaining).strip()):
        return None
    draft = parse_draft(f"add {missing.title} {lowered}", now)
    return draft if isinstance(draft, EventDraft) else None


_SPOKEN_HOURS = {
    word: str(hour) for hour, word in enumerate(
        ("zero", "one", "two", "three", "four", "five", "six", "seven", "eight", "nine", "ten", "eleven", "twelve")
    )
}


def update_timing(draft: MissingTime, text: str, now: datetime) -> MissingTime | None:
    lowered = _normalize(text)
    lowered = re.sub(r"^(?:actually[, ]+|make (?:it|that) |change (?:it|that|the date|the time) to |stattdessen )", "", lowered)
    lowered = re.sub(r"(?<=at )([a-z]+)\b", lambda m: _SPOKEN_HOURS.get(m[1], m[1]), lowered)
    all_day = re.search(r"\b(?:all[ -]day|ganztägig)\b", lowered)
    when, remaining = _read_when(_blank(lowered, all_day) if all_day else lowered, now.date(), reading=False)
    if not _WHEN_ONLY.fullmatch(" ".join(remaining.split())):
        return None
    if not (all_day or when.day is not None or when.start is not None or when.minutes or when.part):
        return None
    if all_day and (when.start is not None or when.minutes or when.part):
        return None
    start = when.start
    end = when.end
    if start is None and when.part:
        start, end = (time(hour) for hour in PARTS[when.part])
    if start is None:
        start, end = draft.start, draft.end
    if all_day:
        start = end = None
    minutes = when.minutes or draft.minutes
    if start is not None and minutes is not None:
        end = (datetime.combine(now.date(), start) + timedelta(minutes=minutes)).time()
    return replace(draft, day=when.day or draft.day, start=start, end=end, minutes=minutes,
                   all_day=bool(all_day) or (draft.all_day and when.start is None and not when.part))


# A title waiting for its time, for at most two minutes.
_pending: tuple[MissingTime, float] | None = None
_PENDING_SECONDS = 120.0


def remember_missing(missing: MissingTime) -> None:
    global _pending
    _pending = (missing, clock.monotonic())


def awaiting() -> MissingTime | None:
    if _pending is None or clock.monotonic() - _pending[1] > _PENDING_SECONDS:
        return None
    return _pending[0]


def forget_missing() -> None:
    global _pending
    _pending = None


# The last calendar question, so “and tomorrow?” can follow it.
_last_query: tuple[AgendaQuery, float] | None = None
_FOLLOW_UP = re.compile(
    r"^(?:and|what\s+about|how\s+about|and\s+what\s+about|und|und\s+was\s+ist\s+mit|wie\s+ist\s+es\s+mit|"
    r"wie\s+sieht\s+es)\s+(?P<rest>.+?)(?:\s+aus)?$"
)


def remember_query(query: AgendaQuery) -> None:
    global _last_query
    _last_query = (query, clock.monotonic())


def recent_query() -> tuple[AgendaQuery, float] | None:
    """The last calendar question and when it was answered, for two minutes."""
    if _last_query is None or clock.monotonic() - _last_query[1] > _PENDING_SECONDS:
        return None
    return _last_query


def follow_up(text: str, now: datetime | None = None) -> AgendaQuery | None:
    """“And tomorrow?”, “What about Friday?” or “Und nächste Woche?” after a calendar answer."""
    recent = recent_query()
    if recent is None:
        return None
    lowered = _normalize(text)
    match = _FOLLOW_UP.match(lowered)
    if match is None:
        return None
    today = _today(now).date()
    # Answer in the language of the follow-up when it shows one.
    german = is_german(lowered) if _GERMAN.search(lowered) or _ENGLISH.search(lowered) else recent[0].german
    when, remaining = _read_when(match["rest"], today, reading=True)
    if when.day is None or _leftover(remaining) not in ("", "then", "dann"):
        return None
    previous = recent[0]
    first = when.day
    label = when.label or ("today" if first == today else "tomorrow" if first == today + timedelta(days=1) else "")
    if when.week:
        kind: Kind = "free" if previous.kind == "free" else "week"
        return AgendaQuery(kind, first, when.days, label, plan=previous.plan, german=german)
    if previous.kind == "free":
        start, end = previous.start, previous.end
        if when.part:
            start, end = time(PARTS[when.part][0]), time(PARTS[when.part][1])
        elif when.start is not None:
            start = when.start
            moment = datetime.combine(first, when.start) + timedelta(hours=1)
            end = moment.time() if moment.date() == first else time(23, 59)
        return AgendaQuery("free", first, 1, label, german=german, start=start, end=end)
    return AgendaQuery("day", first, 1, label, plan=previous.plan, german=german)


def forget() -> None:
    """Drop the pending title and the last calendar question."""
    global _last_query
    forget_missing()
    _last_query = None
