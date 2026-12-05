import pytest

from luma.actions.calculator import calculate
from luma.ai.chat import calculation_reply, local_chat_reply
from luma.core.controller import process_command


def test_calculate_addition():
    assert calculate("5 + 3") == 8


def test_calculate_respects_parentheses():
    assert calculate("(5 + 3) * 2") == 16


def test_calculate_division_by_zero_returns_none():
    assert calculate("5 / 0") is None


def test_calculate_rejects_unsupported_expression():
    assert calculate("2 << 8") is None


def test_calculate_spoken_expression():
    assert calculate("5 plus 8.") == 13
  
    
def test_calculate_german_multiplication():
    result = calculate("5 mal 3")

    assert result == 15


def test_calculate_german_division():
    result = calculate("10 geteilt durch 2")

    assert result == 5

def test_english_spoken_number_words():
    assert calculate("five plus three") == 8
    assert calculate("ten minus three") == 7
    assert calculate("five divided by two") == 2.5


def test_german_spoken_number_words():
    assert calculate("fünf plus fünf") == 10
    assert calculate("zwei mal vier") == 8


def test_unknown_number_words_are_not_guessed():
    assert calculate("five plus banana") is None
    assert calculate("one hundred plus two") is None


@pytest.mark.parametrize(("request_text", "expected"), [
    ("Calculate 50 times 535.", "26750"),
    ("Please add thirteen and seven.", "20"),
    ("Bitte addiere dreizehn und sieben.", "20"),
    ("What is 18% of 450?", "81"),
    ("What is the square root of 144?", "12"),
    ("Solve 2x + 5 = 17.", "x = 6"),
    ("Calculate sin 30 degrees.", "0.5"),
    ("Convert 2.5 kilometers to meters.", "2500 m"),
    ("How many liters are in 0.72 cubic meters?", "720 L"),
    ("What's the volume of a room measuring 5.2 by 4.1 by 2.55 meters?", "54.366 m³"),
    ("Area of a slab measuring 2.5 by 4 meters", "10 m²"),
    ("Perimeter of a rectangle measuring 3 by 4 meters", "14 m"),
    ("1/4 + 0.25", "0.5"),
    (".5 + .5", "1.0"),
    ("2 ^ 8 + 1.2e-3", "256.0012"),
    ("Was ist die Quadratwurzel aus 144?", "12"),
    ("Was sind 18 Prozent von 450?", "81"),
    ("Berechne zwei komma fünf mal vier", "10.0"),
    ("Berechne 6 x 7.", "42"),
    ("Wie viele Liter sind 0,72 Kubikmeter?", "720 L"),
    ("Löse -2x - 2 = x + 7", "x = -3"),
    ("Volumen eines Raums mit 5,2 mal 4,1 mal 2,55 Metern", "54.366 m³"),
])
def test_advanced_math_is_shared_by_chat_and_voice(request_text, expected):
    assert local_chat_reply(request_text, []) == expected
    assert process_command(request_text, source="voice") == f"Result: {expected}"


@pytest.mark.parametrize(("request_text", "problem"), [
    ("What is 5 / 0?", "Division by zero"),
    ("Berechne 1 geteilt durch null", "Division durch null"),
    ("Convert 5 cm to liters", "same physical quantity"),
    ("Calculate sin(30)", "Specify degrees or radians"),
    ("Calculate tan 90 degrees", "Tangent is undefined"),
    ("Solve 2x = 2x", "no unique solution"),
    ("Calculate volume of a room measuring 5 by 2 by -3 meters", "Use positive lengths"),
    ("Calculate 2 ^ 1000", "Check the numbers"),
    ("Calculate 1e300 + 4", "Check the numbers"),
    ("Calculate 1,234 + 5", "Check the numbers"),
])
def test_invalid_math_reports_the_error_without_inference(request_text, problem, monkeypatch):
    def unexpected_inference(*_args, **_kwargs):
        pytest.fail("Recognized math should only use deterministic calculation")

    monkeypatch.setattr("luma.core.controller.get_interpreter", unexpected_inference)
    monkeypatch.setattr("luma.ai.chat.selected_model", unexpected_inference)
    assert problem in local_chat_reply(request_text, [])
    assert problem in process_command(request_text, source="voice")


def test_steps_are_available_on_request():
    assert local_chat_reply("What is 18% of 450, show steps?", []) == "81\n\n18 ÷ 100 × 450 = 81"


def test_general_knowledge_questions_remain_available():
    assert calculation_reply("How many people live in Switzerland?") is None
    assert calculation_reply("How many people are in 2026?") is None
    assert calculation_reply("What is the volume of Earth's oceans?") is None
