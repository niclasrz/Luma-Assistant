import re

from luma.actions.calculator import calculate
from luma.core.command import Command, Intent
from luma.weather.recognition import PERIODS, weather_period

ALLOWED_CALCULATION_WORDS = {
    # Command words and conversational phrasing.
    "berechne",
    "rechne",
    "rechnen",
    "wir",
    "was",
    "ist",
    "ergibt",
    "gleich",

    # German arithmetic operators.
    "plus",
    "minus",
    "mal",
    "geteilt",
    "durch",

    # English arithmetic operators.
    "calculate",
    "times",
    "multiplied",
    "divided",
    "by",

    # German number words.
    "null",
    "eins",
    "ein",
    "eine",
    "zwei",
    "drei",
    "vier",
    "fünf",
    "sechs",
    "sieben",
    "acht",
    "neun",
    "zehn",

    # English number words.
    "zero",
    "one",
    "two",
    "three",
    "four",
    "five",
    "six",
    "seven",
    "eight",
    "nine",
    "ten",
}


INVALID_FILE_TARGETS = {
    "datei",
    "eine datei",
    "irgendeine datei",
    "file",
    "a file",
    "any file",
}


def validate_command(
    input_text: str,
    command: Command,
) -> bool:
    """Check that the proposed command is supported by the user's input."""

    if command.intent is Intent.UNKNOWN:
        return True

    if command.intent is Intent.CALCULATE:
        return _validate_calculation(
            input_text,
            command,
        )

    if command.intent is Intent.OPEN_FILE:
        return _validate_open_file(
            input_text,
            command,
        )

    if command.intent is Intent.WEATHER:
        return _validate_weather(
            input_text,
            command,
        )

    return False


def _validate_calculation(
    input_text: str,
    command: Command,
) -> bool:
    """Validate a calculation proposed by the language model."""

    if not command.target:
        return False

    # The proposed expression must be a valid calculation.
    if calculate(command.target) is None:
        return False

    words = re.findall(
        r"[a-zA-ZäöüÄÖÜß]+",
        input_text.lower(),
    )

    # Do not discard unknown words to manufacture a valid calculation.
    for word in words:
        if word not in ALLOWED_CALCULATION_WORDS:
            return False

    return True


def _validate_open_file(
    input_text: str,
    command: Command,
) -> bool:
    """Validate a file-opening command proposed by the language model."""

    if not command.target:
        return False

    target = command.target.strip()

    if not target:
        return False

    normalized_target = target.casefold()
    normalized_input = input_text.casefold()

    # Reject vague file targets.
    if normalized_target in INVALID_FILE_TARGETS:
        return False

    # A file target must occur in the original input.
    return normalized_target in normalized_input


def _validate_weather(
    input_text: str,
    command: Command,
) -> bool:
    if not command.target:
        return False

    period = weather_period(input_text)
    return period is not None and PERIODS.get(command.target.strip().casefold()) == period
