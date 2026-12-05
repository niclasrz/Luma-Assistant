"""Project accepted UI events into a short, privacy-safe status indication."""

from __future__ import annotations

import re
from dataclasses import dataclass
from enum import Enum, auto
from math import ceil
from time import monotonic
from typing import Literal, Protocol

from PySide6.QtCore import QObject, QTimer

from luma.core.presentation import ResultCard

PILL_ENABLED = "notch_status_enabled"
PILL_WITHOUT_NOTCH = "notch_status_without_notch"
PILL_PUBLIC_RESULTS = "notch_public_answer_previews"
Source = Literal[
    "voice", "chat", "image", "pdf", "media", "power", "automation", "calendar", "files", "screen", "selection",
    "desktop", "confirm",
]


class Status(Enum):
    WAKE = auto()
    LISTENING = auto()
    LISTENING_AFTER_WAKE = auto()
    RECOGNIZING = auto()
    UNDERSTANDING = auto()
    THINKING = auto()
    LOADING_MODEL = auto()
    GENERATING = auto()
    SEARCHING_WEB = auto()
    READING_SOURCES = auto()
    WEATHER = auto()
    READY = auto()
    ERROR = auto()
    OFFLINE = auto()
    CANCELLED = auto()
    CONVERTING = auto()
    CONVERTED = auto()
    OCR = auto()
    SELECTED_TEXT = auto()
    SEARCHING_FILES = auto()
    FILES_FOUND = auto()
    CALENDAR = auto()
    EVENTS = auto()
    NEXT_EVENT = auto()
    WINDOWS = auto()
    SYSTEM_CHECK = auto()
    CONFIRMATION = auto()
    RESULT = auto()
    BATTERY = auto()
    DONE = auto()
    AWAKE = auto()
    AWAKE_ENDED = auto()
    AUTOMATION = auto()


_LABELS = {
    Status.WAKE: "Wake word detected",
    Status.LISTENING: "Listening",
    Status.LISTENING_AFTER_WAKE: "Listening · wake word",
    Status.RECOGNIZING: "Recognizing speech…",
    Status.UNDERSTANDING: "Understanding…",
    Status.THINKING: "Thinking",
    Status.LOADING_MODEL: "Loading the local model…",
    Status.GENERATING: "Generating a response…",
    Status.SEARCHING_WEB: "Searching the web…",
    Status.READING_SOURCES: "Reading sources…",
    Status.WEATHER: "Checking the weather…",
    Status.READY: "Answer ready",
    Status.ERROR: "Check Luma",
    Status.OFFLINE: "Unable to connect",
    Status.CANCELLED: "Cancelled",
    Status.CONVERTING: "Converting",
    Status.CONVERTED: "Conversion complete",
    Status.OCR: "Recognizing text…",
    Status.SELECTED_TEXT: "Analyzing selected text…",
    Status.SEARCHING_FILES: "Searching files…",
    Status.FILES_FOUND: "No files found",
    Status.CALENDAR: "Checking Calendar…",
    Status.EVENTS: "No events",
    Status.NEXT_EVENT: "Calendar updated",
    Status.WINDOWS: "Arranging windows…",
    Status.SYSTEM_CHECK: "Checking your computer…",
    Status.CONFIRMATION: "Awaiting confirmation…",
    Status.RESULT: "Done",
    Status.BATTERY: "Battery checked",
    Status.DONE: "Done",
    Status.AWAKE: "Keep Awake active",
    Status.AWAKE_ENDED: "Keep Awake ended",
    Status.AUTOMATION: "Automation complete",
}
# Short values a result may show. Anything else falls back to the fixed caption.
_NUMBER = re.compile(r"[−-]?[0-9][0-9'’,. ]{0,14}(?:%|[a-zA-Z]{1,3})?")
_FORMAT = re.compile(r"[A-Z0-9]{2,5}")
_TIME = re.compile(r"(?:[01][0-9]|2[0-3]):[0-5][0-9]")
ACTIVE_STATES = frozenset({
    Status.LISTENING, Status.LISTENING_AFTER_WAKE, Status.RECOGNIZING, Status.UNDERSTANDING, Status.THINKING,
    Status.LOADING_MODEL, Status.GENERATING, Status.SEARCHING_WEB, Status.READING_SOURCES, Status.CONVERTING,
    Status.OCR, Status.SELECTED_TEXT, Status.SEARCHING_FILES, Status.CALENDAR, Status.WINDOWS, Status.SYSTEM_CHECK,
    Status.CONFIRMATION, Status.WEATHER,
})
ERROR_STATES = frozenset({Status.ERROR, Status.OFFLINE})


