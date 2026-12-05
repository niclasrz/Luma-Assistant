import pytest

from luma.core.command import Intent
from luma.nlu.router import route_command


class TestOpenFile:
    def test_lowercase_open(self):
        cmd = route_command("open Laser.pdf")

        assert cmd.intent is Intent.OPEN_FILE
        assert cmd.target == "Laser.pdf"

    def test_uppercase_open(self):
        cmd = route_command("Open Laser.pdf")

        assert cmd.intent is Intent.OPEN_FILE
        assert cmd.target == "Laser.pdf"


class TestUnknown:
    def test_plain_word(self):
        cmd = route_command("hello")

        assert cmd.intent is Intent.UNKNOWN
        assert cmd.target is None

    def test_empty_string(self):
        cmd = route_command("")

        assert cmd.intent is Intent.UNKNOWN
        assert cmd.target is None


class TestWhitespace:
    def test_surrounding_whitespace_is_ignored(self):
        cmd = route_command("  open Laser.pdf  ")

        assert cmd.intent is Intent.OPEN_FILE
        assert cmd.target == "Laser.pdf"

    def test_only_whitespace_is_unknown(self):
        cmd = route_command("   ")

        assert cmd.intent is Intent.UNKNOWN
        assert cmd.target is None


class TestCalculate:
    def test_calculate_command(self):
        command = route_command("calculate 5 + 3")

        assert command.intent is Intent.CALCULATE
        assert command.target == "5 + 3"


class TestGermanCommands:
    def test_german_open_command(self):
        command = route_command("öffne Laser.pdf")

        assert command.intent is Intent.OPEN_FILE
        assert command.target == "Laser.pdf"

    def test_german_calculate_command(self):
        command = route_command("berechne 5 plus 5")

        assert command.intent is Intent.CALCULATE
        assert command.target == "5 plus 5"

    def test_german_open_without_space(self):
        command = route_command("öffnelaser.pdf")

        assert command.intent is Intent.OPEN_FILE
        assert command.target == "laser.pdf"

    def test_german_rechnen_command(self):
        command = route_command("rechne 5 mal 3")

        assert command.intent is Intent.CALCULATE
        assert command.target == "5 mal 3"


class TestWeather:
    @pytest.mark.parametrize(
        ("text", "expected_target"),
        [
            ("wetter", "today"),
            ("wetter heute", "today"),
            ("wie ist das wetter heute", "today"),
            ("WETTER", "today"),
            ("wetter morgen", "tomorrow"),
            ("wie wird das wetter morgen", "tomorrow"),
            ("wetter gestern", "yesterday"),
            ("wie war das wetter gestern", "yesterday"),
        ],
    )
    def test_weather_commands(self, text, expected_target):
        command = route_command(text)

        assert command.intent == Intent.WEATHER
        assert command.target == expected_target

    def test_open_weather_file_stays_open_file(self):
        command = route_command("open wetter.pdf")

        assert command.intent == Intent.OPEN_FILE
        assert command.target == "wetter.pdf"

    def test_calculate_with_weather_word_stays_calculate(self):
        command = route_command("calculate wetter")

        assert command.intent == Intent.CALCULATE
        assert command.target == "wetter"

    @pytest.mark.parametrize(
        "text",
        [
            "wetter vorgestern",
            "wetter nächste woche",
        ],
    )
    def test_unsupported_weather_period_is_unknown(self, text):
        command = route_command(text)

        assert command.intent == Intent.UNKNOWN
        assert command.target is None

@pytest.mark.parametrize(
    ("text", "expression"),
    [
        ("CALCULATE kurz 5  +  (3 * 2)", "5  +  (3 * 2)"),
        ("berechne kurz 7 geteilt durch 2", "7 geteilt durch 2"),
        ("rechne 4 / 0", "4 / 0"),
        ("calclate 2 + 3", "2 + 3"),
        ("caluclate 2 + 3", "2 + 3"),
        ("berehcne kurz 5 plus 3", "5 plus 3"),
        ("rehne  5  mal  3", "5  mal  3"),
    ],
)
def test_calculator_keyword_variations(text, expression):
    command = route_command(text)
    assert command.intent is Intent.CALCULATE
    assert command.target == expression


@pytest.mark.parametrize(
    "text",
    ["calclate wetter morgen", "rehne datei.pdf", "calclate 5 / 0",
     "calclate 2 << 4", "calculatex wetter", "calculate.pdf 2 + 3",
     "hello 2 + 3", "calclate", "berechne kurz"],
)
def test_fuzzy_calculator_does_not_claim_unrelated_or_invalid_commands(text):
    assert route_command(text).intent is not Intent.CALCULATE


def test_fuzzy_keyword_does_not_change_file_or_weather_routing():
    assert route_command("open calclate 2 + 3.pdf").intent is Intent.OPEN_FILE
    assert route_command("calclate wetter morgen").intent is Intent.WEATHER


@pytest.mark.parametrize(("text", "period"), [
    ("What's the weather tomorrow?", "tomorrow"),
    ("Is it raining today?", "today"),
    ("How warm is it?", "today"),
    ("What was the weather yesterday?", "yesterday"),
    ("Will it rain tomorrow?", "tomorrow"),
    ("Wie warm wird es morgen?", "tomorrow"),
    ("Regnet es heute?", "today"),
    ("Wie war das Wetter gestern?", "yesterday"),
    ("The weather report is in the folder", None),
    ("Is the soup warm today?", None),
    ("Will it rain the day after tomorrow?", "+2"),
    ("Weather today and tomorrow?", None),
    ("What am I doing tomorrow?", None),
])
def test_router_and_validator_agree_on_weather(text, period):
    from luma.ai.validator import validate_command
    from luma.core.command import Command

    result = route_command(text)
    assert result.intent is (Intent.WEATHER if period else Intent.UNKNOWN)
    assert result.target == period
    for candidate in ("today", "tomorrow", "yesterday"):
        assert validate_command(text, Command(Intent.WEATHER, candidate)) == (candidate == period)


@pytest.mark.parametrize("query", ["the newest Laser 02.pdf", "the Laser 02 file from yesterday"])
def test_file_date_phrases_preserve_query(query):
    command = route_command(query)
    assert command.intent is Intent.OPEN_FILE
    assert command.target == query
