"""Backward-compatible command entry point using typed, allowlisted actions."""

import logging
import sys
import time
from collections.abc import Callable
from pathlib import Path

from luma.actions.files import open_file_error
from luma.actions.math_requests import answer_calculation
from luma.actions.schedules import Confirm, run_schedule
from luma.ai.service import get_interpreter
from luma.core.command import Intent, file_selection_command
from luma.core.execution import ActionRegistry, ActionRequest, ActionResult, Capability
from luma.core.presentation import ResultCard
from luma.knowledge import OPEN_METEO_SOURCE, Citation
from luma.location.provider import LocationError
from luma.nlu.router import route_command
from luma.paths import database_path
from luma.search.matcher import (
    AmbiguousFiles,
    FileSearch,
    can_open_indexed,
    search_files,
)
from luma.services.logger import log_command
from luma.weather.formatter import describe_weather_code, format_weather
from luma.weather.models import WeatherPeriod
from luma.weather.open_meteo import OpenMeteoProvider
from luma.weather.provider import WeatherError
from luma.weather.service import WeatherService

_PERIOD_FROM_TARGET: dict[str, WeatherPeriod] = {
    "yesterday": WeatherPeriod.YESTERDAY,
    "today": WeatherPeriod.TODAY,
    "tomorrow": WeatherPeriod.TOMORROW,
}


def _ms_since(start: float) -> float:
    return (time.perf_counter() - start) * 1000


def _parse_period(target: str) -> WeatherPeriod | None:
    return _PERIOD_FROM_TARGET.get(target.lower())


def get_weather_service() -> WeatherService:
    """Create a weather provider with platform-specific location access."""
    if sys.platform == "win32":
        from luma.location.windows import WindowsLocationProvider
        location_provider = WindowsLocationProvider()
    elif sys.platform == "darwin":
        from luma.location.macos import MacOSLocationProvider
        location_provider = MacOSLocationProvider()
    else:
        raise LocationError("Location is unavailable on this platform.")
    return WeatherService(
        location_provider=location_provider,
        weather_provider=OpenMeteoProvider(),
    )


def _open_indexed_file(
    request: ActionRequest,
    on_file_opened: Callable[[FileSearch, Path], None] | None,
) -> ActionResult:
    target = request.command.target
    if not target:
        return ActionResult("Unknown command.", False, "missing_target")

    db_path = database_path()
    search = search_files(target, db_path)
    if search.matches and search.direct is None:
        selection = AmbiguousFiles(search)
        if request.source == "voice":
            raise selection
        return ActionResult(selection.describe_choices(), False, "ambiguous_file", log=False)

    if search.direct is None:
        return ActionResult(f"File not found: {target}", False, "file_not_found")

    file_path = search.direct.path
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
    return ActionResult(f"Opened file: {file_path}", True)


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
    target, _, place = (request.command.target or "").partition(":")
    period = _parse_period(target)
    if period is None:
        return ActionResult("Unknown weather period.", False, "invalid_weather_period")
    if place:
        return _named_weather(place, period, request)
    if request.source in {"voice", "chat"}:
        return ActionResult(
            "Name a city, for example ‘Weather in Zürich, Switzerland’.", False, "weather_location_required",
        )
    try:
        day = get_weather_service().get_weather(period)
    except LocationError:
        return ActionResult("Location unavailable.", False, "location_failed")
    except WeatherError:
        return ActionResult("Weather unavailable.", False, "weather_failed")
    return ActionResult(format_weather(day, period), True)



def _named_weather(place: str, period: WeatherPeriod, request: ActionRequest) -> ActionResult:
    try:
        forecast = OpenMeteoProvider(stop_requested=request.stop_requested).get_named_forecast(place)
    except WeatherError as error:
        return ActionResult(str(error), False, "weather_failed")
    request.check_cancel()
    index = tuple(WeatherPeriod).index(period)
    day = forecast.days[index]
    temperature = f"↓ {round(day.temperature_min_c)}°  ↑ {round(day.temperature_max_c)}°"
    current = ""
    if period is WeatherPeriod.TODAY:
        if forecast.current_c is None or forecast.current_code is None or forecast.current_time is None:
            current = "Current conditions unavailable"
        else:
            condition = describe_weather_code(forecast.current_code)
            icon = {0: "☀", 1: "☀", 2: "☁", 3: "☁"}.get(forecast.current_code, "")
            time_label = forecast.current_time.strftime("%H:%M")
            current = f"{icon} {round(forecast.current_c)} °C · {condition} · {time_label} local".strip()
    elif period is WeatherPeriod.TOMORROW:
        current = describe_weather_code(day.weather_code).capitalize()
    outlook = f"{day.date:%a %d %b} · {temperature} · {day.precipitation_probability}% precipitation"
    tomorrow = forecast.days[-1]
    next_day = (
        f"Tomorrow · {round(tomorrow.temperature_min_c)}–{round(tomorrow.temperature_max_c)} °C"
        f" · {describe_weather_code(tomorrow.weather_code)}"
        if period is WeatherPeriod.TODAY else ""
    )
    rows = tuple(row for row in (current, outlook, next_day, "Open-Meteo · CC BY 4.0") if row)
    text = "\n".join((forecast.location, format_weather(day, period), *rows))
    parts = forecast.location.split(", ")
    short_location = ", ".join((parts[0], parts[-1])) if len(parts) > 2 else forecast.location
    return ActionResult(
        text, True, card=ResultCard(f"Weather · {short_location}", rows),
        citation=Citation("Weather data by Open-Meteo · CC BY 4.0", OPEN_METEO_SOURCE),
    )

