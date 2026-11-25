from collections.abc import Callable

from luma.ai.interpreter import CommandInterpreter
from luma.ai.local_session import local_models
from luma.ai.profile_settings import selected_model


class LocalCommandBackend:
    def __init__(self, stop_requested: Callable[[], bool] | None = None) -> None:
        self.stop_requested = stop_requested

    def generate(self, prompt: str) -> str:
        with local_models.use(selected_model().config, self.stop_requested) as backend:
            return "".join(backend.stream_chat(
                [{"role": "user", "content": prompt}], max_tokens=128, stop_requested=self.stop_requested,
            )).strip()


_interpreter = CommandInterpreter(LocalCommandBackend())


def get_interpreter(stop_requested: Callable[[], bool] | None = None) -> CommandInterpreter:
    """Use the shared model with an optional per-request cancellation check."""
    return _interpreter if stop_requested is None else CommandInterpreter(LocalCommandBackend(stop_requested))
