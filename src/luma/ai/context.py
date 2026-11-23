"""Keep full recent exchanges within the selected model's token budget."""

from collections.abc import Callable

from luma.ai.backend import ChatMessage


class ContextLimitError(ValueError):
    """The latest question alone exceeds the configured context."""


def fit_context(
    messages: list[ChatMessage],
    count: Callable[[list[ChatMessage]], int],
    token_limit: int,
) -> list[ChatMessage]:
    if not messages or messages[-1]["role"] != "user":
        raise ValueError("A local chat request must end with a user message.")
    keep_system = int(messages[0]["role"] == "system")
    prefix = messages[:keep_system]
    for start in range(keep_system, len(messages), 2):
        candidate = prefix + messages[start:]
        if count(candidate) <= token_limit:
            return candidate
    raise ContextLimitError(
        "This message is too long for the selected context window. Shorten it or increase the context limit."
    )
