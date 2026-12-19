"""Deterministic questions for incomplete routed commands."""

from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path

from luma.agenda import request as calendar
from luma.core.clarification import Choice, PendingRequest, Resolution, normalize
from luma.core.command import Command, Intent, file_selection_command
from luma.core.execution import ActionResult
from luma.diagnostics import Request, session_request
from luma.maintenance import MaintenanceError, native
from luma.maintenance.scope import Identity, Scope, safe_name
from luma.nlu import everyday
from luma.search.matcher import FileSearch, short_path


def calendar_question(original: str, draft: calendar.MissingTime) -> PendingRequest:
    german = draft.german
    choices = ()
    if draft.day is None:
        field = "date"
        question = "An welchem Tag?" if german else "What date should I schedule it?"
    elif draft.start is None and not draft.all_day:
        field = "time"
        question = "Um welche Uhrzeit, oder ganztägig?" if german else "What time should I schedule it, or is it all-day?"
        choices = (Choice("Ganztägig" if german else "All day", "all day"),
                   Choice("Uhrzeit wählen" if german else "Choose time", "", editor="time"))
    else:
        field = "duration"
        question = "Wie lange soll der Termin dauern?" if german else "How long should the event last?"
        choices = tuple(Choice(f"{n} min", f"{n} minutes") for n in (30, 60))

    def advance(value: object) -> PendingRequest | Resolution:
        assert isinstance(value, calendar.MissingTime)
        if value.day is not None and (value.all_day or value.start is not None and value.end is not None):
            event = calendar.EventDraft(value.title, value.day, value.start, value.end, value.repeat, value.german)
            if calendar.valid_wall_times(event, datetime.now().astimezone()):
                return Resolution(Intent.ADD_EVENT, event, value.automatic)
        return calendar_question(original, value)

    label = draft.title
    if draft.day is not None:
        label += f" · {draft.day:%a, %d %b}"
    if draft.start is not None:
        label += f" · {draft.start:%H:%M}"

    def accept(text: str) -> calendar.MissingTime | None:
        now = datetime.now().astimezone()
        value = calendar.update_timing(draft, text, now)
        if value is None or value == draft or value.day is not None and value.day < now.date():
            return None
        if value.start is not None:
            tentative = calendar.EventDraft(value.title, value.day or now.date(), value.start, value.end,
                                             value.repeat, value.german)
            start = tentative.moments()[0]
            if value.day is not None and start <= now:
                return None
            if value.day is not None and value.end is not None and not calendar.valid_wall_times(tentative, now):
                return None
        return value

    return PendingRequest(Intent.ADD_EVENT, original, draft, field, question, accept, advance, choices,
                          "authorized calendar; review when required", (label,))


def incomplete_conversion(text: str) -> str | None:
    match = re.fullmatch(r"(?:please )?convert (.+)", normalize(text))
    if match is None or re.search(r"\b(?:to|into|as)\b", match[1]):
        return None
    return match[1]


def conversion_question(original: str, source: str) -> PendingRequest:
    def accept(text: str) -> Command | None:
        target = normalize(text).removeprefix("to ").removeprefix("as ")
        if target not in everyday.FORMATS:
            return None
        return everyday.conversion(f"convert {source} to {target}")

    def advance(value: object) -> Resolution:
        assert isinstance(value, Command)
        return Resolution(value.intent, value)

    if re.search(r"\b(?:video|movie|clip)\b", source):
        formats = ("MP4", "WEBM")
    elif re.search(r"\b(?:audio|recording|song)\b", source):
        formats = ("MP3", "WAV", "FLAC")
    elif re.search(r"\b(?:pdf|document)\b", source):
        formats = ("TXT", "PNG", "JPEG")
    else:
        formats = ("PDF", "PNG", "JPEG")
    return PendingRequest(Intent.CONVERT, original, source, "format", "Which output format?",
                          accept, advance, tuple(Choice(name, name.lower()) for name in formats),
                          "review the file and conversion before writing")


def file_question(original: str, search: FileSearch) -> PendingRequest:
    matches = search.matches[:3]

    def accept(text: str) -> int | str | None:
        value = file_selection_command(text)
        if isinstance(value, int) and 0 <= value < len(matches):
            return value
        if normalize(text) == "see all":
            return "all"
        return None

    def advance(value: object) -> Resolution:
        if isinstance(value, int):
            return Resolution(Intent.OPEN_FILE, (search, matches[value].path))
        return Resolution(Intent.SEARCH_FILES, Command(Intent.SEARCH_FILES, search.label))

    rows = tuple(f"{i}. {short_path(match.path)}" for i, match in enumerate(matches, 1))
    choices = tuple(Choice(str(i), str(i)) for i in range(1, len(matches) + 1))
    if len(search.matches) > len(matches):
        # Keep the full picker available without crowding the island controls.
        choices = (*choices[:2], Choice("See all", "see all"))
    return PendingRequest(Intent.SEARCH_FILES, original, search, "file", "Which file?",
                          accept, advance, choices, "approved indexed files", rows)


