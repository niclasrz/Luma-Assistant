from pathlib import Path

from luma.core.command import Command, Intent
from luma.core.controller import process_command


class FakeInterpreter:
    def __init__(self, command: Command):
        self.command = command

    def interpret(self, text: str) -> Command:
        return self.command


def test_unknown_command_uses_ai_fallback(monkeypatch):
    interpreter = FakeInterpreter(
        Command(
            intent=Intent.CALCULATE,
            target="5 + 2",
        )
    )

    monkeypatch.setattr(
        "luma.core.controller.get_interpreter",
        lambda: interpreter,
    )

    result = process_command(
        "Wir rechnen 5 plus 2"
    )

    assert result == "Result: 7"


def test_failed_calculation_uses_ai_fallback(monkeypatch):
    interpreter = FakeInterpreter(
        Command(
            intent=Intent.CALCULATE,
            target="5 + 5",
        )
    )

    monkeypatch.setattr(
        "luma.core.controller.get_interpreter",
        lambda: interpreter,
    )

    result = process_command(
        "Berechne fünf plus fünf"
    )

    assert result == "Result: 10"


def test_normal_command_does_not_use_ai(monkeypatch):
    def fail_if_called():
        raise AssertionError(
            "AI should not be used."
        )

    monkeypatch.setattr(
        "luma.core.controller.get_interpreter",
        fail_if_called,
    )

    result = process_command(
        "calculate 8 + 4"
    )

    assert result == "Result: 12"


def test_unique_filename_opens_directly_and_keeps_recovery_candidates(tmp_path, monkeypatch):
    import sqlite3

    from luma.core import controller
    from luma.search.database import initialize_database

    db = tmp_path / "index.db"
    initialize_database(db)
    paths = [tmp_path / "Laser.pdf", tmp_path / "Laser 2.pdf"]
    for path in paths:
        path.touch()
    with sqlite3.connect(db) as connection:
        connection.executemany("INSERT INTO files(name,path) VALUES (?,?)",
                               [(path.name, str(path)) for path in paths])
    monkeypatch.setattr(controller, "database_path", lambda: db)
    monkeypatch.setattr(controller, "log_command", lambda **kwargs: None)
    opened = []
    monkeypatch.setattr(controller, "open_file_error", opened.append)
    recovered = []
    monkeypatch.setattr(Path, "home", classmethod(lambda cls: tmp_path.parent))
    result = controller.process_command("Open Laser.pdf", source="voice",
                                        on_file_opened=lambda search, path: recovered.append((search, path)))
    assert result == f"Opened Laser.pdf from {Path('~', tmp_path.name)}."
    assert opened == [paths[0]]
    assert recovered[0][1] == paths[0]
    assert [match.path for match in recovered[0][0].matches] == paths


def test_selection_follow_up_without_picker_does_not_reach_ai(monkeypatch):
    from luma.core import controller

    def unexpected():
        raise AssertionError("Selection phrase must not reach AI outside a picker")

    monkeypatch.setattr(controller, "get_interpreter", unexpected)
    assert controller.process_command("The second file", source="voice") == "No file selection is active."


def test_empty_commands_do_not_start_the_ai_backend(monkeypatch):
    from unittest.mock import Mock

    from luma.core import controller

    interpreter = Mock()
    monkeypatch.setattr(controller, "get_interpreter", interpreter)
    assert controller.process_command(None) == "Unknown command."
    assert controller.process_command("  ") == "Unknown command."
    interpreter.assert_not_called()


def test_cli_voice_lists_ambiguous_files_and_returns_to_prompt(tmp_path, monkeypatch, capsys):
    import sqlite3
    from contextlib import closing

    from luma import main
    from luma.core import controller
    from luma.search.database import initialize_database

    db = tmp_path / "index.db"
    paths = [tmp_path / "A" / "Laser.pdf", tmp_path / "B" / "Laser.pdf"]
    for path in paths:
        path.parent.mkdir()
        path.touch()
    initialize_database(db)
    with closing(sqlite3.connect(db)) as connection, connection:
        connection.executemany(
            "INSERT INTO files(name, path) VALUES (?, ?)",
            [(path.name, str(path)) for path in paths],
        )

    inputs = iter(["voice", "calculate 2 + 3", "exit"])
    monkeypatch.setattr(controller, "database_path", lambda: db)
    monkeypatch.setattr("builtins.input", lambda prompt: next(inputs))
    monkeypatch.setattr(main, "record_audio", lambda: object())
    monkeypatch.setattr(main, "transcribe_audio", lambda audio: "Open Laser.pdf")
    main.main()
    output = capsys.readouterr().out
    assert "Choose a more specific file name" in output
    assert all(str(path) in output for path in paths)
    assert "Result: 5" in output


def test_spoken_number_words_work_without_optional_ai():
    assert process_command("calculate five plus three", source="voice") == "Result: 8"
    assert process_command("berechne fünf plus fünf", source="voice") == "Result: 10"
