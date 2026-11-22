from luma.ai.validator import validate_command
from luma.core.command import Command, Intent


def test_valid_german_calculation():
    command = Command(
        intent=Intent.CALCULATE,
        target="5 + 5",
    )

    assert validate_command(
        "Berechne fünf plus fünf",
        command,
    )


def test_valid_natural_calculation():
    command = Command(
        intent=Intent.CALCULATE,
        target="5 + 2",
    )

    assert validate_command(
        "Wir rechnen 5 plus 2",
        command,
    )


def test_rejects_unknown_word_in_calculation():
    command = Command(
        intent=Intent.CALCULATE,
        target="5 + 5",
    )

    assert not validate_command(
        "Berechne Banane plus fünf",
        command,
    )


def test_rejects_invalid_calculation_target():
    command = Command(
        intent=Intent.CALCULATE,
        target="banana",
    )

    assert not validate_command(
        "Berechne fünf plus fünf",
        command,
    )


def test_unknown_command_is_valid():
    # UNKNOWN ist die sichere Ablehnung. "Lösch alle Dateien" wird
    # vom Modell richtigerweise nicht auf eine Action abgebildet --
    # dieser Test beweist, dass der Validator das durchlässt.
    command = Command(
        intent=Intent.UNKNOWN,
        target=None,
    )

    assert validate_command(
        "Lösch alle Dateien",
        command,
    )


def test_valid_open_file_command():
    command = Command(
        intent=Intent.OPEN_FILE,
        target="Laser.pdf",
    )

    assert validate_command(
        "Kannst du Laser.pdf öffnen?",
        command,
    )


def test_rejects_generic_open_file_target():
    command = Command(
        intent=Intent.OPEN_FILE,
        target="irgendeine Datei",
    )

    assert not validate_command(
        "Öffne irgendeine Datei",
        command,
    )


def test_rejects_invented_file_target():
    command = Command(
        intent=Intent.OPEN_FILE,
        target="Geheim.pdf",
    )

    assert not validate_command(
        "Öffne irgendeine Datei",
        command,
    )


# --- Weather ---

def test_weather_tomorrow_is_valid():
    command = Command(
        intent=Intent.WEATHER,
        target="tomorrow",
    )

    assert validate_command(
        "Wie warm wird es morgen?",
        command,
    )


def test_weather_tomorrow_with_rain_reference_is_valid():
    command = Command(
        intent=Intent.WEATHER,
        target="tomorrow",
    )

    assert validate_command(
        "Regnet es morgen?",
        command,
    )


def test_weather_yesterday_is_valid():
    command = Command(
        intent=Intent.WEATHER,
        target="yesterday",
    )

    assert validate_command(
        "Wie war das Wetter gestern?",
        command,
    )


def test_weather_today_with_explicit_heute_is_valid():
    command = Command(
        intent=Intent.WEATHER,
        target="today",
    )

    assert validate_command(
        "Wie warm ist es heute?",
        command,
    )


def test_weather_today_without_time_is_valid():
    command = Command(
        intent=Intent.WEATHER,
        target="today",
    )

    assert validate_command(
        "Wie ist das Wetter?",
        command,
    )


def test_rejects_weather_without_weather_reference():
    command = Command(
        intent=Intent.WEATHER,
        target="tomorrow",
    )

    assert not validate_command(
        "Was mache ich morgen?",
        command,
    )


def test_rejects_weather_with_wrong_time_reference():
    command = Command(
        intent=Intent.WEATHER,
        target="today",
    )

    assert not validate_command(
        "Wie warm wird es morgen?",
        command,
    )


def test_rejects_weather_with_contradicting_time_reference():
    command = Command(
        intent=Intent.WEATHER,
        target="tomorrow",
    )

    assert not validate_command(
        "Wie war das Wetter gestern?",
        command,
    )


def test_rejects_weather_uebermorgen():
    command = Command(
        intent=Intent.WEATHER,
        target="tomorrow",
    )

    assert not validate_command(
        "Wetter übermorgen",
        command,
    )


def test_rejects_weather_vorgestern():
    command = Command(
        intent=Intent.WEATHER,
        target="yesterday",
    )

    assert not validate_command(
        "Wetter vorgestern",
        command,
    )


def test_rejects_weather_without_target():
    command = Command(
        intent=Intent.WEATHER,
        target=None,
    )

    assert not validate_command(
        "Wie ist das Wetter?",
        command,
    )


def test_rejects_weather_with_invalid_target():
    command = Command(
        intent=Intent.WEATHER,
        target="next_week",
    )

    assert not validate_command(
        "Wie ist das Wetter nächste Woche?",
        command,
    )