"""A short-lived, single-use continuation for explicit desktop requests."""

from __future__ import annotations

import re
from collections.abc import Callable
from dataclasses import dataclass, field
from threading import RLock
from time import monotonic
from uuid import uuid4

from luma.core.command import Intent
from luma.core.execution import ActionResult

LIFETIME = 120
CANCEL = frozenset({"cancel", "cancel request", "never mind", "decline", "abbrechen", "ablehnen", "vergiss es"})


def normalize(text: str) -> str:
    text = " ".join(text.casefold().strip().rstrip(".!?").split())
    return re.sub(r"^(?:hey )?luma(?:[,:] *)? ", "", text)


@dataclass(frozen=True, slots=True)
class Choice:
    label: str
    answer: str
    editor: str = ""


@dataclass(frozen=True, slots=True)
class Resolution:
    intent: Intent
    value: object
    automatic: bool = False


@dataclass(frozen=True, slots=True)
class PendingRequest:
    intent: Intent
    original: str
    established: object
    missing: str
    question: str
    accept: Callable[[str], object | None]
    advance: Callable[[object], PendingRequest | Resolution | ActionResult]
    choices: tuple[Choice, ...] = ()
    authorization: str = "existing permissions"
    detail: tuple[str, ...] = ()
    token: str = field(default_factory=lambda: uuid4().hex)
    expires: float = field(default_factory=lambda: monotonic() + LIFETIME)

    def answer(self, text: str) -> object | None:
        lowered = normalize(text)
        for choice in self.choices:
            if not choice.editor and lowered == normalize(choice.label):
                return self.accept(choice.answer)
        return self.accept(text)

    def reply_shaped(self, text: str) -> bool:
        value = normalize(text)
        if value.startswith(("actually ", "actually,", "make it ", "change the ", "stattdessen ")):
            return True
        if self.missing in {"date", "time", "duration", "date and time"}:
            return bool(re.fullmatch(
                r"(?:(?:about|at|on|for|um|am|für) )?\d[\d :./-]*(?:am|pm|uhr|minutes?|mins?|hours?|stunden?)?",
                value,
            ))
        return self.missing == "format" and bool(re.fullmatch(r"(?:to |as )[a-z0-9]{2,12}", value))

    @property
    def actions(self) -> tuple[str, ...]:
        dismissal = "Decline" if self.missing == "approval" else "Cancel"
        return (*tuple(choice.label for choice in self.choices), dismissal)


class Clarifications:
    def __init__(self) -> None:
        self._lock = RLock()
        self._pending: PendingRequest | None = None

    def current(self) -> PendingRequest | None:
        with self._lock:
            if self._pending is not None and self._pending.expires <= monotonic():
                self._pending = None
            return self._pending

    def set(self, pending: PendingRequest) -> PendingRequest:
        with self._lock:
            self._pending = pending
            return pending

    def matches(self, text: str) -> bool:
        with self._lock:
            pending = self.current()
            return pending is not None and (
                normalize(text) in CANCEL or pending.answer(text) is not None or pending.reply_shaped(text)
            )

    def clear(self, token: str | None = None) -> str:
        with self._lock:
            pending = self._pending
            if pending is None or token is not None and token != pending.token:
                return ""
            self._pending = None
            return pending.token

    def reply(self, text: str, token: str | None = None) -> PendingRequest | Resolution | ActionResult:
        with self._lock:
            pending = self.current()
            if pending is None or token is not None and token != pending.token:
                return ActionResult("That request has expired.", False, "clarification_expired", log=False)
            if normalize(text) in CANCEL:
                self._pending = None
                return ActionResult("Request cancelled.", True, log=False)
            value = pending.answer(text)
            if value is None:
                return pending
            result = pending.advance(value)
            self._pending = result if isinstance(result, PendingRequest) else None
            return result


clarifications = Clarifications()
