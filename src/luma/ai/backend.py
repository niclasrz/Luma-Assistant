from collections.abc import Callable, Generator
from typing import Literal, Protocol, TypedDict


class LocalRuntimeUnavailableError(RuntimeError):
    """The optional inference dependency could not be loaded."""


class ChatMessage(TypedDict):
    role: Literal["system", "user", "assistant"]
    content: str


class AIBackend(Protocol):
    """Gemeinsame Schnittstelle für KI-Backends."""

    def generate(self, prompt: str) -> str:
        """Erzeugt eine Textantwort für einen Prompt."""
        ...


class ChatBackend(Protocol):
    def stream_chat(
        self,
        messages: list[ChatMessage],
        *,
        max_tokens: int,
        stop_requested: Callable[[], bool] | None = None,
    ) -> Generator[str, None, None]: ...


class LocalBackend(AIBackend, ChatBackend, Protocol):
    def close(self) -> None: ...
