"""Backward-compatible command entry point using typed, allowlisted actions."""

import json
import logging
import sys
import time
from collections.abc import Callable
from dataclasses import replace
from datetime import datetime, timedelta
from datetime import time as day_time
from pathlib import Path
from uuid import uuid4

from luma.actions.files import open_file_error
from luma.actions.math_requests import answer_calculation
from luma.actions.schedules import Confirm, run_schedule
from luma.agenda import answer as agenda_answer
from luma.agenda import compose as agenda_compose
from luma.agenda import request as agenda_request
from luma.agenda import sources as agenda_sources
from luma.ai.service import get_interpreter
from luma.core import questions
from luma.core.clarification import PendingRequest, Resolution, clarifications
from luma.core.command import Command, Intent, file_selection_command
from luma.core.execution import ActionRegistry, ActionRequest, ActionResult, Capability
from luma.core.presentation import ResultCard
from luma.integrations.credentials import CredentialError, read_secret
from luma.integrations.google_calendar import CalendarError
from luma.integrations.google_oauth import GoogleAuthError
from luma.integrations.http import NetworkError
from luma.knowledge import (
    OPEN_METEO_SOURCE,
    TWELVE_DATA_SOURCE,
    Citation,
)
from luma.maintenance import MaintenanceError
from luma.markets import quotes as market_quotes
from luma.markets import request as market_request
from luma.markets.twelve_data import KEY_SLOT as TWELVE_DATA_KEY_SLOT
from luma.markets.twelve_data import MarketDataError, TwelveData
from luma.nlu.router import route_command
from luma.paths import application_settings, database_path
from luma.search.catalog import (
    IndexReport,
    configured,
    folders,
    indexed_count,
    synchronize_report,
)
from luma.search.matcher import (
    AmbiguousFiles,
    FileSearch,
    can_open_indexed,
    describe_opened,
    search_files,
    short_path,
)
from luma.services.logger import log_command
from luma.weather import locate as weather_locate
from luma.weather import report as weather_report
from luma.weather import request as weather_request
from luma.weather.open_meteo import OpenMeteoProvider
from luma.weather.provider import WeatherError


def _ms_since(start: float) -> float:
    return (time.perf_counter() - start) * 1000


_NO_FOLDERS = ("File search isn't set up yet. Say “Index my files” to choose folders, such as your Desktop, "
               "Documents and Downloads.")


def _index_state(db_path: Path) -> tuple[int, int]:
    """Approved folders and indexed files; (0, 0) before setup."""
    if not db_path.exists() or not configured(db_path):
        return 0, 0
    return len(folders(db_path)), indexed_count(db_path)


def _not_found(target: str, label: str, db_path: Path) -> str:
    approved, files = _index_state(db_path)
    if not approved:
        return f"File not found: {_NO_FOLDERS}"
    if not files:
        return "File not found: your file index is empty. Say “Index my files” to scan your approved folders."
    places = "folder" if approved == 1 else "folders"
    return (f"File not found: no indexed file matches “{label or target}” in your {approved:,} approved {places} "
            f"({files:,} files). If you added it recently, say “Update my file index”.")


def _open_indexed_file(
    request: ActionRequest,
    on_file_opened: Callable[[FileSearch, Path], None] | None,
) -> ActionResult:
    target = request.command.target
    if not target:
        return ActionResult("Unknown command.", False, "missing_target")

    db_path = database_path()
    search = search_files(target, db_path, stop_requested=request.stop_requested)
    if search.matches and search.direct is None:
        selection = AmbiguousFiles(search)
        if request.source in {"voice", "chat"}:
            raise selection
        return ActionResult(selection.describe_choices(), False, "ambiguous_file", log=False)

    if search.direct is None:
        return ActionResult(_not_found(target, search.label, db_path), False, "file_not_found")

    return _open_file_choice(request, search, search.direct.path, on_file_opened)


