from luma.ai.interpreter import CommandInterpreter
from luma.ai.local_session import local_models
from luma.ai.profile_settings import selected_model


class LocalCommandBackend:
    def generate(self, prompt: str) -> str:
        with local_models.use(selected_model().config) as backend:
            return backend.generate(prompt)


_interpreter = CommandInterpreter(LocalCommandBackend())


def get_interpreter() -> CommandInterpreter:
    """Return the shared command interpreter."""
    return _interpreter
