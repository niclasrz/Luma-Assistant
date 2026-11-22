from datetime import date

from luma.core.command import Command, Intent
from luma.core.controller import process_command
from luma.location.provider import LocationError
from luma.weather.models import WeatherDay, WeatherPeriod
from luma.weather.provider import WeatherError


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


class FakeWeatherService:
    def __init__(
        self,
        day=None,
        error=None,
    ):
        self.day = day
        self.error = error
        self.periods = []

    def get_weather(self, period):
        self.periods.append(period)

        if self.error is not None:
            raise self.error

        return self.day


def _weather_day() -> WeatherDay:
    """Fixed weather data for successful requests (weather_code=45 -> fog)."""
    return WeatherDay(
        date=date(2026, 10, 4),
        temperature_min_c=10.9,
        temperature_max_c=23.2,
        weather_code=45,
        precipitation_probability=5,
    )


def _patch_weather_service(
    monkeypatch,
    fake_service: FakeWeatherService,
) -> None:
    """Ersetzt get_weather_service im Controller durch den Fake."""
    monkeypatch.setattr(
        "luma.core.controller.get_weather_service",
        lambda: fake_service,
    )


#Weather: Happy Path

def test_weather_today_returns_formatted_response(monkeypatch):
    fake_service = FakeWeatherService(day=_weather_day())
    _patch_weather_service(monkeypatch, fake_service)

    result = process_command("wetter heute")

    assert result == (
        "Today: 11–23 °C, fog, 5% chance of precipitation."
    )


def test_weather_tomorrow_uses_correct_period(monkeypatch):
    fake_service = FakeWeatherService(day=_weather_day())
    _patch_weather_service(monkeypatch, fake_service)

    process_command("wetter morgen")

    # Beweist die Übersetzung "tomorrow" -> WeatherPeriod.TOMORROW,
    # unabhängig davon, wie der formatierte String aussieht.
    assert fake_service.periods == [WeatherPeriod.TOMORROW]


#Weather: AI darf nicht laufen

def test_weather_does_not_use_ai(monkeypatch):
    fake_service = FakeWeatherService(day=_weather_day())
    _patch_weather_service(monkeypatch, fake_service)

    def fail_if_called():
        raise AssertionError(
            "AI must not be used for WEATHER commands."
        )

    monkeypatch.setattr(
        "luma.core.controller.get_interpreter",
        fail_if_called,
    )

    result = process_command("wetter morgen")

    assert result == (
        "Tomorrow: 11–23 °C, fog, 5% chance of precipitation."
    )


#Weather: Fehlerpfade aus dem Service

def test_weather_location_error_is_handled(monkeypatch):
    fake_service = FakeWeatherService(
        error=LocationError("simulated"),
    )
    _patch_weather_service(monkeypatch, fake_service)

    result = process_command("wetter heute")

    assert result == "Location unavailable."


def test_weather_provider_error_is_handled(monkeypatch):
    fake_service = FakeWeatherService(
        error=WeatherError("simulated"),
    )
    _patch_weather_service(monkeypatch, fake_service)

    result = process_command("wetter gestern")

    assert result == "Weather unavailable."


#Weather: ungültige Targets 

def test_invalid_weather_period_is_handled(monkeypatch):
    """WEATHER + "next-week" -> Unknown weather period, kein Service-Aufruf."""
    fake_service = FakeWeatherService(day=_weather_day())
    _patch_weather_service(monkeypatch, fake_service)

    # Echter Router erzeugt solche Targets nie. Wir simulieren einen
    # hypothetischen AI-Fallback, der sie liefern könnte.
    monkeypatch.setattr(
        "luma.core.controller.route_command",
        lambda text: Command(
            intent=Intent.WEATHER,
            target="next-week",
        ),
    )

    result = process_command("irrelevant")

    assert result == "Unknown weather period."
    # Wichtig: der Service wurde gar nicht erst aufgerufen.
    assert fake_service.periods == []


def test_weather_missing_target_is_handled(monkeypatch):
    """WEATHER + target=None -> Unknown weather period, kein Fallthrough."""
    fake_service = FakeWeatherService(day=_weather_day())
    _patch_weather_service(monkeypatch, fake_service)

    monkeypatch.setattr(
        "luma.core.controller.route_command",
        lambda text: Command(
            intent=Intent.WEATHER,
            target=None,
        ),
    )

    result = process_command("irrelevant")

    assert result == "Unknown weather period."
    assert fake_service.periods == []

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
    result = controller.process_command("Open Laser.pdf", source="voice",
                                        on_file_opened=lambda search, path: recovered.append((search, path)))
    assert result == f"Opened file: {paths[0]}"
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
