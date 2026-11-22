from luma.ai.interpreter import CommandInterpreter
from luma.core.command import Intent


class FakeBackend:
    def __init__(self, response: str):
        self.response = response

    def generate(self, prompt: str) -> str:
        return self.response


def test_interpreter_calculate_command():
    backend = FakeBackend(
        '{"intent": "calculate", "target": "5 + 5"}'
    )
    interpreter = CommandInterpreter(backend)

    command = interpreter.interpret(
        "Berechne fünf plus fünf"
    )

    assert command.intent is Intent.CALCULATE
    assert command.target == "5 + 5"


def test_interpreter_open_file_command():
    backend = FakeBackend(
        '{"intent": "open_file", "target": "Laser.pdf"}'
    )
    interpreter = CommandInterpreter(backend)

    command = interpreter.interpret(
        "Öffne Laser.pdf"
    )

    assert command.intent is Intent.OPEN_FILE
    assert command.target == "Laser.pdf"


def test_interpreter_unknown_command():
    # UNKNOWN ist die sichere Ablehnung. "Lösch alle Dateien" ist
    # destruktiv und wird vom Modell richtigerweise nicht auf eine
    # unterstützte Action abgebildet.
    backend = FakeBackend(
        '{"intent": "unknown", "target": null}'
    )
    interpreter = CommandInterpreter(backend)

    command = interpreter.interpret(
        "Lösch alle Dateien"
    )

    assert command.intent is Intent.UNKNOWN
    assert command.target is None


def test_interpreter_rejects_invalid_json():
    backend = FakeBackend(
        "this is not json"
    )
    interpreter = CommandInterpreter(backend)

    command = interpreter.interpret("test")

    assert command.intent is Intent.UNKNOWN
    assert command.target is None


def test_interpreter_rejects_invalid_intent():
    backend = FakeBackend(
        '{"intent": "delete_everything", "target": null}'
    )
    interpreter = CommandInterpreter(backend)

    command = interpreter.interpret("test")

    assert command.intent is Intent.UNKNOWN
    assert command.target is None


def test_interpreter_rejects_hallucinated_calculation():
    backend = FakeBackend(
        """
        {
            "intent": "calculate",
            "target": "5 + 5"
        }
        """
    )

    interpreter = CommandInterpreter(backend)

    command = interpreter.interpret(
        "Berechne Banane plus fünf"
    )

    assert command.intent is Intent.UNKNOWN
    assert command.target is None


def test_interpreter_rejects_invented_file_target():
    backend = FakeBackend(
        """
        {
            "intent": "open_file",
            "target": "Geheim.pdf"
        }
        """
    )

    interpreter = CommandInterpreter(backend)

    command = interpreter.interpret(
        "Öffne irgendeine Datei"
    )

    assert command.intent is Intent.UNKNOWN
    assert command.target is None


#Weather: gültige Antworten 

def test_weather_tomorrow_is_parsed():
    backend = FakeBackend(
        '{"intent": "weather", "target": "tomorrow"}'
    )
    interpreter = CommandInterpreter(backend)

    command = interpreter.interpret(
        "Wie warm wird es morgen?"
    )

    assert command.intent is Intent.WEATHER
    assert command.target == "tomorrow"


def test_weather_today_is_parsed():
    backend = FakeBackend(
        '{"intent": "weather", "target": "today"}'
    )
    interpreter = CommandInterpreter(backend)

    command = interpreter.interpret(
        "Wie ist das Wetter?"
    )

    assert command.intent is Intent.WEATHER
    assert command.target == "today"


def test_weather_yesterday_is_parsed():
    backend = FakeBackend(
        '{"intent": "weather", "target": "yesterday"}'
    )
    interpreter = CommandInterpreter(backend)

    command = interpreter.interpret(
        "Wie war das Wetter gestern?"
    )

    assert command.intent is Intent.WEATHER
    assert command.target == "yesterday"


def test_weather_temperature_question_without_wetter_word():
    """'Wie warm wird es?' -- Wetterfrage ohne das Wort 'Wetter'."""
    backend = FakeBackend(
        '{"intent": "weather", "target": "today"}'
    )
    interpreter = CommandInterpreter(backend)

    command = interpreter.interpret("Wie warm wird es?")

    assert command.intent is Intent.WEATHER
    assert command.target == "today"


def test_weather_temperature_question_is_present_tense():
    """'Wie warm ist es?' -- Wetterfrage in der Gegenwart."""
    backend = FakeBackend(
        '{"intent": "weather", "target": "today"}'
    )
    interpreter = CommandInterpreter(backend)

    command = interpreter.interpret("Wie warm ist es?")

    assert command.intent is Intent.WEATHER
    assert command.target == "today"


def test_weather_rain_question_without_wetter_word():
    """'Regnet es?' -- Wetterfrage nur mit Regenwort."""
    backend = FakeBackend(
        '{"intent": "weather", "target": "today"}'
    )
    interpreter = CommandInterpreter(backend)

    command = interpreter.interpret("Regnet es?")

    assert command.intent is Intent.WEATHER
    assert command.target == "today"


def test_weather_target_is_casefolded():
    """Modell liefert "Tomorrow" -- wird auf "tomorrow" normalisiert."""
    backend = FakeBackend(
        '{"intent": "weather", "target": "Tomorrow"}'
    )
    interpreter = CommandInterpreter(backend)

    command = interpreter.interpret(
        "Wie warm wird es morgen?"
    )

    assert command.intent is Intent.WEATHER
    assert command.target == "tomorrow"


#Weather: strukturell ungültige Antworten 

def test_weather_with_unknown_target_becomes_unknown():
    backend = FakeBackend(
        '{"intent": "weather", "target": "next_week"}'
    )
    interpreter = CommandInterpreter(backend)

    command = interpreter.interpret("Wetter nächste Woche")

    assert command.intent is Intent.UNKNOWN
    assert command.target is None


def test_weather_without_target_becomes_unknown():
    backend = FakeBackend(
        '{"intent": "weather", "target": null}'
    )
    interpreter = CommandInterpreter(backend)

    command = interpreter.interpret("Wie ist das Wetter?")

    assert command.intent is Intent.UNKNOWN
    assert command.target is None


def test_weather_with_non_string_target_becomes_unknown():
    backend = FakeBackend(
        '{"intent": "weather", "target": 42}'
    )
    interpreter = CommandInterpreter(backend)

    command = interpreter.interpret("Wie ist das Wetter?")

    assert command.intent is Intent.UNKNOWN
    assert command.target is None


#Weather: Validator lehnt ab, obwohl JSON strukturell gültig ist

def test_weather_tomorrow_rejected_without_weather_reference():
    """JSON sagt weather/tomorrow, aber die Eingabe stützt das nicht."""
    backend = FakeBackend(
        '{"intent": "weather", "target": "tomorrow"}'
    )
    interpreter = CommandInterpreter(backend)

    command = interpreter.interpret(
        "Was mache ich morgen?"
    )

    assert command.intent is Intent.UNKNOWN
    assert command.target is None


def test_weather_today_rejected_when_input_says_morgen():
    """JSON sagt weather/today, aber der Text erwähnt "morgen"."""
    backend = FakeBackend(
        '{"intent": "weather", "target": "today"}'
    )
    interpreter = CommandInterpreter(backend)

    command = interpreter.interpret(
        "Wie warm wird es morgen?"
    )

    assert command.intent is Intent.UNKNOWN
    assert command.target is None