def _open_file_choice(
    request: ActionRequest, search: FileSearch, file_path: Path,
    on_file_opened: Callable[[FileSearch, Path], None] | None,
) -> ActionResult:
    db_path = database_path()
    # Recheck the approved index immediately before the OS open call.
    if not can_open_indexed(file_path, db_path):
        return ActionResult(
            f"File is no longer available in the approved index: {file_path}",
            False,
            "file_open_failed",
        )

    request.check_cancel()
    open_error = open_file_error(file_path)
    if open_error is not None:
        return ActionResult(open_error, False, "file_open_failed")

    if on_file_opened is not None:
        on_file_opened(search, file_path)
    return ActionResult(describe_opened(file_path), True)


def describe_index(report: IndexReport) -> str:
    places = "folder" if report.roots == 1 else "folders"
    changes = (f"{report.added:,} new, {report.removed:,} removed" if report.added or report.removed
               else "no changes since the last scan")
    lines = [f"File index updated: {report.files:,} files in {report.roots:,} approved {places} ({changes})."]
    if report.missing:
        lines.append("Approved folders that no longer exist: "
                     + ", ".join(short_path(Path(path)) for path in report.missing[:5]) + ".")
    if report.inaccessible:
        shown = ", ".join(short_path(Path(path)) for path in report.inaccessible[:5])
        more = f" and {len(report.inaccessible) - 5:,} more" if len(report.inaccessible) > 5 else ""
        lines.append(f"{len(report.inaccessible):,} folders could not be read (permission denied): {shown}{more}."
                     if len(report.inaccessible) != 1 else f"1 folder could not be read (permission denied): {shown}.")
        if sys.platform == "darwin":
            lines.append("Allow access in System Settings › Privacy & Security › Files and Folders.")
    other = [error for error in report.errors if "permission denied" not in error.casefold()
             and "operation not permitted" not in error.casefold()]
    if other:
        lines.append(f"{len(other):,} other problems: " + "; ".join(other[:3]))
    return "\n".join(lines)


def _index_files(request: ActionRequest, on_tool_opened: Callable[[str], None] | None) -> ActionResult:
    db_path = database_path()
    if not _index_state(db_path)[0]:
        if on_tool_opened is not None:
            on_tool_opened("index-setup")
        return ActionResult(_NO_FOLDERS, False, "index_not_configured")
    never: Callable[[], bool] = lambda: False
    report = synchronize_report(
        db_path, request.stop_requested or never, rebuild=request.command.target == "rebuild",
    )
    if report.cancelled:
        raise InterruptedError("Indexing cancelled.")
    if on_tool_opened is not None:
        on_tool_opened("index-updated")
    unreadable = set(report.missing) | set(report.inaccessible)
    failed = all(str(root) in unreadable for root in folders(db_path))
    return ActionResult(describe_index(report), not failed, "index_failed" if failed else None)


def _calculate(request: ActionRequest) -> ActionResult:
    target = request.command.target
    if not target:
        return ActionResult("Calculation failed.", False, "calculation_failed")
    result = answer_calculation(target, context=request.input_text)
    if not result.success:
        return ActionResult(result.text, False, "calculation_failed")
    text = f"Result: {result.text}"
    # The calculator emits normalized output. Only its first line is shown over other apps.
    return ActionResult(text, True, card=ResultCard("Calculator", (result.text.splitlines()[0],)))


def _weather(request: ActionRequest) -> ActionResult:
    target = request.command.target or ""
    weather = weather_request.parse(request.input_text or "")
    if weather is None and (follow := weather_request.follow_up(request.input_text or "")) is not None:
        previous = weather_locate.recent()
        weather = weather_request.merge(previous[0], follow) if previous else replace(follow, day=follow.day or "today")
    if weather is None:
        # A validated AI fallback carries only a period.
        weather = weather_request.from_target(target)
    if weather is None:
        return ActionResult("Unknown weather period.", False, "invalid_weather_period")
    provider = OpenMeteoProvider(timeout=6.0, stop_requested=request.stop_requested)
    try:
        place = weather_locate.resolve(
            weather, lambda name: provider.geocode(name, german=weather.german), application_settings(),
            weather_device_location(),
        )
        request.check_cancel()
        forecast = provider.forecast(place, hourly=weather.hourly)
        request.check_cancel()
        report = weather_report.compose(forecast, weather)
    except weather_locate.LocationNeeded as error:
        return ActionResult(str(error), False, "weather_location_required")
    except WeatherError as error:
        return ActionResult(str(error), False, "weather_failed")
    weather_locate.remember(replace(weather, day=report.day.isoformat(), follow_up=False), place)
    return ActionResult(
        report.text, True, card=ResultCard(report.title, report.rows),
        citation=Citation("Open-Meteo · CC BY 4.0", OPEN_METEO_SOURCE),
    )


