"""Project accepted UI events into a short, privacy-safe status indication."""

from __future__ import annotations

import re
from dataclasses import dataclass, replace
from enum import Enum, auto
from math import ceil
from time import monotonic
from typing import Literal, Protocol

from PySide6.QtCore import QObject, QTimer, Signal

from luma.core.presentation import ResultCard
from luma.playback import COLLAPSE, EXPAND, Playback

PILL_ENABLED = "notch_status_enabled"
PILL_WITHOUT_NOTCH = "notch_status_without_notch"
PILL_PUBLIC_RESULTS = "notch_public_answer_previews"


def island_enabled(settings) -> bool:
    """On unless the user turned it off; Quiet mode no longer hides it."""
    return settings.value(PILL_ENABLED, True, type=bool) is True


def island_without_notch(settings) -> bool:
    return settings.value(PILL_WITHOUT_NOTCH, True, type=bool) is True


Source = Literal[
    "voice", "chat", "image", "pdf", "media", "power", "automation", "calendar", "files", "screen", "selection",
    "desktop", "confirm", "approval", "clarification", "update",
]


class Status(Enum):
    PLAYBACK = auto()
    WAKE = auto()
    LISTENING = auto()
    LISTENING_AFTER_WAKE = auto()
    RECOGNIZING = auto()
    UNDERSTANDING = auto()
    THINKING = auto()
    LOADING_MODEL = auto()
    GENERATING = auto()
    SEARCHING_WEB = auto()
    MARKET_QUOTE = auto()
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
    ORGANIZING = auto()
    ORGANIZING_FILES = auto()
    ADDING_EVENT = auto()


_LABELS = {
    Status.PLAYBACK: "Now Playing",
    Status.WAKE: "Wake word detected",
    Status.LISTENING: "Listening",
    Status.LISTENING_AFTER_WAKE: "Listening · wake word",
    Status.RECOGNIZING: "Recognizing speech…",
    Status.UNDERSTANDING: "Understanding…",
    Status.THINKING: "Thinking",
    Status.LOADING_MODEL: "Loading the local model…",
    Status.GENERATING: "Generating a response…",
    Status.SEARCHING_WEB: "Searching the web…",
    Status.MARKET_QUOTE: "Checking the market quote…",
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
    Status.ORGANIZING: "Looking at your Desktop…",
    Status.ORGANIZING_FILES: "Organizing your Desktop…",
    Status.ADDING_EVENT: "Updating your calendar…",
}
# Short values a result may show. Anything else falls back to the fixed caption.
_NUMBER = re.compile(r"[−-]?[0-9][0-9'’,. ]{0,14}(?:%|[a-zA-Z]{1,3})?")
_FORMAT = re.compile(r"[A-Z0-9]{2,5}")
_TIME = re.compile(r"(?:[01][0-9]|2[0-3]):[0-5][0-9]")
ACTIVE_STATES = frozenset({
    Status.LISTENING, Status.LISTENING_AFTER_WAKE, Status.RECOGNIZING, Status.UNDERSTANDING, Status.THINKING,
    Status.LOADING_MODEL, Status.GENERATING, Status.SEARCHING_WEB, Status.MARKET_QUOTE, Status.READING_SOURCES, Status.CONVERTING,
    Status.OCR, Status.SELECTED_TEXT, Status.SEARCHING_FILES, Status.CALENDAR, Status.WINDOWS, Status.SYSTEM_CHECK,
    Status.CONFIRMATION, Status.WEATHER, Status.ORGANIZING, Status.ORGANIZING_FILES, Status.ADDING_EVENT,
})
ERROR_STATES = frozenset({Status.ERROR, Status.OFFLINE})


_PROGRESS = {
    "searching": "Searching the web…",
    "reading": "Reading {count} sources…",
    "loading": "Loading the local model…",
    "weather": "Checking the weather…",
    "generating": "Generating a response…",
    "indexing": "Indexing approved folders…",
    "quote": "Getting the latest quote…",
    "calendar": "Checking your calendar…",
}


def activity_text(stage: str, count: int = 0) -> str:
    """Describe a chat or voice stage for the status line beneath the orb or in the panel."""
    text = _PROGRESS.get(stage, "")
    return "Reading 1 source…" if stage == "reading" and count == 1 else text.format(count=count)


