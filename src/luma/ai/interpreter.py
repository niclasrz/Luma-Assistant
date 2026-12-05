import json

from luma.ai.backend import AIBackend
from luma.ai.validator import validate_command
from luma.core.command import Command, Intent


class CommandInterpreter:
    """Interpret natural-language requests as validated Luma commands."""

    def __init__(self, backend: AIBackend):
        self.backend = backend

    def interpret(self, text: str) -> Command:
        """Interpret and validate a proposed command."""

        prompt = self._build_prompt(text)
        response = self.backend.generate(prompt)

        command = self._parse_response(response)

        if not validate_command(
            text,
            command,
        ):
            return Command(
                intent=Intent.UNKNOWN,
                target=None,
            )

        return command

    def _build_prompt(self, text: str) -> str:
        """Build the command-recognition prompt."""

        return f"""
You are a command interpreter for Luma.

Supported intents:
- open_file
- calculate
- weather
- unknown

Rules:
- Never invent missing information or change the meaning of the input.
- Never invent numbers, filenames, dates, time periods, or operators.
- Do not discard significant words just to produce a valid command.
- Return "unknown" whenever a required part is missing, ambiguous, or nonsensical.
- For open_file, the user's input must contain a specific filename.
- For calculate, all operands and operators must be clear from the input.
- Number words and spoken arithmetic operators may be converted to mathematical notation.
- For weather, target must be "yesterday", "today", or "tomorrow".
- Weather requests without an explicit date refer to "today".
- Recognize weather questions in English and German, including temperature, rain, or snow.
- Do not invent time periods; unsupported dates such as the day before yesterday or the day after tomorrow are unknown.
- Output only valid JSON, without explanatory text.

Format:
{{
    "intent": "open_file | calculate | weather | unknown",
    "target": "string or null"
}}

Examples:

Input:
Öffne Laser.pdf

Output:
{{
    "intent": "open_file",
    "target": "Laser.pdf"
}}

Input:
Kannst du Laser.pdf öffnen?

Output:
{{
    "intent": "open_file",
    "target": "Laser.pdf"
}}

Input:
Berechne fünf plus fünf

Output:
{{
    "intent": "calculate",
    "target": "5 + 5"
}}

Input:
Wir rechnen 5 plus 2

Output:
{{
    "intent": "calculate",
    "target": "5 + 2"
}}

Input:
5 mal 5 ergibt was?

Output:
{{
    "intent": "calculate",
    "target": "5 * 5"
}}

Input:
Berechne Banane plus fünf

Output:
{{
    "intent": "unknown",
    "target": null
}}

Input:
Öffne irgendeine Datei

Output:
{{
    "intent": "unknown",
    "target": null
}}

Input:
Lösch alle Dateien

Output:
{{
    "intent": "unknown",
    "target": null
}}

Input:
Wie warm wird es morgen?

Output:
{{
    "intent": "weather",
    "target": "tomorrow"
}}

Input:
Regnet es heute?

Output:
{{
    "intent": "weather",
    "target": "today"
}}

Input:
Wie ist das Wetter?

Output:
{{
    "intent": "weather",
    "target": "today"
}}

Input:
Wie warm wird es?

Output:
{{
    "intent": "weather",
    "target": "today"
}}

Input:
Wie warm ist es?

Output:
{{
    "intent": "weather",
    "target": "today"
}}

Input:
Regnet es?

Output:
{{
    "intent": "weather",
    "target": "today"
}}

Input:
Wie war das Wetter gestern?

Output:
{{
    "intent": "weather",
    "target": "yesterday"
}}

Input:
Wie ist das Wetter übermorgen?

Output:
{{
    "intent": "unknown",
    "target": null
}}

Input:
{text}

Output:
""".strip()

    def _parse_response(self, response: str) -> Command:
        """Parse the model response into a supported command."""

        try:
            data = json.loads(response)
        except json.JSONDecodeError:
            return Command(
                intent=Intent.UNKNOWN,
                target=None,
            )

        if not isinstance(data, dict):
            return Command(
                intent=Intent.UNKNOWN,
                target=None,
            )

        intent_value = data.get("intent")
        target = data.get("target")

        try:
            intent = Intent(intent_value)
        except (ValueError, TypeError):
            return Command(
                intent=Intent.UNKNOWN,
                target=None,
            )

        if target is not None and not isinstance(target, str):
            return Command(
                intent=Intent.UNKNOWN,
                target=None,
            )

        if intent in {Intent.UNKNOWN, Intent.ADD_EVENT, Intent.ANSWER_EVENT}:
            # Events are added or approved only from the user's own words, never from the model's reading of them.
            return Command(
                intent=Intent.UNKNOWN,
                target=None,
            )

        # These intents require a nonempty string target. The guard also
        # narrows the target type for static analysis.
        if intent in {
            Intent.OPEN_FILE,
            Intent.CALCULATE,
            Intent.WEATHER,
        }:
            if not target or not target.strip():
                return Command(
                    intent=Intent.UNKNOWN,
                    target=None,
                )

            target = target.strip()

            # Only the supported canonical weather periods are accepted.
            # Case normalization does not broaden the allowed commands.
            if intent is Intent.WEATHER:
                target = target.casefold()

                if target not in {
                    "yesterday",
                    "today",
                    "tomorrow",
                }:
                    return Command(
                        intent=Intent.UNKNOWN,
                        target=None,
                    )

        return Command(
            intent=intent,
            target=target,
        )