"""Deterministic commands for on-demand system information and idle sleep."""

import re
from dataclasses import dataclass
from typing import Literal

Kind = Literal["ram", "slow", "battery", "storage", "keep", "stop"]
MIN_SECONDS = 60
MAX_SECONDS = 24 * 60 * 60

_NUMBERS = ("zero", "one", "two", "three", "four", "five", "six", "seven", "eight",
            "nine", "ten", "eleven", "twelve", "thirteen", "fourteen", "fifteen",
            "sixteen", "seventeen", "eighteen", "nineteen", "twenty")


class DiagnosticsError(RuntimeError):
    pass


@dataclass(frozen=True, slots=True)
class Request:
    kind: Kind
    seconds: int | None = None


def parse(text: str) -> Request | None:
    text = text.replace("’", "'")
    queries: dict[str, Kind] = {
        "what's using the most ram": "ram", "what is using the most ram": "ram",
        "what's using the most memory": "ram", "what is using the most memory": "ram",
        "why is my mac running slowly": "slow", "why is my computer running slowly": "slow",
        "why is my pc running slowly": "slow", "why is my computer slow": "slow",
        "what's draining my battery": "battery", "what is draining my battery": "battery",
        "how much free storage do i have": "storage", "how much free disk space do i have": "storage",
    }
    if text in queries:
        return Request(queries[text])
    if re.fullmatch(r"(?:stop keeping (?:my|the) (?:mac|pc|computer) awake|stop keep awake)", text):
        return Request("stop")
    if re.match(r"keep (?:my|the) (?:mac|pc|computer) awake\b", text):
        match = re.fullmatch(
            r"keep (?:my|the) (?:mac|pc|computer) awake for ([a-z]+(?:[ -][a-z]+)?|\d{1,4}) (hours?|minutes?)", text,
        )
        if match is None:
            return Request("keep")
        word = match[1]
        if word.isascii() and word.isdecimal():
            count = int(word)
        elif word in _NUMBERS:
            count = _NUMBERS.index(word)
        else:
            major, _, minor = word.replace("-", " ").partition(" ")
            count = 20 + _NUMBERS.index(minor) if major == "twenty" and minor in _NUMBERS[1:10] else 0
        seconds = count * (3600 if match[2].startswith("hour") else 60)
        return Request("keep", seconds if MIN_SECONDS <= seconds <= MAX_SECONDS else None)
    return None
