from luma.ai.interpreter import CommandInterpreter

_interpreter: CommandInterpreter | None = None


def get_interpreter() -> CommandInterpreter:
    """Return the shared command interpreter."""

    global _interpreter

    if _interpreter is None:
        from luma.ai.factory import create_backend

        backend = create_backend()
        _interpreter = CommandInterpreter(backend)

    return _interpreter