def _open_tool(tool: str, title: str, on_tool_opened: Callable[[str], None] | None) -> ActionResult:
    if on_tool_opened is None:
        return ActionResult(f"Open Luma Assistant on your desktop to use the {title.lower()}.", False, "ui_unavailable")
    on_tool_opened(tool)
    return ActionResult(f"Opened Luma {title}.", True)


def _command_registry(
    on_file_opened: Callable[[FileSearch, Path], None] | None,
    on_tool_opened: Callable[[str], None] | None,
) -> ActionRegistry:
    # A per-call registry keeps GUI callbacks isolated between requests.
    registry = ActionRegistry()
    registry.register(
        Capability(Intent.OPEN_FILE, "Open indexed file"),
        lambda item: _open_indexed_file(item, on_file_opened),
    )
    registry.register(Capability(Intent.CALCULATE, "Calculate"), _calculate)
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
        on_tool_opened(f"screen-{item.command.target}")
        return ActionResult("Choose a screen source or image in Luma.", True, log=False)

    registry.register(Capability(Intent.SCREEN, "Open screen understanding"), screen)

    def selected_summary(_item: ActionRequest) -> ActionResult:
        if on_tool_opened is None:
            return ActionResult("Open the Luma desktop panel to summarize a selection.", False, "ui_unavailable", log=False)
        on_tool_opened("selected-summary")
        return ActionResult("Opened the on-device selection tool.", True, log=False)

    registry.register(Capability(Intent.SELECTED_SUMMARY, "Summarize explicitly selected text"), selected_summary)
    def window(item: ActionRequest) -> ActionResult:
        if on_tool_opened is None:
            return ActionResult("Open Luma's desktop panel to manage windows.", False, "ui_unavailable", log=False)
        on_tool_opened(f"window:{item.command.target}")
        return ActionResult("Checking the requested window action…", True, log=False)

    registry.register(Capability(Intent.WINDOW, "Manage selected windows"), window)

    def diagnostics(item: ActionRequest) -> ActionResult:
        if on_tool_opened is None:
            return ActionResult("Open Luma's desktop panel to use system tools.", False, "ui_unavailable", log=False)
        on_tool_opened(f"diagnostics:{item.command.target}")
        return ActionResult("Running the requested system action…", True, log=False)

    registry.register(Capability(Intent.DIAGNOSTICS, "Measure system activity or request idle-sleep prevention"), diagnostics)
    def maintenance(item: ActionRequest) -> ActionResult:
        if on_tool_opened is None:
            return ActionResult("Open Luma’s desktop panel to review maintenance.", False, "ui_unavailable", log=False)
        on_tool_opened(f"maintenance-{item.command.target}")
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
        return ActionResult(f"Opened the Converter for {output}.{note}", True, log=False)

    registry.register(Capability(Intent.CONVERT, "Prepare a local file conversion"), convert)

    def find_files(item: ActionRequest) -> ActionResult:
        if on_tool_opened is None:
            return ActionResult("Open Luma's desktop panel to search files.", False, "ui_unavailable", log=False)
        query = item.command.target or ""
        on_tool_opened(f"files:{query}")
        return ActionResult(f"Searching approved files for {query}." if query else "Type a file name to search.", True, log=False)

    registry.register(Capability(Intent.SEARCH_FILES, "Search indexed file names"), find_files)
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

    if ai_used and command.intent is Intent.WEATHER and source in {"voice", "chat"}:
        command.target = None
    registry = _command_registry(on_file_opened, on_tool_opened)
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
