"""Deterministic English and German weather requests.

`parse` recognizes complete questions such as "Will it rain tomorrow in Zürich?" or
"Regnet es morgen bei mir?". `follow_up` recognizes elliptical questions such as
"What about Friday?" that only make sense right after a weather answer.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, replace
from datetime import date, timedelta

from luma.weather.recognition import expand_contractions

WEEKDAYS = ("monday", "tuesday", "wednesday", "thursday", "friday", "saturday", "sunday")
_GERMAN_WEEKDAYS = ("montag", "dienstag", "mittwoch", "donnerstag", "freitag", "samstag", "sonntag")
_MONTHS = {
    **{name: index for index, name in enumerate((
        "january", "february", "march", "april", "may", "june", "july", "august", "september", "october",
        "november", "december"), 1)},
    **{name: index for index, name in enumerate((
        "januar", "februar", "märz", "april", "mai", "juni", "juli", "august", "september", "oktober",
        "november", "dezember"), 1)},
    "jan": 1, "feb": 2, "mar": 3, "apr": 4, "jun": 6, "jul": 7, "aug": 8, "sep": 9, "sept": 9, "oct": 10,
    "okt": 10, "nov": 11, "dec": 12, "dez": 12, "jänner": 1, "maerz": 3,
}
_MONTH = "|".join(sorted(_MONTHS, key=len, reverse=True))
_WEEKDAY = "|".join(WEEKDAYS + _GERMAN_WEEKDAYS)

# The user's own place, which must never be replaced by an earlier city.
_HERE = re.compile(
    r"\b(?:(?:at|for|in|from)\s+my\s+(?:current\s+)?location|where\s+i\s+am|around\s+me|near\s+me|here|"
    r"bei\s+mir|bei\s+uns|hier|in\s+meiner\s+nähe|an\s+meinem\s+(?:aktuellen\s+)?(?:standort|ort)|"
    r"am\s+aktuellen\s+standort|wo\s+ich\s+bin)\b",
)
_HOURLY = re.compile(
    r"\b(?:hourly|hour\s+by\s+hour|by\s+the\s+hour|(?:for\s+)?the\s+next\s+(?:few\s+)?hours|"
    r"stündlich|stunde\s+für\s+stunde|(?:in\s+)?den\s+nächsten\s+stunden)\b",
)
_NOW = re.compile(r"\b(?:right\s+now|at\s+the\s+moment|currently|now|outside|draußen|draussen|jetzt|gerade|"
                  r"im\s+moment|aktuell)\b")
_FILLER = re.compile(r"\b(?:please|bitte|hey\s+luma|luma|so|eigentlich|denn|mal)\b")
_UNSUPPORTED = re.compile(r"\b(?:next\s+week|this\s+week|weekend|nächste[nsrm]?\s+woche|diese\s+woche|"
                          r"wochenende|vorgestern|month|monat)\b")

# Day expressions, each with the words that may introduce it.
_DAYS: tuple[tuple[re.Pattern[str], str], ...] = (
    (re.compile(r"\b(?:the\s+)?day\s+after\s+tomorrow\b|\bübermorgen\b"), "+2"),
    (re.compile(r"\b(?:for\s+|on\s+)?(?:today|tonight|this\s+(?:morning|afternoon|evening))\b|"
                r"\b(?:für\s+)?heute(?:\s+(?:morgen|früh|vormittag|nachmittag|abend|nacht))?\b"), "today"),
    (re.compile(r"\b(?:for\s+)?tomorrow(?:\s+(?:morning|afternoon|evening|night))?\b|"
                r"\b(?:für\s+)?morgen(?:\s+(?:früh|vormittag|nachmittag|abend))?\b"), "tomorrow"),
    (re.compile(r"\b(?:for\s+)?yesterday\b|\bgestern\b"), "yesterday"),
)
_WEEKDAY_PHRASE = re.compile(
    rf"\b(?:(?:on|for|this|next|coming)\s+|(?:am|für|diesen|nächsten|kommenden)\s+)*(?P<day>{_WEEKDAY})\b")
_ISO_DATE = re.compile(r"\b(?:on\s+|am\s+|for\s+)?(?P<year>\d{4})-(?P<month>\d{2})-(?P<day>\d{2})\b")
_DAY_MONTH = re.compile(
    rf"\b(?:on\s+|am\s+|for\s+|für\s+den\s+|den\s+)?(?:the\s+)?(?P<day>\d{{1,2}})(?:st|nd|rd|th|\.)?\s+"
    rf"(?:of\s+)?(?P<month>{_MONTH})\b(?:\s+(?P<year>\d{{4}}))?")
_MONTH_DAY = re.compile(
    rf"\b(?:on\s+|for\s+)?(?P<month>{_MONTH})\s+(?:the\s+)?(?P<day>\d{{1,2}})(?:st|nd|rd|th)?\b"
    rf"(?:,?\s+(?P<year>\d{{4}}))?")
_NUMERIC_GERMAN = re.compile(
    r"\b(?:am\s+|den\s+|für\s+den\s+)?(?P<day>\d{1,2})\.(?P<month>\d{1,2})(?:\.(?P<year>\d{2,4})?)?(?=\s|$)")

_QUESTION = re.compile(
    r"(?:"
    # English
    r"(?:what(?:'s|\s+is|\s+was|\s+will)|how(?:'s|\s+is|\s+was|\s+will))(?:\s+the)?\s+"
    r"(?:weather|temperature|forecast)(?:\s+(?:going\s+to\s+be|be|like|forecast))*(?:\s+like)?"
    r"|what\s+will\s+(?:the\s+)?(?:weather|temperature)\s+be(?:\s+like)?"
    r"|(?:show|tell|give|get|check)(?:\s+me)?(?:\s+the)?\s+(?:weather|forecast|temperature)"
    r"(?:\s+(?:forecast|report))?"
    r"|(?:the\s+)?(?:hourly\s+)?(?:weather|forecast|temperature)(?:\s+(?:forecast|report|hourly))?"
    r"|(?:is|was|will)\s+it\s+(?:be\s+|going\s+to\s+be\s+)?"
    r"(?:raining|snowing|sunny|cloudy|windy|cold|warm|hot|rainy|stormy|foggy|freezing)"
    r"|(?:will|does|is|did)\s+it\s+(?:going\s+to\s+)?(?:rain|snow)"
    r"|(?:do|will)\s+i\s+need\s+an?\s+(?:umbrella|jacket|coat)"
    r"|how\s+(?:warm|cold|hot|windy)\s+(?:is\s+it|was\s+it|will\s+it\s+be|is\s+it\s+going\s+to\s+be)"
    r"|how\s+many\s+degrees(?:\s+(?:is\s+it|will\s+it\s+be))?"
    r"|what(?:'s|\s+is)\s+the\s+temperature"
    # German
    r"|(?:wie\s+)?(?:ist|war|wird)\s+das\s+wetter"
    r"|(?:(?:zeige?|sag|gib)\s+mir\s+)?(?:das\s+)?(?:wetter|wettervorhersage|wetterbericht|vorhersage)"
    r"|wie\s+(?:warm|kalt|windig)\s+(?:ist|war|wird)\s+es"
    r"|(?:regnet|schneit|regnete|schneite)\s+es"
    r"|wird\s+es\s+(?:regnen|schneien|sonnig|warm|kalt|windig|heiß|heiss|bewölkt|neblig|stürmisch)"
    r"|(?:ist|war)\s+es\s+(?:sonnig|bewölkt|neblig|windig|warm|kalt|heiß|heiss)"
    r"|brauche\s+ich\s+(?:einen\s+|eine\s+)?(?:regenschirm|schirm|jacke)"
    r"|wie\s+(?:hoch|tief)\s+(?:ist|war|wird)\s+die\s+temperatur"
    r"|wie\s+viel(?:e)?\s+grad\s+(?:ist\s+es|hat\s+es|sind\s+es|wird\s+es|haben\s+wir)"
    r"|(?:wie|was)\s+ist\s+die\s+temperatur"
    r")"
)
_PLACE_AFTER = re.compile(r"\s(?:in|for|at|für|auf)\s+(?P<place>[\w][\w .,'’\-]{1,70})$")
_PLACE_BEFORE = re.compile(r"^(?P<place>[\w][\w .'’\-]{1,40}?)\s+(?:weather|wetter)(?:\s+forecast)?$")
_QUESTION_WORD = re.compile(
    r"(?i)(?:what|how|when|where|which|who|why|is|will|does|do|can|could|would|should|"
    r"wie|was|wann|wo|welche\w*|ist|wird|gibt)(?:'?s)?\b",
)
_RAIN = re.compile(r"\b(?:rain|raining|rainy|snow|snowing|umbrella|precipitation|regn\w*|schnei\w*|"
                   r"schirm|regenschirm|niederschlag)\b")
_TEMPERATURE = re.compile(r"\b(?:temperature|warm|cold|hot|degrees|freezing|grad|temperatur|kalt|heiß|heiss)\b")
_WIND = re.compile(r"\b(?:wind|windy|windig|stürmisch|stormy)\b")
# A leading "and"/"und" is taken together with the phrase after it, so "And what about Friday?"
# never leaves "what about" behind as a place.
_FOLLOW_UP_PHRASE = r"what\s+about|how\s+about|what's\s+it\s+like|was\s+ist\s+mit|wie\s+sieht\s+es|wie\s+ist\s+es"
_FOLLOW_UP = re.compile(
    rf"^(?:(?:and|und)\s+(?:{_FOLLOW_UP_PHRASE})|{_FOLLOW_UP_PHRASE}|and|und)\b\s*(?P<rest>.*?)(?:\s+aus)?$")


@dataclass(frozen=True)
class WeatherRequest:
    # today, tomorrow, yesterday, +N, a weekday name or an ISO date.
    day: str = "today"
    place: str = ""
    here: bool = False
    hourly: bool = False
    # general, rain, temperature, wind or now.
    focus: str = "general"
    follow_up: bool = False
    german: bool = False

    def target(self) -> str:
        return f"{self.day}:{self.place}" if self.place else self.day

    def resolve_day(self, today: date) -> date:
        """Day in the destination's calendar, given its local date."""
        if self.day == "today":
            return today
        if self.day == "tomorrow":
            return today + timedelta(days=1)
        if self.day == "yesterday":
            return today - timedelta(days=1)
        if self.day.startswith("+"):
            return today + timedelta(days=int(self.day[1:]))
        if self.day.removeprefix("next ") in WEEKDAYS:
            weekday = WEEKDAYS.index(self.day.removeprefix("next "))
            ahead = (weekday - today.weekday()) % 7
            if ahead == 0 and self.day.startswith("next "):
                ahead = 7
            return today + timedelta(days=ahead)
        return date.fromisoformat(self.day)