def _market_quote(request: ActionRequest) -> ActionResult:
    parsed = market_request.parse(request.input_text or "") or market_request.QuoteRequest(
        (request.command.target or "").casefold(), request.command.target or "")
    if not parsed.query:
        return ActionResult("Name a company, ticker or index, for example “Tesla stock price”.", False, "quote_missing")
    online = application_settings().value("online_knowledge_enabled", False, type=bool) is True
    if not online:
        return ActionResult("Stock quotes come from Twelve Data online. Turn on Online lookup in Options, then ask "
                            "again.", False, "online_disabled")
    try:
        api_key = market_key()
    except CredentialError as error:
        return ActionResult(str(error), False, "quote_failed")
    if not api_key:
        return ActionResult("Stock quotes need your own free Twelve Data API key. Add it in Options › Market data; "
                            "the free plan is for personal use.", False, "quote_key_missing")
    provider = TwelveData(api_key, stop=request.stop_requested)
    try:
        result = market_quotes.answer(parsed, provider)
    except market_quotes.Ambiguous as error:
        return ActionResult(str(error), False, "quote_ambiguous")
    except MarketDataError as error:
        return ActionResult(str(error), False, "quote_failed")
    request.check_cancel()
    return ActionResult(result.text, True, card=ResultCard(result.title, result.rows),
                        citation=Citation("Market data by Twelve Data", TWELVE_DATA_SOURCE))


def calendar_events(start: datetime, end: datetime, stop: Callable[[], bool] | None) -> tuple:
    """Events in the connected calendar; replaced in tests."""
    return agenda_sources.read(start, end, stop)


def calendar_target(stop: Callable[[], bool] | None) -> agenda_sources.Target:
    """Where an approved event will go; replaced in tests."""
    return agenda_sources.target(stop)


def _calendar_failure(error: Exception, on_tool_opened: Callable[[str], None] | None) -> ActionResult:
    if isinstance(error, agenda_sources.NotConnected):
        if on_tool_opened is not None:
            on_tool_opened("calendar-connect")
        return ActionResult(str(error), False, "calendar_not_connected")
    if isinstance(error, NetworkError):
        return ActionResult("Couldn't reach your calendar. Check your internet connection and try again.", False,
                            "calendar_offline")
    return ActionResult(str(error) or "Calendar is unavailable right now.", False, "calendar_failed")


_CALENDAR_ERRORS = (CalendarError, CredentialError, GoogleAuthError, NetworkError, OSError)


def _agenda(request: ActionRequest, on_tool_opened: Callable[[str], None] | None) -> ActionResult:
    now = datetime.now().astimezone()
    text = request.input_text or ""
    query = agenda_request.parse_query(text, now) or agenda_request.follow_up(text, now) or agenda_request.AgendaQuery(
        "day", now.date(), 1, "today")
    if query.kind == "next":
        # Start a little earlier so an event that is already under way counts as “now”.
        start, end = now - timedelta(hours=12), now + timedelta(days=30)
    else:
        start = datetime.combine(query.first, day_time()).astimezone()
        # A day looks a week ahead, so an empty day can say what comes next.
        end = datetime.combine(query.first + timedelta(days=query.days if query.kind != "day" else 8),
                               day_time()).astimezone()
    try:
        events = calendar_events(start, end, request.stop_requested)
    except InterruptedError:
        raise
    except _CALENDAR_ERRORS as error:
        return _calendar_failure(error, on_tool_opened)
    request.check_cancel()
    answer = agenda_compose.answer(query, events, now)
    agenda_request.remember_query(query)
    return ActionResult(answer.text, True, card=answer.card)


