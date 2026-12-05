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
# Speech transcripts and quick typing drop apostrophes ("whats", "hows", "tomorrows"), and a day's
# possessive ("tomorrow's weather") names the day itself.
_CONTRACTED = re.compile(r"\b(what|how)s\b")
_POSSESSIVE_DAY = re.compile(r"\b(today|tonight|tomorrow|yesterday)'?s\b")


def expand_contractions(text: str) -> str:
    """Restore dropped apostrophes in question words and reduce day possessives; expects casefolded text."""
    return _POSSESSIVE_DAY.sub(r"\1", _CONTRACTED.sub(r"\1's", text))


def weather_period(text: str) -> str | None:
    text = expand_contractions(" ".join(text.casefold().replace("’", "'").strip(" ?!.").split()))
    words = set(re.findall(r"\b\w+\b", text))
    if words & {"übermorgen", "vorgestern"} or re.search(r"\bnächste[nsrm]? (woche|monat)\b", text):
        return None
    if "wetter" not in words and not (_ENGLISH.fullmatch(text) or _GERMAN_QUESTION.fullmatch(text)):
        return None
    periods = {PERIODS[word] for word in words & PERIODS.keys()}
    if len(periods) > 1:
        return None
    return next(iter(periods), "today")
