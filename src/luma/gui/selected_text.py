"""One-shot selected-content workers for the Assistant."""

from __future__ import annotations

from PySide6.QtCore import QSettings, QThread, Signal
from PySide6.QtWidgets import QWidget

from luma.ai.backend import ChatMessage, LocalRuntimeUnavailableError
from luma.ai.context import ContextLimitError
from luma.selection import Capture, SelectionProvider, Status, capture_selection
from luma.selection.actions import answer_selection

APPROVALS_KEY = "selection/approved_apps"

STATUS_TEXT = {
    Status.EMPTY: "No text selected. Select a passage and try again, or paste it here.",
    Status.UNSUPPORTED: "This app or control does not expose a supported selection. You can paste text here.",
    Status.PROTECTED: "Luma cannot read this protected field or app.",
    Status.PERMISSION: "Selection access is unavailable. You can paste text here.",
    Status.STALE: "The source changed. Select the text again and retry.",
    Status.TOO_LONG: "Select or paste a shorter passage, up to 4,000 UTF-16 units.",
    Status.MULTIPLE: "Select one continuous passage and try again.",
    Status.UNAVAILABLE: "Luma could not read this selection. You can paste the passage here.",
}


def approved_apps(settings: QSettings) -> set[str]:
    saved = settings.value(APPROVALS_KEY, [], type=list)
    return {value for value in saved if isinstance(value, str)} if isinstance(saved, list) else set()


class CaptureWorker(QThread):
    completed = Signal(object)

    def __init__(self, approved: set[str], parent: QWidget, provider: SelectionProvider | None = None) -> None:
        super().__init__(parent)
        self.approved = approved
        self.provider = provider

    def run(self) -> None:
        try:
            if self.provider is None:
                result = capture_selection(self.approved, self.isInterruptionRequested)
            else:
                result = capture_selection(self.approved, self.isInterruptionRequested, self.provider)
        except InterruptedError:
            return
        except (AttributeError, RuntimeError, TypeError, ValueError, OSError):
            result = Capture(Status.UNAVAILABLE)
        if not self.isInterruptionRequested():
            self.completed.emit(result)


class SelectionWorker(QThread):
    completed = Signal(str, str)

    def __init__(self, messages: list[ChatMessage], parent: QWidget) -> None:
        super().__init__(parent)
        self.messages = messages

    def run(self) -> None:
        answer, error = "", ""
        try:
            answer = answer_selection(self.messages, self.isInterruptionRequested)
        except InterruptedError:
            return
        except ContextLimitError:
            error = "The passage is too long for this model. Try a shorter selection."
        except (FileNotFoundError, LocalRuntimeUnavailableError):
            error = "Open Model Setup to install or configure an on-device model."
        except (OSError, RuntimeError, TypeError, ValueError):
            error = "The on-device model could not complete this action."
        finally:
            self.messages.clear()
        if not self.isInterruptionRequested():
            self.completed.emit(answer, error)
