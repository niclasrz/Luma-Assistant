"""Conservative local-only chat adapter, distinct from command execution."""

from __future__ import annotations

import re
from collections.abc import Sequence

from luma.ai.backend import AIBackend
from luma.memory.conversations import MAX_MESSAGE_LENGTH, Message

_TIME_SENSITIVE = re.compile(
    r"\b(?:latest|today'?s|right now|current population|population in 20\d\d|"
    r"live score|breaking news|stock price|exchange rate)\b",
    re.IGNORECASE,
)


def local_chat_reply(
    question: str,
    history: Sequence[Message],
    backend: AIBackend | None = None,
) -> str:
    """Answer without pretending to access live sources or execute desktop actions."""
    question = question.strip()
    if not question or len(question) > MAX_MESSAGE_LENGTH:
        raise ValueError(f"Provide a question of at most {MAX_MESSAGE_LENGTH:,} characters.")
    if _TIME_SENSITIVE.search(question):
        return (
            "I cannot verify current or live information using the offline model. "
            "Source-backed web retrieval is not yet available in Luma."
        )

    context = "\n".join(
        f"{entry.role.upper()}: {entry.content[:900]}"
        for entry in history[-6:]
        if entry.role in {"user", "assistant"}
    )
    prompt = (
        "You are Luma, an offline desktop assistant. Answer the user's question "
        "concisely in English or German, matching their language. Do not invent "
        "sources, numerical statistics or current events. If you do not know the "
        "answer, say so clearly. You cannot access the web, accounts, or operating "
        "system actions in this chat mode. Never claim to have done so.\n"
        f"Recent conversation:\n{context}\n"
        f"USER: {question}\nASSISTANT:"
    )
    if backend is None:
        from luma.ai.factory import create_backend

        backend = create_backend()
    response = backend.generate(prompt).strip()
    if not response:
        raise RuntimeError("The local model returned no answer.")
    return response