def _add_event(request: ActionRequest, on_tool_opened: Callable[[str], None] | None,
               *, allow_direct_calendar: bool = False) -> ActionResult:
    now = datetime.now().astimezone()
    text = request.input_text or ""
    if request.command.target == "follow-up" and (missing := agenda_request.awaiting()) is not None:
        draft: agenda_request.EventDraft | agenda_request.MissingTime | None = agenda_request.complete(missing, text, now)
    else:
        draft = agenda_request.parse_draft(text, now, clarify=on_tool_opened is not None)
    if isinstance(draft, agenda_request.MissingTime):
        if on_tool_opened is not None:
            return _ask(questions.calendar_question(text, draft), on_tool_opened)
        agenda_request.remember_missing(draft)
        question = (f"Wann soll ich „{draft.title}“ eintragen? Zum Beispiel „morgen um 15 Uhr“." if draft.german
                    else f"When should I add “{draft.title}”? For example “tomorrow at 3 pm”.")
        return ActionResult(question, True, log=False)
    if draft is None:
        return ActionResult("Say the event and when, for example “add dentist tomorrow at 3 pm”.", False,
                            "event_unclear", log=False)
    agenda_request.forget_missing()
    direct = (
        allow_direct_calendar and request.command.target != "follow-up"
        and agenda_request.parse_draft(text, now, direct=True) == draft
    )
    return _send_event(request, draft, on_tool_opened, direct=direct)


def _send_event(
    request: ActionRequest, draft: agenda_request.EventDraft, on_tool_opened: Callable[[str], None] | None,
    *, direct: bool,
) -> ActionResult:
    if on_tool_opened is None:
        return ActionResult("Open Luma on your desktop to add calendar events.", False, "ui_unavailable", log=False)
    try:
        target = calendar_target(request.stop_requested)
    except InterruptedError:
        raise
    except _CALENDAR_ERRORS as error:
        failure = _calendar_failure(error, on_tool_opened)
        return replace(failure, log=False)
    request.check_cancel()
    direct = (
        direct and target.kind != "browser"
        and application_settings().value(agenda_sources.DIRECT_CREATION_KEY, True, type=bool) is True
    )
    destination = {"kind": target.kind, "name": target.name}
    if target.calendar_id:
        destination.update(calendar_id=target.calendar_id, account_id=target.account_id)
    proposal = {"draft": json.loads(draft.to_json()), "target": destination, "request_id": uuid4().hex, "direct": direct}
    on_tool_opened("calendar-add:" + json.dumps(proposal, ensure_ascii=False))
    if target.kind == "browser":
        return ActionResult(
            f"Opening Google Calendar with “{draft.title}” filled in. Select Save there to add it.", True, log=False,
        )
    if direct:
        return ActionResult("Kalendereintrag wird erstellt…" if draft.german else "Adding the event to Calendar…",
                            True, log=False)
    return ActionResult(agenda_compose.draft_sentence(draft, target.name), True, log=False)


def _ask(pending: PendingRequest, send: Callable[[str], None]) -> ActionResult:
    clarifications.set(pending)
    send(f"clarification:{pending.token}")
    return ActionResult(pending.question, True, log=False)


