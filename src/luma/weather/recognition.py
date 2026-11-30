"""Recognize weather intent and periods in English and German."""

import re

PERIODS = {
    "today": "today", "heute": "today",
    "tomorrow": "tomorrow", "morgen": "tomorrow",
    "yesterday": "yesterday", "gestern": "yesterday",
}

_ENGLISH = re.compile(
    r"(?:(?:please )?(?:show(?: me)?|tell me|check|give me) (?:the )?(?:weather(?: forecast)?|forecast)"
    r"|(?:what(?:'s| is| was)|how(?:'s| is| was)) (?:the )?(?:weather|temperature)(?: like)?"
    r"|what will (?:the )?(?:weather|temperature) be(?: like)?"
    r"|(?:is|was|will) it (?:be )?(?:raining|snowing|sunny|cloudy|windy|cold|warm|hot)"
    r"|(?:will it|is it going to) (?:rain|snow)"
    r"|how (?:warm|cold|hot|windy) (?:is it|was it|will it be)"
    r"|weather(?: forecast)?)"
    r"(?: (?:for )?(?:today|tomorrow|yesterday))?"
)
_GERMAN_QUESTION = re.compile(
    r"(?:(?:wie (?:warm|kalt) (?:ist|wird|war) es)"
    r"|(?:regnet|schneit) es|(?:ist|war|wird) es (?:sonnig|bewölkt|neblig)"
    r"|wie (?:hoch|tief) (?:ist|war|wird) die temperatur)"
    r"(?: (?:heute|morgen|gestern))?"
)


_GERMAN_NAMED_TOPIC = re.compile(
    r"(?:(?:wie (?:ist|war|wird) das |(?:zeige|sag) mir (?:das )?)?wetter"
    r")(?: (?:heute|morgen|gestern))?"
)
_PLACE = re.compile(
    r"(?: in | for (?!today\b|tomorrow\b|yesterday\b)| für )([\wÀ-ž][\wÀ-ž .,'’\-]{1,59})[?!.]*$", re.IGNORECASE,
)
_PERIOD_SUFFIX = re.compile(r" (today|tomorrow|yesterday|heute|morgen|gestern)$", re.IGNORECASE)


def named_weather(text: str) -> tuple[str, str] | None:
    text = " ".join(text.strip().split())
    match = _PLACE.search(text)
    if match is None:
        return None
    place = match[1].rstrip(" .")
    suffix = _PERIOD_SUFFIX.search(place)
    question = text[:match.start()]
    if suffix is not None:
        question += suffix[0]
        place = place[:suffix.start()]
    parts = [part.strip() for part in place.split(",")]
    if not 1 <= len(parts) <= 3 or not all(
        2 <= len(part) <= 36 and part[0].isalpha() and all(
            char.isalpha() or char in " -.'’" for char in part
        ) for part in parts
    ):
        return None
    folded = question.casefold().replace("’", "'")
    if not any(pattern.fullmatch(folded) for pattern in (_ENGLISH, _GERMAN_QUESTION, _GERMAN_NAMED_TOPIC)):
        return None
    period = weather_period(question)
    return (period, ", ".join(parts)) if period is not None else None


def weather_period(text: str) -> str | None:
    text = " ".join(text.casefold().replace("’", "'").strip(" ?!.").split())
    words = set(re.findall(r"\b\w+\b", text))
    if words & {"übermorgen", "vorgestern"} or re.search(r"\bnächste[nsrm]? (woche|monat)\b", text):
        return None
    if "wetter" not in words and not (_ENGLISH.fullmatch(text) or _GERMAN_QUESTION.fullmatch(text)):
        return None
    periods = {PERIODS[word] for word in words & PERIODS.keys()}
    if len(periods) > 1:
        return None
    return next(iter(periods), "today")
