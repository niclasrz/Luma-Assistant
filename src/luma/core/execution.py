"""Typed, allowlisted action dispatch shared by voice, CLI and future UI.

A model can propose a Command, but cannot register tools or bypass the
per-request allowed-intent scope.
"""

from __future__ import annotations

from collections.abc import Callable, Collection
from dataclasses import dataclass
from typing import TYPE_CHECKING

from luma.core.command import Command, Intent
from luma.core.presentation import ResultCard

if TYPE_CHECKING:
    from luma.knowledge import Citation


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
    card: ResultCard | None = None
    citation: Citation | None = None


ActionHandler = Callable[[ActionRequest], ActionResult]


@dataclass(frozen=True, slots=True)
class Capability:
    intent: Intent
    title: str
    log_input: bool = False


class ActionRegistry:
    """Dispatch only explicitly registered intents; never arbitrary OS calls."""

    def __init__(self) -> None:
        self._actions: dict[Intent, tuple[Capability, ActionHandler]] = {}

    def register(self, capability: Capability, handler: ActionHandler) -> None:
        intent = capability.intent
        if not isinstance(intent, Intent) or intent is Intent.UNKNOWN:
            raise ValueError("Only explicit supported intents may be registered.")
        if intent in self._actions:
            raise ValueError(f"Capability already registered: {intent.value}")
        self._actions[intent] = capability, handler

    def capability(self, intent: Intent) -> Capability | None:
        action = self._actions.get(intent)
        return action[0] if action is not None else None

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
        action = self._actions.get(intent)
        if action is None:
            return ActionResult("Unknown command.", False, "unknown_command")
        _, handler = action
        return handler(request)