def from_target(target: str) -> WeatherRequest | None:
    """Rebuild a request from a router or validated AI target such as `tomorrow:Zürich`."""
    day, _, place = target.partition(":")
    if not day:
        return None
    try:
        WeatherRequest(day=day).resolve_day(date(2026, 1, 1))
    except ValueError:
        return None
    return WeatherRequest(day=day, place=place.strip())


def parse(text: str, *, today: date | None = None) -> WeatherRequest | None:
    words = _normalize(text)
    if not words or _UNSUPPORTED.search(words):
        return None
    return _parse(words, text, today or date.today())


def follow_up(text: str, *, today: date | None = None) -> WeatherRequest | None:
    """`What about Friday?`, `And in Bern?`, `Und morgen?` — only a day and/or a place."""
    words = _normalize(text)
    match = _FOLLOW_UP.match(words)
    if match is None or _UNSUPPORTED.search(words):
        return None
    rest = re.sub(r"^(?:the\s+weather|das\s+wetter)\s*", "", match["rest"]).strip()
    rest = re.sub(r"^(?:then|dann)$", "", rest)
    if not rest:
        return None
    german = _german(words)
    here = bool(_HERE.search(rest))
    rest = _HERE.sub(" ", rest).strip()
    try:
        day, rest = _take_day(rest, today or date.today())
    except ValueError:
        return None
    rest = re.sub(r"\s+", " ", rest).strip()
    place = ""
    if rest:
        located = re.fullmatch(r"(?:in|for|at|für|auf|mit)\s+(?P<place>.+)", rest) or re.fullmatch(
            r"(?P<place>[^\W\d][\w .'’\-]{1,40})", rest)
        if located is None:
            return None
        place = _place(text, located["place"])
        if place is None:
            return None
    if day is None and not place and not here:
        return None
    return WeatherRequest(day=day or "", place=place, here=here, follow_up=True, german=german)