_PROGRESS = {
    "searching": "Searching the web…",
    "reading": "Reading {count} sources…",
    "loading": "Loading the local model…",
    "weather": "Checking the weather…",
    "generating": "Generating a response…",
}


def activity_text(stage: str, count: int = 0) -> str:
    """Describe a chat or voice stage for the status line beneath the orb or in the panel."""
    text = _PROGRESS.get(stage, "")
    return "Reading 1 source…" if stage == "reading" and count == 1 else text.format(count=count)


class Presentation(Enum):
    COMPACT = auto()
    OPERATION = auto()
    TEXT = auto()
    STRUCTURED = auto()


_OPERATION_DETAILS = {
    Status.SEARCHING_WEB: "Looking for public sources",
    Status.READING_SOURCES: "Checking pages for relevant passages",
    Status.LOADING_MODEL: "Preparing on-device inference",
    Status.CONFIRMATION: "Review the request in Luma",
}


@dataclass(frozen=True, slots=True)
class Indication:
    status: Status
    done: int = 0
    total: int = 0
    # A validated value such as a number, a time or a file format. Never free text.
    value: str = ""
    text: str = ""
    card: ResultCard | None = None

    @property
    def presentation(self) -> Presentation:
        if self.card is not None:
            return Presentation.STRUCTURED
        if self.text:
            return Presentation.TEXT
        if self.detail:
            return Presentation.OPERATION
        return Presentation.COMPACT

    @property
    def detail(self) -> str:
        if self.card is not None:
            return "\n".join(self.card.rows[:4])
        if self.text:
            return self.text
        if self.status is Status.CONVERTING and self.total > 0:
            return "Conversion in progress"
        return _OPERATION_DETAILS.get(self.status, "")

    @property
    def title(self) -> str:
        return self.card.title if self.card is not None else self.label

    @property
    def active(self) -> bool:
        return self.status in ACTIVE_STATES

    @property
    def label(self) -> str:
        # Status captions use validated values, independently of result previews.
        status, value = self.status, self.value
        counted = 0 <= self.done <= self.total <= 9999 and self.total
        if status is Status.CONVERTING:
            target = f"Converting to {value}" if _FORMAT.fullmatch(value) else "Converting"
            if counted:
                progress = f"{self.done}%" if self.total == 100 and self.value == "%" else f"{self.done}/{self.total}"
                return f"{target} · {progress}"
            return target
        if status is Status.READING_SOURCES and 0 < self.total <= 99:
            return "Reading 1 source…" if self.total == 1 else f"Reading {self.total} sources…"
        if status is Status.FILES_FOUND and 0 < self.total <= 9999:
            return "1 file found" if self.total == 1 else f"{self.total:,} files found"
        if status is Status.EVENTS and 0 < self.total <= 999:
            return "1 calendar event" if self.total == 1 else f"{self.total} calendar events"
        if status is Status.NEXT_EVENT and _TIME.fullmatch(value):
            return f"Next event · {value}"
        if status is Status.RESULT and _NUMBER.fullmatch(value):
            return f"Result · {value}"
        if status is Status.BATTERY and re.fullmatch(r"(?:100|[1-9]?[0-9])%", value):
            return f"Battery · {value}"
        return _LABELS[status]