# The island grows with its content up to this many lines; the full answer stays in Luma.
MAX_LINES = 3


class Presentation(Enum):
    COMPACT = auto()
    OPERATION = auto()
    TEXT = auto()
    STRUCTURED = auto()
    PLAYBACK = auto()


_OPERATION_DETAILS = {
    Status.SEARCHING_WEB: "Looking for public sources",
    Status.READING_SOURCES: "Checking pages for relevant passages",
    Status.LOADING_MODEL: "Preparing on-device inference",
    Status.CONFIRMATION: "Review the request in Luma",
    Status.ORGANIZING_FILES: "Every move can be undone",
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
    # Buttons the island offers, such as Approve and Review. Only interactive renderers show them.
    actions: tuple[str, ...] = ()
    playback: Playback | None = None
    expanded: bool = False

    @property
    def presentation(self) -> Presentation:
        if self.playback is not None:
            return Presentation.PLAYBACK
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
            return "\n".join(self.card.rows[:MAX_LINES])
        if self.text:
            return self.text
        if self.status is Status.CONVERTING and self.total > 0:
            return "Conversion in progress"
        return _OPERATION_DETAILS.get(self.status, "")

    @property
    def title(self) -> str:
        if self.playback is not None:
            return self.playback.title if self.expanded else self.playback.state
        return self.card.title if self.card is not None else self.label

    @property
    def active(self) -> bool:
        return self.status in ACTIVE_STATES

    @property
    def label(self) -> str:
        # Status captions use validated values, independently of result previews.
        status, value = self.status, self.value
        counted = 0 <= self.done <= self.total <= 9999 and self.total
        if status is Status.AWAKE and value:
            return value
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

    # The source that asked and the button the user chose.
    action_chosen = Signal(str, str)
    playback_action = Signal(str, str, object)

    def __init__(self, renderer: Renderer, parent: QObject | None = None) -> None:
        super().__init__(parent)
        self.renderer = renderer
        # Renderers that can show buttons report the user's choice through this callback.
        self.interactive = hasattr(renderer, "on_action")
        if self.interactive:
            renderer.on_action = self._chosen  # type: ignore[attr-defined]
        if hasattr(renderer, "on_playback_action"):
            renderer.on_playback_action = self._chosen  # type: ignore[attr-defined]
        if hasattr(renderer, "on_seek"):
            renderer.on_seek = self._seek  # type: ignore[attr-defined]
        self._media: Playback | None = None
        self._awake = ""
        self._expanded = False
        self._tasks = True
        self._controls = True
        self._active: dict[Source, Indication] = {}
        self._brief: tuple[Source, Indication] | None = None
        self._visible: Indication | None = None
        self._brief_presented = False
        self._last_paint = 0.0
        self._expiry = QTimer(self)
        self._expiry.setSingleShot(True)
        self._expiry.timeout.connect(self._expire)
        self._progress = QTimer(self)
        self._progress.setSingleShot(True)
        self._progress.timeout.connect(self._render)
        self._retry = QTimer(self)
        self._retry.setSingleShot(True)
        self._retry.setInterval(400)
        self._retry.timeout.connect(self._render)

    @property
    def has_active_task(self) -> bool:
        return bool(self._active)

    def choices_visible(self, source: Source) -> bool:
        item = self._active.get(source)
        return item is not None and item == self._visible and bool(item.actions)

    def begin(self, source: Source, status: Status, done: int = 0, total: int = 0, value: str = "") -> None:
        if not self._tasks:
            return
        if source == "voice" and status is Status.LISTENING and self._brief == (source, Indication(Status.WAKE)):
            status = Status.LISTENING_AFTER_WAKE
        indication = Indication(status, done, total, value)
        prior = self._active.get(source)
        if prior == indication:
            return
        self._active.pop(source, None)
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
        if not self._tasks and status is not None:
            return
        previous = self._active.pop(source, None)
        if only_active and previous is None:
            return
        if status is None:
            if previous is not None:
                self._render()
            return
        if any(owner in self._active for owner in ("approval", "clarification", "confirm", "voice", "chat")):
            self._render()
            return
        # Cap raw content before native measurement. The full answer stays in Luma.
        preview = " ".join(text.split())
        if len(preview) > 320:
            preview = preview[:319].rstrip() + "…"
        brief = Indication(status, done, total, value, preview, card)
        self._brief = (source, brief)
        self._brief_presented = False
        # Allow a short recovery window for a result completed while the screen is changing.
        self._expiry.start(700 if status is Status.WAKE else 8_000)
        self._render()

    def ask(self, source: Source, card: ResultCard, actions: tuple[str, ...]) -> bool:
        """Show a question with buttons until the source finishes it; False when it can't be shown."""
        if not self._tasks or not self.interactive or not actions:
            return False
        self._active[source] = Indication(Status.CONFIRMATION, card=card, actions=actions)
        self._brief = None
        self._expiry.stop()
        if self._render(force=True) and self._visible is not None and self._visible.actions:
            return True
        self._active.pop(source, None)
        self._render()
        return False

    def _chosen(self, action: str) -> None:
        visible = self._visible
        if visible is not None and visible.playback is not None:
            if action in (EXPAND, COLLAPSE):
                self._expanded = action == EXPAND
                self._render()
            elif action in visible.actions:
                self.playback_action.emit(visible.playback.key, action, None)
            return
        source = next(
            (name for name, item in self._active.items() if item == visible and action in item.actions), None,
        )
        if source is not None:
            self.action_chosen.emit(source, action)

    def _seek(self, fraction: float) -> None:
        visible = self._visible
        if visible is not None and visible.expanded and visible.playback is not None and visible.playback.seek:
            self.playback_action.emit(visible.playback.key, "Seek", fraction)

    def set_prefs(self, *, tasks: bool, controls: bool) -> None:
        if self._tasks and not tasks:
            self._active = {source: item for source, item in self._active.items() if item.actions}
            self._brief = None
            self._expiry.stop()
        self._tasks, self._controls = tasks, controls
        self._render()

    def playback(self, media: Playback | None) -> None:
        if media is None or self._media is None or self._media.key != media.key:
            self._expanded = False
        self._media = media
        self._render()

    def refresh(self, *, public_results: bool = True) -> None:
        if not public_results and self._brief is not None and self._brief[1].text:
            source, brief = self._brief
            self._brief = source, replace(brief, text="")
        self._render(force=True)

    def awake(self, label: str) -> None:
        if self._awake != label:
            self._awake = label
            self._render()

    def clear(self) -> None:
        self._active.clear()
        self._awake = ""
        self._media = None
        self._expanded = False
        self._brief = None
        self._visible = None
        self._expiry.stop()
        self._progress.stop()
        self._retry.stop()
        self.renderer.hide()

    def close(self) -> None:
        self.clear()
        self.renderer.close()

    def _expire(self) -> None:
        self._brief = None
        self._render()

    def _render(self, *, force: bool = False) -> bool:
        self._progress.stop()
        self._retry.stop()
        chosen = self._active.get("approval") or self._active.get("clarification") or self._active.get("confirm")
        if chosen is None:
            chosen = next((self._active[source] for source in reversed(self._active) if source in ("voice", "chat")), None)
        if chosen is None:
            chosen = self._brief[1] if self._brief is not None else next(reversed(self._active.values()), None)
        if chosen is None and self._media is not None:
            media = self._media
            if not self._controls:
                media = replace(media, actions=(), seek=False)
            if not self._expanded:
                media = replace(media, position=None)
            actions = (*media.actions, COLLAPSE) if self._expanded else (EXPAND,)
            chosen = Indication(Status.PLAYBACK, actions=actions, playback=media, expanded=self._expanded)
        if chosen is None and self._awake and self._tasks:
            chosen = Indication(Status.AWAKE, value=self._awake)
        if chosen is None:
            if self._visible is not None:
                self.renderer.hide()
            self._visible = None
            return False
        if force or self._visible != chosen:
            self._visible = chosen if self.renderer.present(chosen) else None
            self._last_paint = monotonic()
        if self._visible is None:
            self._retry.start()
        elif self._brief is not None and self._brief[1] is chosen and not self._brief_presented:
            self._brief_presented = True
            if chosen.presentation in (Presentation.TEXT, Presentation.STRUCTURED):
                duration = min(12_000, max(5_500, 2_200 + len(chosen.detail) * 30))
            elif chosen.status is Status.WAKE:
                duration = 700
            else:
                duration = 3600 if chosen.status in ERROR_STATES or chosen.value or chosen.total else 2600
            self._expiry.start(duration)
        return self._visible is not None