def _normalize(text: str) -> str:
    folded = text.casefold().replace("’", "'")
    folded = re.sub(r"^(?:hey\s+)?luma[,:]?\s+", "", folded.strip())
    return expand_contractions(" ".join(folded.strip(" ?!.").split()))


def _german(words: str) -> bool:
    """Prefer German place names when the request itself is German."""
    return bool(re.search(r"\b(?:wetter|regnet|schneit|wird|wie|morgen|heute|gestern|übermorgen|bei|und|am|grad)\b",
                          words))


def _take_day(words: str, today: date) -> tuple[str | None, str]:
    """Remove one day expression; ValueError when several different days or an invalid date are named."""
    found: list[str] = []
    for pattern, day in _DAYS:
        if pattern.search(words):
            found.append(day)
            words = pattern.sub(" ", words)
    if match := _WEEKDAY_PHRASE.search(words):
        name = match["day"]
        index = (WEEKDAYS.index(name) if name in WEEKDAYS else _GERMAN_WEEKDAYS.index(name))
        found.append(("next " if re.search(r"\b(?:next|nächsten)\s", match[0]) else "") + WEEKDAYS[index])
        words = words[:match.start()] + " " + words[match.end():]
    for pattern in (_ISO_DATE, _DAY_MONTH, _MONTH_DAY, _NUMERIC_GERMAN):
        if match := pattern.search(words):
            parsed = _date(match, today)
            if parsed is None:
                raise ValueError("invalid date")
            found.append(parsed.isoformat())
            words = words[:match.start()] + " " + words[match.end():]
            break
    if len(set(found)) > 1:
        raise ValueError("several days")
    return (found[0] if found else None), words