def reminder_draft(text: str) -> calendar.MissingTime | None:
    match = re.fullmatch(r"remind me (?:(today|tomorrow) )?to (.{1,160})",
                         re.sub(r"^(?:hey )?luma(?:,\s*|\s+)", "", text.strip(), flags=re.IGNORECASE).rstrip(".!?"),
                         flags=re.IGNORECASE)
    if match is None:
        return None
    day, message = match.groups()
    if day is None and (ending := re.fullmatch(r"(.+?) (today|tomorrow)", message, flags=re.IGNORECASE)):
        message, day = ending.groups()
    if re.search(r"\b(?:tonight|at \d|in \d|on (?:mon|tues|wednes|thurs|fri|satur|sun)day)\b", message, re.IGNORECASE):
        return None
    draft = calendar.MissingTime(message)
    return calendar.update_timing(draft, day, datetime.now().astimezone()) if day else draft


def reminder_question(original: str, timing: calendar.MissingTime) -> PendingRequest:
    message = timing.title

    def accept(text: str) -> calendar.MissingTime | None:
        now = datetime.now().astimezone()
        value = calendar.update_timing(timing, text, now)
        if value is None or value.all_day or value.minutes or value == timing:
            return None
        if value.day is not None and (value.day - now.date()).days not in (0, 1):
            return None
        if value.start is not None and value.day is not None:
            wall = datetime.combine(value.day, value.start)
            if wall.astimezone() <= now or wall.astimezone().replace(tzinfo=None) != wall:
                return None
        return value

    def advance(value: object) -> Resolution | PendingRequest:
        assert isinstance(value, calendar.MissingTime)
        if value.day is None or value.start is None:
            return reminder_question(original, value)
        day = "today" if value.day == datetime.now().date() else "tomorrow"
        command = f"remind me {day} at {value.start:%H:%M} to {message}"
        return PendingRequest(
            Intent.SCHEDULE, original, value, "approval", "Set this reminder?",
            lambda text: True if normalize(text) in {"yes", "approve", "set reminder"} else None,
            lambda approved: Resolution(Intent.SCHEDULE, command, approved is True),
            (Choice("Set reminder", "approve"),), "explicit reminder approval",
            (message, f"{day.capitalize()} at {value.start:%H:%M}", "Luma must be open to show it."),
        )

    field = "time" if timing.day is not None else "date" if timing.start is not None else "date and time"
    question = "What time should I remind you?" if timing.day is not None else "When should I remind you?"
    detail = f"{timing.day:%a, %d %b}" if timing.day is not None else "Choose today or tomorrow."
    choices = (Choice("Choose time", "", editor="time"),) if timing.day is not None else ()
    return PendingRequest(Intent.SCHEDULE, original, timing, field, question,
                          accept, advance, choices, "explicit reminder approval", (message, detail))


def ambiguous_price(text: str) -> bool:
    return re.fullmatch(r"what(?: is|'s) (?:apple's price|the price of apple)", normalize(text).replace("’", "'")) is not None


def price_question(original: str) -> PendingRequest:
    def accept(text: str) -> str | None:
        value = normalize(text)
        if value in {"stock", "stock price", "shares", "apple stock"}:
            return "stock"
        match = re.fullmatch(r"(?:apple )?(iphone|ipad|macbook|imac|airpods|apple watch)(?: .+)?", value)
        return value if match else None

    def advance(value: object) -> Resolution | PendingRequest:
        assert isinstance(value, str)
        if value == "stock":
            return Resolution(Intent.MARKET_QUOTE, Command(Intent.MARKET_QUOTE, "Apple"))
        return PendingRequest(
            Intent.MARKET_QUOTE, original, value, "region", "Which country or currency?",
            lambda text: normalize(text).upper() if normalize(text) in {"chf", "eur", "usd", "gbp", "cad", "aud",
                                                                      "switzerland", "germany", "united states",
                                                                      "united kingdom", "canada", "australia"} else None,
            lambda region: Resolution(Intent.CLARIFY, f"What is the current Apple price of {value} in {region}?"),
            tuple(Choice(currency, currency) for currency in ("CHF", "EUR", "USD")),
            "existing online knowledge preference", (value,),
        )

    return PendingRequest(Intent.MARKET_QUOTE, original, "Apple", "price type",
                          "Apple stock or an Apple product?", accept, advance,
                          (Choice("Stock price", "stock"),), detail=("For a product, enter its name.",))


