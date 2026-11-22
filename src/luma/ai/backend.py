from typing import Protocol


class AIBackend(Protocol):
    """Gemeinsame Schnittstelle für KI-Backends."""

    def generate(self, prompt: str) -> str:
        """Erzeugt eine Textantwort für einen Prompt."""
        ...