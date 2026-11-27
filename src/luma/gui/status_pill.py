"""Project accepted UI events into a short, privacy-safe status indication."""

from __future__ import annotations

from dataclasses import dataclass
from enum import Enum, auto
from math import ceil
from time import monotonic
from typing import Literal, Protocol

from PySide6.QtCore import QObject, QTimer

PILL_ENABLED = "notch_status_enabled"
PILL_WITHOUT_NOTCH = "notch_status_without_notch"
Source = Literal["voice", "chat", "image", "pdf", "media", "power", "automation"]


class Status(Enum):
    WAKE = auto()
    LISTENING = auto()
    LISTENING_AFTER_WAKE = auto()
    THINKING = auto()
    READY = auto()
    ERROR = auto()
    CONVERTING = auto()
    CONVERTED = auto()
    AWAKE = auto()
    AWAKE_ENDED = auto()
    AUTOMATION = auto()


_LABELS = {
    Status.WAKE: "Wake word detected",
    Status.LISTENING: "Listening",
    Status.LISTENING_AFTER_WAKE: "Listening · wake word",
    Status.THINKING: "Thinking",
    Status.READY: "Answer ready",
    Status.ERROR: "Check Luma",
    Status.CONVERTING: "Converting",
    Status.CONVERTED: "Conversion complete",
    Status.AWAKE: "Keep Awake active",
    Status.AWAKE_ENDED: "Keep Awake ended",
    Status.AUTOMATION: "Automation complete",
}


@dataclass(frozen=True, slots=True)
class Indication:
    status: Status
    done: int = 0
    total: int = 0

    @property
    def label(self) -> str:
        # Workers never supply text to this surface. Even a system-level screen
        # recorder can only see a fixed caption and, where known, progress counts.
        if self.status is Status.CONVERTING and 0 <= self.done <= self.total <= 9999 and self.total:
            return f"Converting · {self.done}/{self.total}"
        return _LABELS[self.status]


class Renderer(Protocol):
    def present(self, indication: Indication) -> bool: ...
    def hide(self) -> None: ...
    def close(self) -> None: ...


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

    def begin(self, source: Source, status: Status, done: int = 0, total: int = 0) -> None:
        if source == "voice" and status is Status.LISTENING and self._brief == (source, Indication(Status.WAKE)):
            status = Status.LISTENING_AFTER_WAKE
        indication = Indication(status, done, total)
        prior = self._active.get(source)
        if prior == indication:
            return
        self._active[source] = indication
        if prior is None or source in ("voice", "chat"):
            self._brief = None
            self._expiry.stop()
        if prior is not None and status is Status.CONVERTING:
            remaining = 0.25 - (monotonic() - self._last_paint)
            if remaining > 0 and self._visible is not None and self._visible.status is Status.CONVERTING:
                if not self._progress.isActive():
                    self._progress.start(ceil(remaining * 1000))
                return
        self._render()

    def finish(self, source: Source, status: Status | None = None, *, only_active: bool = False) -> None:
        previous = self._active.pop(source, None)
        if only_active and previous is None:
            return
        if status is None:
            if previous is not None:
                self._render()
            return
        if any(owner in self._active for owner in ("voice", "chat")):
            self._render()
            return
        self._brief = (source, Indication(status))
        self._expiry.stop()
        if self._render():
            self._expiry.start(700 if status is Status.WAKE else 2600)
        else:
            self._brief = None

    def refresh(self) -> None:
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
        chosen = self._active.get("voice") or self._active.get("chat")
        if chosen is None:
            chosen = self._brief[1] if self._brief is not None else next(iter(self._active.values()), None)
        if chosen is None:
            if self._visible is not None:
                self.renderer.hide()
            self._visible = None
            return False
        if force or self._visible != chosen:
            self._visible = chosen if self.renderer.present(chosen) else None
            self._last_paint = monotonic()
        return self._visible is not None
