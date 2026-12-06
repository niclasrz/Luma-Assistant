import re
from dataclasses import dataclass
from enum import Enum


class Intent(Enum):
    CLARIFY = "clarify"
    OPEN_FILE = "open_file"
    MOVE_FILE = "move_file"
    OPEN_CONVERTER = "open_converter"
    CONVERT = "convert"
    OPEN_CALENDAR = "open_calendar"
    # Questions about the calendar, answered in the reply.
    AGENDA = "agenda"
    # A request to create a calendar event.
    ADD_EVENT = "add_event"
    # “Yes”, “no” or “undo” for the calendar question the island is showing.
    ANSWER_EVENT = "answer_event"
    CLIPBOARD_HEIC = "clipboard_heic"
    CLIPBOARD_SEARCH = "clipboard_search"
    CLIPBOARD_PAUSE = "clipboard_pause"
    CLIPBOARD_RESUME = "clipboard_resume"
    SCREEN = "screen"
    SELECTED_SUMMARY = "selected_summary"
    WINDOW = "window"
    DIAGNOSTICS = "diagnostics"
    MAINTENANCE = "maintenance"
    SCHEDULE = "schedule"
    REMINDER = "reminder"
    SEARCH_FILES = "search_files"
    INDEX_FILES = "index_files"
    MARKET_QUOTE = "market_quote"
    CALCULATE = "calculate"
    WEATHER = "weather"
    UNKNOWN = "unknown"


@dataclass
class Command:
    intent: Intent
    target: str | None = None


def file_selection_command(text: str) -> int | str | None:
    words = " ".join(re.findall(r"\w+", text.casefold()))
    actions = {
        "cancel": "cancel", "abbrechen": "cancel",
        "show newer files": "newer", "neuere dateien anzeigen": "newer",
        "show older files": "older", "ältere dateien anzeigen": "older",
    }
    if words in actions:
        return actions[words]
    ordinal = re.fullmatch(r"(?:the )?(first|second|third|1|2|3)(?: one| file)?", words)
    if ordinal:
        return {"first": 0, "second": 1, "third": 2, "1": 0, "2": 1, "3": 2}[ordinal[1]]
    return None
