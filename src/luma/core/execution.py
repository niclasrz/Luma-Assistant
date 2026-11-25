"""Typed, allowlisted action dispatch shared by voice, CLI and future UI.

A model can propose a Command, but cannot register tools or bypass the
per-request allowed-intent scope.
"""

from __future__ import annotations

from collections.abc import Callable, Collection
from dataclasses import dataclass

from luma.core.command import Command, Intent


@dataclass(frozen=True, slots=True)
class ActionRequest:
    command: Command
    input_text: str
    source: str = "text"
    stop_requested: Callable[[], bool] | None = None

    def check_cancel(self) -> None:
        if self.stop_requested is not None and self.stop_requested():
            raise InterruptedError("Action cancelled.")


@dataclass(frozen=True, slots=True)
class ActionResult:
    text: str
    success: bool
    error_code: str | None = None
    # Preserve the existing interactive file-selection logging behavior.
    log: bool = True


ActionHandler = Callable[[ActionRequest], ActionResult]


class ActionRegistry:
    """Dispatch only explicitly registered intents; never arbitrary OS calls."""

    def __init__(self) -> None:
        self._handlers: dict[Intent, ActionHandler] = {}

    def register(self, intent: Intent, handler: ActionHandler) -> None:
        if not isinstance(intent, Intent) or intent is Intent.UNKNOWN:
            raise ValueError("Only explicit supported intents may be registered.")
        if intent in self._handlers:
            raise ValueError(f"Capability already registered: {intent.value}")
        self._handlers[intent] = handler

    def dispatch(
        self,
        request: ActionRequest,
        *,
        allowed_intents: Collection[Intent] | None = None,
    ) -> ActionResult:
        intent = request.command.intent
        if allowed_intents is not None and intent not in allowed_intents:
            return ActionResult("Permission denied.", False, "permission_denied")
        request.check_cancel()
        handler = self._handlers.get(intent)
        if handler is None:
            return ActionResult("Unknown command.", False, "unknown_command")
        return handler(request)