def _resolve_clarification(
    result: Resolution, request: ActionRequest, registry: ActionRegistry, send: Callable[[str], None],
    on_file_opened: Callable[[FileSearch, Path], None] | None, *, allow_direct_calendar: bool,
) -> ActionResult:
    request.check_cancel()
    value = result.value
    if result.intent is Intent.ADD_EVENT and isinstance(value, agenda_request.EventDraft):
        return _send_event(request, value, send, direct=allow_direct_calendar and result.automatic)
    if result.intent is Intent.OPEN_FILE and isinstance(value, tuple):
        return _open_file_choice(request, value[0], value[1], on_file_opened)
    if result.intent is Intent.SEARCH_FILES and isinstance(value, Command):
        send(f"files:{value.target or ''}")
        return ActionResult("Choose from the matching files in Luma.", True, log=False)
    if result.intent is Intent.SCHEDULE and isinstance(value, str) and result.automatic:
        return run_schedule(value, lambda _: True)
    if result.intent is Intent.MOVE_FILE and isinstance(value, questions.FileMove) and result.automatic:
        try:
            value.apply()
        except (OSError, MaintenanceError):
            logging.getLogger(__name__).debug("Reviewed file move failed", exc_info=True)
            return ActionResult("The file could not be moved. Check the selected locations and try again.", False,
                                log=False)
        return ActionResult(f"Moved {value.filename} to {short_path(value.destination.path)}.", True, log=False)
    if result.intent is Intent.CLARIFY and isinstance(value, str):
        from luma.ai.chat import local_chat_reply

        online = application_settings().value("online_knowledge_enabled", False, type=bool) is True
        if not online:
            return ActionResult("Enable online knowledge in Settings to look up current product prices.", False,
                                log=False)
        found: list[Citation] = []
        answer = local_chat_reply(
            f"Search the web for an official source. {value}", (), online=online,
            on_sources=found.extend, stop_requested=request.stop_requested,
        )
        return ActionResult(answer, bool(found), log=False, citation=found[0] if found else None)
    if isinstance(value, Command):
        query = f"{value.target} stock price" if value.intent is Intent.MARKET_QUOTE else request.input_text
        return registry.dispatch(replace(request, command=value, input_text=query))
    return ActionResult("That choice is unavailable.", False, log=False)


def _answer_event(request: ActionRequest, on_tool_opened: Callable[[str], None] | None) -> ActionResult:
    """Carry out “yes”, “no” or “undo” for the calendar question the island is showing."""
    question = agenda_answer.asking()
    answer = agenda_answer.parse(request.input_text or "")
    if question is None or answer is None or answer.choice != request.command.target or on_tool_opened is None:
        return ActionResult("There is no calendar question to answer right now.", False, "no_question", log=False)
    on_tool_opened(f"calendar-answer:{answer.choice}")
    return ActionResult(agenda_answer.reply(answer, question), True, log=False)


def market_key() -> str | None:
    """The user's Twelve Data key from the system credential vault; replaced in tests."""
    return read_secret(TWELVE_DATA_KEY_SLOT)


def weather_device_location():
    """The platform's one-shot location provider; replaced in tests."""
    return weather_locate.device_provider()


def _open_tool(tool: str, title: str, on_tool_opened: Callable[[str], None] | None) -> ActionResult:
    if on_tool_opened is None:
        return ActionResult(f"Open Luma Assistant on your desktop to use the {title.lower()}.", False, "ui_unavailable")
    on_tool_opened(tool)
    return ActionResult(f"Opened Luma {title}.", True)


