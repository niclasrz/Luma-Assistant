"""Conservative local-only chat adapter, distinct from command execution."""

from __future__ import annotations

import re
from collections.abc import Callable, Sequence
from contextlib import closing, nullcontext

from luma.actions.calculator import calculate
from luma.ai.backend import ChatBackend, ChatMessage
from luma.ai.config import AIConfig
from luma.ai.local_session import local_models
from luma.ai.profile_settings import selected_model
from luma.core.command import Intent
from luma.memory.conversations import MAX_MESSAGE_LENGTH, Message
from luma.nlu.router import route_command

_TIME_SENSITIVE = re.compile(
    r"\b(?:latest|today'?s|right now|current population|population in 20\d\d|"
    r"live score|breaking news|stock price|exchange rate)\b",
    re.IGNORECASE,
)
_SYSTEM_PROMPT = (
    "You are Luma, an offline desktop assistant. Answer concisely in English or German, matching the user's "
    "language. Say when you are unsure. Do not invent sources or current facts. You cannot access the web, "
    "accounts, or desktop actions in this chat mode. Never claim to have done so."
)
_ARITHMETIC = re.compile(r"(?:what is |was ist )?([\d.+*/()\- ]{1,200})[?=]?", re.IGNORECASE)


def _conversation_turns(question: str, history: Sequence[Message]) -> list[ChatMessage]:
    turns: list[ChatMessage] = [{"role": "system", "content": _SYSTEM_PROMPT}]
    pending: str | None = None
    for entry in history:
        if entry.role == "user":
            pending = entry.content
        elif pending is not None and entry.role == "assistant":
            turns.extend([
                {"role": "user", "content": pending},
                {"role": "assistant", "content": entry.content},
            ])
            pending = None
    turns.append({"role": "user", "content": question})
    return turns


def _calculation(question: str) -> str | None:
    if len(question) > 200:
        return None
    command = route_command(question)
    if command.intent is Intent.CALCULATE and command.target is not None:
        result = calculate(command.target)
        return str(result) if result is not None else "I couldn't calculate that expression."
    match = _ARITHMETIC.fullmatch(question)
    if match is not None and any(operator in match[1] for operator in ("+", "-", "*", "/")):
        result = calculate(match[1])
        return str(result) if result is not None else "I couldn't calculate that expression."
    return None


def local_chat_reply(
    question: str,
    history: Sequence[Message],
    backend: ChatBackend | None = None,
    *,
    config: AIConfig | None = None,
    on_text: Callable[[str], None] | None = None,
    on_model_notice: Callable[[str], None] | None = None,
    stop_requested: Callable[[], bool] | None = None,
) -> str:
    """Answer without pretending to access live sources or execute desktop actions."""
    question = question.strip()
    if not question or len(question) > MAX_MESSAGE_LENGTH:
        raise ValueError(f"Provide a question of at most {MAX_MESSAGE_LENGTH:,} characters.")
    if stop_requested is not None and stop_requested():
        raise InterruptedError("Local response cancelled.")
    if _TIME_SENSITIVE.search(question):
        return (
            "I cannot verify current or live information using the offline model. "
            "Source-backed web retrieval is not yet available in Luma."
        )

    if (calculation := _calculation(question)) is not None:
        return calculation
    messages = _conversation_turns(question, history)
    chunks: list[str] = []
    if backend is None:
        if config is None:
            selection = selected_model()
            config = selection.config
            if selection.notice and on_model_notice is not None:
                on_model_notice(selection.notice)
        session = local_models.use(config, stop_requested)
    else:
        session = nullcontext(backend)
    with session as model, closing(model.stream_chat(
        messages, max_tokens=384, stop_requested=stop_requested,
    )) as stream:
        for chunk in stream:
            if stop_requested is not None and stop_requested():
                raise InterruptedError("Local response cancelled.")
            if chunk:
                chunks.append(chunk)
                if on_text is not None:
                    on_text(chunk)
    response = "".join(chunks).strip()
    if not response:
        raise RuntimeError("The local model returned no answer.")
    return response
