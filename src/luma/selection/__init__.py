"""One-shot, read-only capture from explicitly approved desktop apps."""

from __future__ import annotations

import sys
from collections.abc import Callable, Collection
from dataclasses import dataclass
from enum import Enum, auto
from typing import Protocol

MAX_SELECTION_UNITS = 4000
SHORTCUT_KEY = "selection/shortcut"


class Status(Enum):
    OK = auto()
    EMPTY = auto()
    UNSUPPORTED = auto()
    PROTECTED = auto()
    APP_APPROVAL = auto()
    PERMISSION = auto()
    STALE = auto()
    TOO_LONG = auto()
    MULTIPLE = auto()
    UNAVAILABLE = auto()


@dataclass(frozen=True, slots=True)
class Source:
    identifier: str
    name: str
    pid: int
    window: int = 0


@dataclass(frozen=True, slots=True)
class Capture:
    status: Status
    text: str = ""
    source: Source | None = None


class SelectionProvider(Protocol):
    def source(self) -> Source: ...
    def check_permission(self) -> None: ...
    def selected_text(self, source: Source) -> str: ...


class CaptureError(Exception):
    def __init__(self, status: Status) -> None:
        self.status = status
        super().__init__(status.name)


def validate_text(text: str) -> str:
    if not text.strip():
        raise CaptureError(Status.EMPTY)
    try:
        size = len(text.encode("utf-16-le")) // 2
    except UnicodeError as error:
        raise CaptureError(Status.UNAVAILABLE) from error
    if size > MAX_SELECTION_UNITS:
        raise CaptureError(Status.TOO_LONG)
    return text


def capture_selection(
    approved: Collection[str], cancelled: Callable[[], bool], provider: SelectionProvider | None = None,
) -> Capture:
    if cancelled():
        raise InterruptedError
    try:
        if provider is None:
            if sys.platform == "win32":
                from luma.selection.windows import WindowsSelection

                provider = WindowsSelection()
            elif sys.platform == "darwin":
                from luma.selection.macos import MacSelection

                provider = MacSelection()
            else:
                return Capture(Status.UNSUPPORTED)
        source = provider.source()
        if source.identifier not in approved:
            return Capture(Status.APP_APPROVAL, source=source)
        provider.check_permission()
        if cancelled():
            raise InterruptedError
        if provider.source() != source:
            return Capture(Status.STALE)
        text = validate_text(provider.selected_text(source))
        if cancelled():
            raise InterruptedError
        if provider.source() != source:
            return Capture(Status.STALE)
        return Capture(Status.OK, text=text, source=source)
    except CaptureError as error:
        return Capture(error.status)
    except (ImportError, OSError):
        return Capture(Status.UNAVAILABLE)