def _date(match: re.Match[str], today: date) -> date | None:
    month_text = match["month"]
    month = int(month_text) if month_text.isdigit() else _MONTHS[month_text]
    year_text = match["year"]
    try:
        if year_text:
            year = int(year_text) + (2000 if len(year_text) == 2 else 0)
            return date(year, month, int(match["day"]))
        candidate = date(today.year, month, int(match["day"]))
    except ValueError:
        return None
    # A date without a year that has clearly passed means next year's.
    return candidate if candidate >= today - timedelta(days=30) else candidate.replace(year=today.year + 1)


def _place(original: str, place: str) -> str | None:
    """Recover the place in its original spelling and validate its shape."""
    place = place.strip(" ,.")
    match = re.search(re.escape(place), original, re.IGNORECASE)
    spelled = original[match.start():match.end()] if match else place.title()
    parts = [part.strip() for part in spelled.split(",")]
    if not 1 <= len(parts) <= 3 or not all(
        2 <= len(part) <= 40 and part[0].isalpha() and all(char.isalpha() or char in " -.'’" for char in part)
        for part in parts
    ):
        return None
    if re.search(r"(?i)\b(?:and|und|or|oder)\b", spelled):
        return None
    if parts[0].casefold() in {"the", "a", "my", "der", "die", "das", "mein", "meine"} or re.match(
        r"(?i)(?:the|my|a|an|mein\w*|dein\w*)\s", parts[0]):
        return None
    # Part of the question, not a place: "whats the weather" must never be looked up as "whats the".
    if _QUESTION_WORD.match(spelled):
        return None
    return ", ".join(parts)


def _parse(words: str, original: str, today: date) -> WeatherRequest | None:
    german = _german(words)
    here = bool(_HERE.search(words))
    words = _HERE.sub(" ", words)
    hourly = bool(_HOURLY.search(words))
    words = _HOURLY.sub(" ", words)
    now = bool(_NOW.search(words))
    words = _NOW.sub(" ", words)
    words = _FILLER.sub(" ", words)
    try:
        day, words = _take_day(words, today)
    except ValueError:
        return None
    words = " ".join(words.split())
    place = ""
    for pattern in (() if _QUESTION.fullmatch(words) else (_PLACE_AFTER, _PLACE_BEFORE)):
        if match := pattern.search(words):
            candidate = _place(original, match["place"])
            if candidate is None:
                return None
            if _QUESTION.fullmatch(words[:match.start()].strip() if pattern is _PLACE_AFTER else "weather"):
                place, words = candidate, (words[:match.start()] if pattern is _PLACE_AFTER else "weather")
                break
    words = " ".join(words.split())
    if not _QUESTION.fullmatch(words):
        return None
    if place and here:
        return None
    focus = ("rain" if _RAIN.search(words) else "wind" if _WIND.search(words)
             else "temperature" if _TEMPERATURE.search(words) else "now" if now else "general")
    return WeatherRequest(
        day=day or "today", place=place, here=here, hourly=hourly, focus=focus, german=german,
    )


def merge(previous: WeatherRequest, follow: WeatherRequest) -> WeatherRequest:
    """Apply a follow-up to the previous request."""
    return replace(
        previous, day=follow.day or previous.day, place=follow.place, here=follow.here,
        follow_up=True, hourly=False,
    )