def _command_registry(
    on_file_opened: Callable[[FileSearch, Path], None] | None,
    on_tool_opened: Callable[[str], None] | None,
    *,
    allow_direct_calendar: bool = False,
) -> ActionRegistry:
    # A per-call registry keeps GUI callbacks isolated between requests.
    registry = ActionRegistry()
    registry.register(
        Capability(Intent.OPEN_FILE, "Open indexed file"),
        lambda item: _open_indexed_file(item, on_file_opened),
    )
    registry.register(Capability(Intent.CALCULATE, "Calculate"), _calculate)
    registry.register(Capability(Intent.AGENDA, "Answer calendar questions"),
                      lambda item: _agenda(item, on_tool_opened))
    registry.register(Capability(Intent.ADD_EVENT, "Handle an explicit calendar creation request"),
                      lambda item: _add_event(item, on_tool_opened, allow_direct_calendar=allow_direct_calendar))
    registry.register(Capability(Intent.ANSWER_EVENT, "Answer the calendar question in the island"),
                      lambda item: _answer_event(item, on_tool_opened))
    registry.register(Capability(Intent.WEATHER, "Weather"), _weather)
    registry.register(
        Capability(Intent.OPEN_CONVERTER, "Open Converter"),
        lambda item: _open_tool("converter", "Converter", on_tool_opened),
    )
    registry.register(
        Capability(Intent.OPEN_CALENDAR, "Open Calendar"),
        lambda item: _open_tool(
            f"calendar-{item.command.target}" if item.command.target in ("today", "tomorrow") else "calendar",
            "Calendar", on_tool_opened,
        ),
    )
    def clipboard(tool: str, message: str) -> ActionResult:
        if on_tool_opened is None:
            return ActionResult("Open the Luma desktop panel to use the clipboard.", False, "ui_unavailable", log=False)
        on_tool_opened(tool)
        return ActionResult(message, True, log=False)

    registry.register(
        Capability(Intent.CLIPBOARD_HEIC, "Convert clipboard image to HEIC"),
        lambda _item: clipboard("clipboard-heic", "Review the clipboard image in Converter."),
    )
    registry.register(
        Capability(Intent.CLIPBOARD_SEARCH, "Search clipboard history"),
        lambda item: clipboard("clipboard-search:" + (item.command.target or ""), "Opened clipboard history."),
    )
    registry.register(
        Capability(Intent.CLIPBOARD_PAUSE, "Pause clipboard history"),
        lambda _item: clipboard("clipboard-pause", "Opened clipboard history controls."),
    )
    registry.register(
        Capability(Intent.CLIPBOARD_RESUME, "Resume clipboard history"),
        lambda _item: clipboard("clipboard-resume", "Opened clipboard history controls."),
    )
    def screen(item: ActionRequest) -> ActionResult:
        if on_tool_opened is None:
            return ActionResult("Open the Luma desktop panel to use screen tools.", False, "ui_unavailable", log=False)
        target = item.command.target or "extract"
        if target == "context":
            return _ask(questions.screen_question(item.input_text), on_tool_opened)
        on_tool_opened(f"screen-{target}")
        return ActionResult("Choose a screen source or image in Luma." if ":" not in target else
                            "Screen tools opened in Assistant.", True, log=False)

    registry.register(Capability(Intent.SCREEN, "Open screen understanding"), screen)

    def selected_summary(item: ActionRequest) -> ActionResult:
        if on_tool_opened is None:
            return ActionResult("Open the Luma desktop panel to summarize a selection.", False, "ui_unavailable", log=False)
        if item.command.target == "Translate:":
            return _ask(questions.selection_language_question(item.input_text), on_tool_opened)
        on_tool_opened(f"selection:{item.command.target or 'Summarize:'}")
        return ActionResult("Reading the selection on-device…", True, log=False)

    registry.register(Capability(Intent.SELECTED_SUMMARY, "Summarize explicitly selected text"), selected_summary)
    def window(item: ActionRequest) -> ActionResult:
        if on_tool_opened is None:
            return ActionResult("Open Luma's desktop panel to manage windows.", False, "ui_unavailable", log=False)
        on_tool_opened(f"window:{item.command.target}")
        return ActionResult("Checking the requested window action…", True, log=False)

    registry.register(Capability(Intent.WINDOW, "Manage selected windows"), window)

    def diagnostics(item: ActionRequest) -> ActionResult:
        from luma.diagnostics import parse, session_request
        from luma.diagnostics.power import until_seconds

        if on_tool_opened is None:
            return ActionResult("Open Luma's desktop panel to use system tools.", False, "ui_unavailable", log=False)
        original, _, reply = (item.command.target or "").partition(" || ")
        request = parse(original)
        if request is not None and request.kind == "keep" and not reply:
            needs_duration = not request.seconds and not request.session
            invalid_end = request.session == "until" and until_seconds(request.target) is None
            if needs_duration or invalid_end:
                return _ask(questions.power_question(original, request), on_tool_opened)
        if reply and session_request(reply) is None:
            return ActionResult("Choose a supported Keep Awake session.", False, log=False)
        on_tool_opened(f"diagnostics:{item.command.target}")
        return ActionResult("Running the requested system action…", True, log=False)

    registry.register(Capability(Intent.DIAGNOSTICS, "Measure system activity or request idle-sleep prevention"), diagnostics)
    def maintenance(item: ActionRequest) -> ActionResult:
        if on_tool_opened is None:
            return ActionResult("Open Luma’s desktop panel to review maintenance.", False, "ui_unavailable", log=False)
        if item.command.target in ("storage:ask", "storage:fragen"):
            from luma.storage.requests import storage_question

            return _ask(storage_question(item.input_text, item.command.target == "storage:fragen"), on_tool_opened)
        on_tool_opened(f"maintenance-{item.command.target}")
        if (item.command.target or "").startswith("storage"):
            if item.command.target == "storage:models":
                return ActionResult("Opened local models. File dates alone cannot verify whether a model is unused.", True, log=False)
            return ActionResult("Opened Storage for local review. Nothing has been moved.", True, log=False)
        if item.command.target == "desktop":
            return ActionResult("Looking at your Desktop. Nothing moves until you approve.", True, log=False)
        return ActionResult("Opened a maintenance review in Luma.", True, log=False)

    registry.register(Capability(Intent.MAINTENANCE, "Review app updates and approved local files"), maintenance)

    def convert(item: ActionRequest) -> ActionResult:
        if on_tool_opened is None:
            return ActionResult("Open Luma's desktop panel to convert files.", False, "ui_unavailable", log=False)
        category, output, name = (item.command.target or "image::").split(":", 2)
        path, note = "", ""
        if name:
            # Named files resolve only through the folders the user approved for indexing.
            db_path = database_path()
            item.check_cancel()
            search = search_files(name, db_path)
            if search.direct is not None and can_open_indexed(search.direct.path, db_path):
                path = str(search.direct.path)
            else:
                note = f" Add {name} with Add files or by dropping it; it has no single match in your indexed folders."
        on_tool_opened(f"convert:{category}:{output}:{path}")
        return ActionResult(
            f"Opened the Converter for {output}.{note}", True, log=False,
            card=ResultCard("Ready to convert", ("Review the file and format in Luma.",)),
        )

    registry.register(Capability(Intent.CONVERT, "Prepare a local file conversion"), convert)

    def find_files(item: ActionRequest) -> ActionResult:
        if on_tool_opened is None:
            return ActionResult("Open Luma's desktop panel to search files.", False, "ui_unavailable", log=False)
        query = item.command.target or ""
        if query:
            search = search_files(query, database_path(), stop_requested=item.stop_requested)
            if len(search.matches) > 1:
                return _ask(questions.file_question(item.input_text, search), on_tool_opened)
        on_tool_opened(f"files:{query}")
        return ActionResult(f"Searching approved files for {query}." if query else "Type a file name to search.", True, log=False)

    registry.register(Capability(Intent.SEARCH_FILES, "Search indexed file names"), find_files)
    registry.register(Capability(Intent.MARKET_QUOTE, "Look up a market quote"), _market_quote)
    registry.register(
        Capability(Intent.INDEX_FILES, "Update the index of approved folders"),
        lambda item: _index_files(item, on_tool_opened),
    )
    return registry