class Renderer(Protocol):
    def present(self, indication: Indication) -> bool: ...
    def hide(self) -> None: ...
    def close(self) -> object: ...


class StatusPill(QObject):
    """Presentation state only. Workers and the orb still own the activities."""

    def __init__(self, renderer: Renderer, parent: QObject | None = None) -> None:
        super().__init__(parent)
        self.renderer = renderer
        self._active: dict[Source, Indication] = {}
        self._brief: tuple[Source, Indication] | None = None
        self._visible: Indication | None = None
        self._last_paint = 0.0
        self._expiry = QTimer(self)
        self._expiry.setSingleShot(True)
        self._expiry.timeout.connect(self._expire)
        self._progress = QTimer(self)
        self._progress.setSingleShot(True)
        self._progress.timeout.connect(self._render)

    def begin(self, source: Source, status: Status, done: int = 0, total: int = 0, value: str = "") -> None:
        if source == "voice" and status is Status.LISTENING and self._brief == (source, Indication(Status.WAKE)):
            status = Status.LISTENING_AFTER_WAKE
        indication = Indication(status, done, total, value)
        prior = self._active.get(source)
        if prior == indication:
            return
        self._active[source] = indication
        if prior is None or source in ("voice", "chat", "confirm"):
            self._brief = None
            self._expiry.stop()
        if prior is not None and status is Status.CONVERTING:
            remaining = 0.25 - (monotonic() - self._last_paint)
            if remaining > 0 and self._visible is not None and self._visible.status is Status.CONVERTING:
                if not self._progress.isActive():
                    self._progress.start(ceil(remaining * 1000))
                return
        self._render()

    def finish(
        self, source: Source, status: Status | None = None, *, only_active: bool = False, done: int = 0,
        total: int = 0, value: str = "", text: str = "", card: ResultCard | None = None,
    ) -> None:
        previous = self._active.pop(source, None)
        if only_active and previous is None:
            return
        if status is None:
            if previous is not None:
                self._render()
            return
        if any(owner in self._active for owner in ("confirm", "voice", "chat")):
            self._render()
            return
        # Cap raw content before native measurement. The full answer stays in Luma.
        preview = " ".join(text.split())
        if len(preview) > 320:
            preview = preview[:319].rstrip() + "…"
        brief = Indication(status, done, total, value, preview, card)
        self._brief = (source, brief)
        self._expiry.stop()
        if self._render():
            if brief.presentation in (Presentation.TEXT, Presentation.STRUCTURED):
                duration = min(12_000, max(5_500, 2_200 + len(brief.detail) * 30))
            elif status is Status.WAKE:
                duration = 700
            else:
                duration = 3600 if status in ERROR_STATES or value or total else 2600
            self._expiry.start(duration)
        else:
            self._brief = None

    def refresh(self, *, public_results: bool = True) -> None:
        if not public_results and self._brief is not None and self._brief[1].text:
            source, brief = self._brief
            self._brief = source, Indication(brief.status)
        self._render(force=True)

    def clear(self) -> None:
        self._active.clear()
        self._brief = None
        self._visible = None
        self._expiry.stop()
        self._progress.stop()
        self.renderer.hide()

    def close(self) -> None:
        self.clear()
        self.renderer.close()

    def _expire(self) -> None:
        self._brief = None
        self._render()

    def _render(self, *, force: bool = False) -> bool:
        self._progress.stop()
        chosen = self._active.get("confirm") or self._active.get("voice") or self._active.get("chat")
        if chosen is None:
            chosen = self._brief[1] if self._brief is not None else next(reversed(self._active.values()), None)
        if chosen is None:
            if self._visible is not None:
                self.renderer.hide()
            self._visible = None
            return False
        if force or self._visible != chosen:
            self._visible = chosen if self.renderer.present(chosen) else None
            self._last_paint = monotonic()
        return self._visible is not None
