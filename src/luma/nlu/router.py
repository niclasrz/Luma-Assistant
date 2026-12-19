import re

from rapidfuzz.distance import DamerauLevenshtein

from luma.actions.calculator import calculate
from luma.actions.math_requests import is_calculation_request
from luma.actions.schedules import parse_schedule
from luma.agenda import answer as agenda_answer
from luma.agenda import request as agenda_request
from luma.core.clarification import clarifications
from luma.core.command import Command, Intent
from luma.core.questions import ambiguous_price, incomplete_conversion, incomplete_move
from luma.diagnostics import parse as diagnostic_request
from luma.maintenance import mode_for
from luma.markets import request as market_request
from luma.nlu import everyday
from luma.storage.requests import storage_request
from luma.weather import locate as weather_context
from luma.weather import request as weather_request
from luma.window_management import parse as window_request

OPEN_PREFIXES = (
    "open ",
    "öffne ",
)

OPEN_PREFIXES_WITHOUT_SPACE = (
    "öffne",
)

CALCULATE_PREFIXES = (
    "calculate ",
    "berechne ",
    "rechne ",
)


def _calendar(text: str) -> Command | None:
    """A new event, the time for one Luma asked about, or a question about the calendar."""
    if agenda_request.wants_event(text) and agenda_request.parse_draft(text) is not None:
        return Command(Intent.ADD_EVENT)
    missing = agenda_request.awaiting()
    if missing is not None and agenda_request.complete(missing, text) is not None:
        return Command(Intent.ADD_EVENT, "follow-up")
    query = agenda_request.parse_query(text)
    if query is not None:
        return Command(Intent.AGENDA, query.kind)
    recent = agenda_request.recent_query()
    weather_at = weather_context.answered_at()
    if recent is not None and (weather_at is None or recent[1] > weather_at):
        # “And tomorrow?” follows whichever of the calendar and the weather answered last.
        follow = agenda_request.follow_up(text)
        if follow is not None:
            return Command(Intent.AGENDA, follow.kind)
    return None


