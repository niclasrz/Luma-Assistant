"""Spoken or typed answers to the calendar question the Dynamic Island is showing.

The island asks before an event is added and offers Undo afterwards. While it does, a short reply such as
“yes”, “no”, “undo” or “ja bitte” answers it. Only the next request can answer: anything else said or typed
first leaves the question to the island's buttons.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, replace
from threading import Lock
from typing import Literal

Kind = Literal["add", "undo"]
Choice = Literal["add", "cancel", "undo"]


@dataclass(frozen=True)
class Question:
    kind: Kind
    title: str
    german: bool = False
    superseded: bool = False


@dataclass(frozen=True)
class Answer:
    choice: Choice
    german: bool


def _phrases(*options: str) -> str:
    return "(?:" + "|".join(options) + ")"


# A bare “okay” or “thank you” is left out: speech recognition also produces them from background sound.
_YES = _phrases(
    "yes", "yeah", "yep", "yup", "sure", "of course", "absolutely", "correct", "confirm", "confirmed",
    "sounds good", "looks good", "go ahead", "go for it", "do it", "add it", "add that", "add", "save it",
    "put it in",
)
_JA = _phrases(
    "ja", "jawohl", "genau", "klar", "gerne", "gern", "passt", "richtig", "einverstanden", "bestätigen",
    "eintragen", "trag es ein", "trag's ein", "trags ein", "trag das ein", "trag ihn ein", "trag sie ein",
    "mach das", "mach es", "mach's", "machs", "speichern", "speicher es",
)
_NO = _phrases(
    "no", "nope", "nah", "cancel", "cancel it", "cancel that", "don't", "do not", "don't add it", "do not add it",
    "don't add that", "never mind", "nevermind", "forget it", "forget about it", "skip it", "not now", "stop",
)
_NEIN = _phrases(
    "nein", "nee", "nö", "abbrechen", "nicht eintragen", "lass es", "lass das", "doch nicht", "vergiss es",
    "vergiss das", "stopp", "bloß nicht",
)
_UNDO = _phrases(
    "undo", "undo it", "undo that", "take it back", "remove it", "remove that", "delete it", "delete that",
    "cancel it", "cancel that",
)
_RUECKGAENGIG = _phrases(
    "rückgängig", "mach das rückgängig", "mach es rückgängig", "mach's rückgängig", "rückgängig machen",
    "wieder entfernen", "entfern es", "entferne es", "entfernen", "lösch das", "lösch es", "lösche es", "löschen",
    "wieder löschen", "doch nicht",
)

_ANSWERS: dict[Kind, tuple[tuple[re.Pattern[str], Choice, bool], ...]] = {
    "add": (
        (re.compile(rf"(?:(?:yes|yeah|yep|sure|ok|okay|alright|all right) )?(?:please )?{_YES}(?: please)?"
                    r"(?: thanks| thank you)?"), "add", False),
        (re.compile(rf"(?:(?:ja|okay|ok|gut|klar) )?(?:bitte )?{_JA}(?: bitte)?(?: danke)?"), "add", True),
        (re.compile(rf"(?:(?:no|nope|oh|ok|okay) )?{_NO}(?: thanks| thank you)?"), "cancel", False),
        (re.compile(rf"(?:(?:nein|nee|ach|ok|okay) )?{_NEIN}(?: danke| bitte)?"), "cancel", True),
    ),
    "undo": (
        (re.compile(rf"(?:(?:oh no|oops|wait|actually|no) )?(?:please )?{_UNDO}(?: please)?"), "undo", False),
        (re.compile(rf"(?:(?:oh nein|ups|halt|nein|warte) )?(?:bitte )?{_RUECKGAENGIG}(?: bitte)?"), "undo", True),
    ),
}

_lock = Lock()
_question: Question | None = None


def ask(kind: Kind, title: str, *, german: bool = False) -> None:
    """The island now shows this question."""
    global _question
    with _lock:
        _question = Question(kind, title, german)


def close() -> None:
    """The island no longer shows a calendar question."""
    global _question
    with _lock:
        _question = None


def asking() -> Question | None:
    """The question a reply can still answer."""
    question = _question
    return None if question is None or question.superseded else question


def _normalize(text: str) -> str:
    lowered = text.casefold().replace("’", "'")
    lowered = re.sub(r"[.,!?…;:\"“”„«»]+", " ", lowered)
    lowered = " ".join(lowered.split())
    lowered = re.sub(r"^(?:hey )?luma ", "", lowered)
    return re.sub(r" luma$", "", lowered)


def _match(question: Question | None, text: str) -> Answer | None:
    if question is None or question.superseded:
        return None
    lowered = _normalize(text)
    if not lowered or len(lowered.split()) > 6:
        return None
    for pattern, choice, german in _ANSWERS[question.kind]:
        if pattern.fullmatch(lowered):
            return Answer(choice, german)
    return None


def parse(text: str) -> Answer | None:
    """The answer this text gives to the open question, without changing anything."""
    return _match(_question, text)


def read(text: str) -> Answer | None:
    """Like parse, but any other request first leaves the question to the island's buttons."""
    global _question
    with _lock:
        question = _question
        answer = _match(question, text)
        if answer is None and question is not None and text.strip():
            _question = replace(question, superseded=True)
    return answer


def reply(answer: Answer, question: Question) -> str:
    """What Luma says while the island carries out the answer."""
    title = question.title
    if answer.choice == "add":
        return f"„{title}“ wird eingetragen." if answer.german else f"Adding “{title}” to your calendar."
    if answer.choice == "undo":
        return f"„{title}“ wird wieder entfernt." if answer.german else f"Removing “{title}” from your calendar."
    return "Okay, nichts eingetragen." if answer.german else "Okay. Nothing was added to your calendar."