@dataclass(frozen=True, slots=True)
class FileMove:
    source: Scope
    destination: Scope
    filename: str
    identity: Identity

    def apply(self) -> None:
        native.move(self.source, (self.filename,), (self.filename,), self.identity, {}, target_scope=self.destination)


def incomplete_move(text: str) -> bool:
    return re.fullmatch(r"(?:please )?move (?:this|that|the|a) (?:file|document|pdf)", normalize(text)) is not None


def move_question(original: str, source: Path | None = None) -> PendingRequest:
    def accept(text: str) -> Path | None:
        path = Path(text.strip())
        return path if path.is_absolute() else None

    def advance(value: object) -> PendingRequest | ActionResult:
        assert isinstance(value, Path)
        if source is None:
            if not value.is_file() or not safe_name(value.name):
                return ActionResult("Choose a regular local file with a supported name.", False, log=False)
            return move_question(original, value)
        try:
            begin, end = Scope.grant(source.parent), Scope.grant(value)
            if begin == end or begin.device != end.device:
                raise MaintenanceError("Choose a different folder on the same local volume.")
            if (end.path / source.name).exists():
                raise MaintenanceError("A file with that name already exists in the destination.")
            identity = native.file_id(begin, (source.name,))
        except (OSError, MaintenanceError) as error:
            detail = str(error) if isinstance(error, MaintenanceError) else "One of the selected locations is unavailable."
            return ActionResult(detail, False, log=False)
        plan = FileMove(begin, end, source.name, identity)
        return PendingRequest(
            Intent.MOVE_FILE, original, plan, "approval", "Move this file?",
            lambda text: True if normalize(text) in {"yes", "move", "approve", "move file"} else None,
            lambda approved: Resolution(Intent.MOVE_FILE, plan, approved is True),
            (Choice("Move file", "approve"),), "explicit approval of source and destination",
            (short_path(source), f"To {short_path(end.path)}"),
        )

    return PendingRequest(
        Intent.MOVE_FILE, original, source, "source" if source is None else "destination",
        "Which file should I move?" if source is None else "Where should I move it?", accept, advance,
        (Choice("Select file", "", editor="file"),) if source is None else (Choice("Choose folder", "", editor="folder"),),
        "explicit approval of source and destination", (source.name,) if source else (),
    )


def power_question(original: str, request: Request) -> PendingRequest:
    from luma.diagnostics.power import until_seconds

    german = normalize(original).startswith(("halte ", "wachhalten", "lass "))

    def accept(text: str) -> str | None:
        text = normalize(text).removeprefix("actually ").removeprefix("make it ").removeprefix("stattdessen ")
        if re.fullmatch(r"\d{1,2}:\d{2}", text):
            text = f"until {text}"
        reply = session_request(text)
        if reply is None or (reply.session == "until" and until_seconds(reply.target) is None):
            return None
        return text if reply.seconds or reply.session else None

    def advance(value: object) -> Resolution:
        return Resolution(Intent.DIAGNOSTICS, Command(Intent.DIAGNOSTICS, f"{original} || {value}"))

    choices = (
        Choice("30 min", "30 minutes"), Choice("1 h", "1 hour"),
        Choice("Unbegrenzt" if german else "Indefinitely", "indefinitely"),
        Choice("Uhrzeit wählen" if german else "Choose time", "", editor="time"),
    )
    return PendingRequest(Intent.DIAGNOSTICS, original, request, "duration",
                          "Wie lange soll dein Mac wach bleiben?" if german else "How long should Keep Awake run?",
                          accept, advance, choices, "explicit temporary sleep request")


def selection_language_question(original: str) -> PendingRequest:
    languages = {"english": "English", "englisch": "English", "german": "German", "deutsch": "German"}
    return PendingRequest(
        Intent.SELECTED_SUMMARY, original, "translate", "language", "Translate into which language?",
        lambda text: languages.get(normalize(text).removeprefix("into ").removeprefix("to ")),
        lambda value: Resolution(Intent.SELECTED_SUMMARY, Command(Intent.SELECTED_SUMMARY, f"Translate:{value}")),
        (Choice("English", "English"), Choice("German", "German")),
    )


def screen_question(original: str) -> PendingRequest:
    aliases = {"window": "window", "active window": "window", "display": "region", "region": "region",
               "choose area": "region", "screenshot": "image", "image": "image"}
    return PendingRequest(
        Intent.SCREEN, original, original, "screen source", "Which content should I look at?",
        lambda text: aliases.get(normalize(text)),
        lambda value: Resolution(Intent.SCREEN, Command(Intent.SCREEN, f"visual:{value}:{original}")),
        (Choice("Active window", "window"), Choice("Choose area", "region"), Choice("Screenshot", "image")),
    )