def route_command(text: str) -> Command:
    cleaned = text.strip()

    # Ignore empty input.
    if not cleaned:
        return Command(
            intent=Intent.UNKNOWN,
            target=None,
        )

    # Normalize only for case-insensitive prefix matching.
    lowered = cleaned.lower()
    tool_request = lowered.rstrip(" .!?")
    for invocation in ("hey luma, ", "hey luma ", "luma, ", "luma "):
        if tool_request.startswith(invocation):
            tool_request = tool_request[len(invocation):].lstrip()
            break
    if clarifications.matches(tool_request):
        return Command(Intent.CLARIFY, "reply")
    # “Yes” or “undo” answers the calendar question the island is showing, when it is the next request.
    if (answer := agenda_answer.read(cleaned)) is not None:
        return Command(Intent.ANSWER_EVENT, answer.choice)
    if (maintenance := mode_for(tool_request)) is not None:
        return Command(Intent.MAINTENANCE, maintenance)
    if (storage := storage_request(tool_request)) is not None:
        return Command(Intent.MAINTENANCE, storage)
    if tool_request in {
        "convert the image i just copied to heic", "convert clipboard image to heic",
        "wandle das kopierte bild in heic um",
    }:
        return Command(Intent.CLIPBOARD_HEIC)
    tool_request = tool_request.replace("’", "'")
    from luma.selection.actions import request_action

    if (selection := request_action(tool_request)) is not None:
        action, language = selection
        return Command(Intent.SELECTED_SUMMARY, f"{action.value}:{language.value if language else ''}")
    if tool_request in {
        "summarize this selected paragraph", "summarize this selected text", "summarize the selection",
        "fasse den ausgewählten absatz zusammen", "fasse den ausgewählten text zusammen",
    } or everyday.selection_summary(tool_request):
        return Command(Intent.SELECTED_SUMMARY)
    if tool_request in {
        "what should i do next", "why isn't this working", "where should i click",
        "help me understand this error", "does this configuration look correct",
        "how do i complete this installation",
    }:
        return Command(Intent.SCREEN, "context")
    if tool_request in {"what am i looking at", "explain the active window", "explain this window"}:
        return Command(Intent.SCREEN, "visual:window")
    if tool_request in {"look at this screenshot", "explain this screenshot"}:
        return Command(Intent.SCREEN, "visual:image")
    screen = {
        "extract the text from this screenshot": "extract", "extract text from this screenshot": "extract",
        "capture screen": "extract", "screen capture": "extract",
        "explain what’s on my screen": "visual", "explain what's on my screen": "visual",
        "summarize the text in this selected area": "summarize", "summarize this area": "summarize",
    }
    if tool_request in screen:
        return Command(Intent.SCREEN, screen[tool_request])
    if (screen_mode := everyday.screen_mode(tool_request)) is not None:
        return Command(Intent.SCREEN, screen_mode)
    if window_request(tool_request) is not None:
        return Command(Intent.WINDOW, tool_request)
    if diagnostic_request(tool_request) is not None:
        return Command(Intent.DIAGNOSTICS, tool_request)
    if tool_request in {"pause clipboard history", "pause clipboard"}:
        return Command(Intent.CLIPBOARD_PAUSE)
    if tool_request in {"resume clipboard history", "resume clipboard"}:
        return Command(Intent.CLIPBOARD_RESUME)
    if tool_request in {"clipboard history", "show clipboard history", "search clipboard"}:
        return Command(Intent.CLIPBOARD_SEARCH, "")
    search = re.fullmatch(r"(?:search|find) clipboard(?: history)? for(?: (.*))?", tool_request, flags=re.DOTALL)
    if search:
        return Command(Intent.CLIPBOARD_SEARCH, (search[1] or "")[:256])
    if tool_request in {"open converter", "open the converter", "öffne converter", "öffne konverter", "konverter öffnen"}:
        return Command(intent=Intent.OPEN_CONVERTER, target=None)
    if tool_request in {"open calendar", "open google calendar", "öffne kalender", "kalender öffnen"}:
        return Command(Intent.OPEN_CALENDAR)
    if (calendar := _calendar(cleaned)) is not None:
        return calendar
    if (conversion := everyday.conversion(tool_request)) is not None:
        return conversion
    if (conversion_source := incomplete_conversion(tool_request)) is not None:
        return Command(Intent.CLARIFY, f"convert:{conversion_source}")
    if incomplete_move(tool_request):
        return Command(Intent.CLARIFY, "move")
    if ambiguous_price(tool_request):
        return Command(Intent.CLARIFY, "price")
    if (quote := market_request.parse(cleaned)) is not None:
        return Command(Intent.MARKET_QUOTE, quote.spelled)
    if (index := everyday.index_request(tool_request)) is not None:
        return Command(Intent.INDEX_FILES, index)
    if (file_search := everyday.file_search(tool_request)) is not None:
        return file_search
    if parse_schedule(cleaned) is not None:
        return Command(Intent.SCHEDULE, cleaned)

    # Recognize both English and German file-opening commands, including a polite lead-in.
    polite = re.match(r"(?:please|bitte|can you|could you|would you)\s+(?=open\s|öffne)", lowered)
    if polite:
        cleaned = cleaned[polite.end():]
        lowered = lowered[polite.end():]
    for prefix in OPEN_PREFIXES:
        if lowered.startswith(prefix):
            target = cleaned[len(prefix):].strip()

            if not target:
                return Command(
                    intent=Intent.UNKNOWN,
                    target=None,
                )

            return Command(
                intent=Intent.OPEN_FILE,
                target=target,
            )

    # Speech transcription may omit the space after the German prefix.
    for prefix in OPEN_PREFIXES_WITHOUT_SPACE:
        if lowered.startswith(prefix):
            target = cleaned[len(prefix):].strip()

            if not target:
                return Command(
                    intent=Intent.UNKNOWN,
                    target=None,
                )

            return Command(
                intent=Intent.OPEN_FILE,
                target=target,
            )

    # Calculation command prefixes in English and German.
    for prefix in CALCULATE_PREFIXES:
        if lowered.startswith(prefix):
            expression = cleaned[len(prefix):].strip()

            if expression.lower() == "kurz":
                expression = ""
            elif expression.lower().startswith("kurz "):
                expression = expression[5:].strip()

            if not expression:
                return Command(
                    intent=Intent.UNKNOWN,
                    target=None,
                )

            return Command(
                intent=Intent.CALCULATE,
                target=expression,
            )

    parts = cleaned.split(maxsplit=1)
    if len(parts) == 2:
        word, expression = parts
        if expression.lower().startswith("kurz "):
            expression = expression[5:].strip()
        if (
            word.isalpha()
            and any(
                DamerauLevenshtein.distance(word.lower(), prefix.strip(), score_cutoff=1) == 1
                for prefix in CALCULATE_PREFIXES
            )
            and calculate(expression) is not None
        ):
            return Command(intent=Intent.CALCULATE, target=expression)

    if is_calculation_request(tool_request):
        return Command(Intent.CALCULATE, tool_request)

    if re.fullmatch(
        r"(?:the )?(?:(?:newest|latest|oldest) .+\.\w+|.+(?: file|\.\w+) from (?:today|yesterday))",
        cleaned.rstrip("?!.,"), re.IGNORECASE,
    ):
        return Command(intent=Intent.OPEN_FILE, target=cleaned)

    if (weather := weather_request.parse(cleaned)) is not None:
        return Command(Intent.WEATHER, weather.target())
    # "What about Friday?" is a weather question only right after a weather answer.
    if weather_context.recent() is not None and weather_request.follow_up(cleaned) is not None:
        return Command(Intent.WEATHER, "follow-up")

    return Command(intent=Intent.UNKNOWN, target=None)