def process_command(
    input_text: str | None,
    source: str = "text",
    on_file_opened: Callable[[FileSearch, Path], None] | None = None,
    on_tool_opened: Callable[[str], None] | None = None,
    *,
    stop_requested: Callable[[], bool] | None = None,
    on_outcome: Callable[[bool], None] | None = None,
    on_card: Callable[[ResultCard], None] | None = None,
    on_source: Callable[[Citation], None] | None = None,
    confirm_schedule: Confirm | None = None,
    allow_direct_calendar: bool = False,
    clarification_token: str | None = None,
) -> str:
    """Preserve the CLI and orb response text, disambiguation, and logging."""
    if input_text is None or not input_text.strip():
        if on_outcome is not None:
            on_outcome(False)
        return "Unknown command."
    if stop_requested is not None and stop_requested():
        raise InterruptedError("Action cancelled.")

    start_time = time.perf_counter()
    command = route_command(input_text)
    request = ActionRequest(command, input_text, source, stop_requested)
    if on_tool_opened is not None:
        if clarification_token is not None or (command.intent is Intent.CLARIFY and command.target == "reply"):
            pending = clarifications.current()
            token = clarification_token or (pending.token if pending is not None else "")
            consumed = clarifications.reply(input_text, token)
            if isinstance(consumed, PendingRequest):
                on_tool_opened(f"clarification:{consumed.token}")
                message = (f"I couldn’t use that answer. {consumed.question}"
                           if pending is consumed else consumed.question)
                result = ActionResult(message, True, log=False)
            else:
                if pending is not None and (clarification_token is None or pending.token == clarification_token):
                    on_tool_opened(f"clarification-clear:{pending.token}")
                result = consumed if isinstance(consumed, ActionResult) else _resolve_clarification(
                    consumed, request, _command_registry(on_file_opened, on_tool_opened), on_tool_opened,
                    on_file_opened, allow_direct_calendar=allow_direct_calendar,
                )
            if on_outcome is not None:
                on_outcome(result.success)
            if on_source is not None and result.citation is not None:
                on_source(result.citation)
            return result.text
        if (discarded := clarifications.clear()):
            on_tool_opened(f"clarification-clear:{discarded}")
        pending = None
        if command.intent is Intent.CLARIFY and command.target == "price":
            pending = questions.price_question(input_text)
        elif command.intent is Intent.CLARIFY and command.target == "move":
            pending = questions.move_question(input_text)
        elif command.intent is Intent.CLARIFY and (command.target or "").startswith("convert:"):
            pending = questions.conversion_question(input_text, (command.target or "")[8:])
        elif command.intent is Intent.SCHEDULE and (draft := questions.reminder_draft(input_text)):
            pending = questions.reminder_question(input_text, draft)
        if pending is not None:
            result = _ask(pending, on_tool_opened)
            if on_outcome is not None:
                on_outcome(True)
            return result.text
    if command.intent is Intent.SCHEDULE:
        result = run_schedule(input_text, confirm_schedule)
        if on_outcome is not None:
            on_outcome(result.success)
        return result.text
    ai_used = False
    ai_error: str | None = None

    if command.intent is Intent.UNKNOWN:
        if file_selection_command(input_text) is not None:
            if on_outcome is not None:
                on_outcome(False)
            return "No file selection is active."
        ai_used = True
        try:
            interpreter = get_interpreter() if stop_requested is None else get_interpreter(stop_requested)
            command = interpreter.interpret(input_text)
        except InterruptedError:
            raise
        except Exception as error:
            logging.getLogger(__name__).debug("AI fallback failed", exc_info=True)
            ai_error = f"{type(error).__name__}: {error}"

    if ai_used and command.intent in {Intent.CLARIFY, Intent.ADD_EVENT, Intent.ANSWER_EVENT}:
        command = Command(Intent.UNKNOWN)
    registry = _command_registry(on_file_opened, on_tool_opened, allow_direct_calendar=allow_direct_calendar and not ai_used)
    result = registry.dispatch(
        ActionRequest(command=command, input_text=input_text, source=source, stop_requested=stop_requested),
    )

    if result.log:
        capability = registry.capability(command.intent)
        log_command(
            input_text=input_text,
            intent=command.intent.name,
            target=command.target,
            success=result.success,
            duration_ms=_ms_since(start_time),
            error=result.error_code,
            source=source,
            ai_used=ai_used,
            ai_error=ai_error,
            log_input=capability is not None and capability.log_input,
        )
    if on_outcome is not None:
        on_outcome(result.success)
    if on_card is not None and result.card is not None:
        on_card(result.card)
    if on_source is not None and result.citation is not None:
        on_source(result.citation)
    return result.text
