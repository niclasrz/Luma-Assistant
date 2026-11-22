import logging
import sys
import time
from collections.abc import Callable
from pathlib import Path

from luma.actions.calculator import calculate
from luma.actions.files import open_file_error
from luma.ai.service import get_interpreter
from luma.core.command import Intent, file_selection_command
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
from luma.weather.formatter import format_weather
from luma.weather.models import WeatherPeriod
from luma.weather.open_meteo import OpenMeteoProvider
from luma.weather.provider import WeatherError
from luma.weather.service import WeatherService

# The router returns a string period; convert it to a WeatherPeriod here.
_PERIOD_FROM_TARGET: dict[str, WeatherPeriod] = {
    "yesterday": WeatherPeriod.YESTERDAY,
    "today": WeatherPeriod.TODAY,
    "tomorrow": WeatherPeriod.TOMORROW,
}


def _ms_since(start: float) -> float:
    """Return elapsed time in milliseconds."""
    return (time.perf_counter() - start) * 1000


def _parse_period(target: str) -> WeatherPeriod | None:
    """Convert a router target to WeatherPeriod, or None if unrecognized."""
    return _PERIOD_FROM_TARGET.get(target.lower())


def get_weather_service() -> WeatherService:
    """Create the weather service.

    Keeping the factory separate lets tests substitute fake location and
    forecast providers without making external requests.
    """
    if sys.platform == "win32":
        from luma.location.windows import WindowsLocationProvider
        location_provider = WindowsLocationProvider()
    else:
        from luma.location.macos import MacOSLocationProvider
        location_provider = MacOSLocationProvider()
    return WeatherService(
        location_provider=location_provider,
        weather_provider=OpenMeteoProvider(),
    )


def process_command(
    input_text: str | None,
    source: str = "text",
    on_file_opened: Callable[[FileSearch, Path], None] | None = None,
) -> str:
    """Process a command and return its response."""

    if input_text is None or not input_text.strip():
        return "Unknown command."

    start_time = time.perf_counter()

    # Try deterministic command routing first.
    command = route_command(input_text)

    # Track optional language-model fallback usage.
    ai_used = False
    ai_error: str | None = None

    # Try the fallback only when the deterministic router cannot identify a command.
    if command.intent is Intent.UNKNOWN:
        if file_selection_command(input_text) is not None:
            return "No file selection is active."
        ai_used = True

        try:
            command = get_interpreter().interpret(
                input_text
            )

        except Exception as error:
            logging.getLogger(__name__).debug("AI fallback failed", exc_info=True)
            ai_error = (
                f"{type(error).__name__}: {error}"
            )

    # Open a file.
    if command.intent is Intent.OPEN_FILE and command.target:
        db_path = database_path()
        search = search_files(command.target, db_path)
        if search.matches and search.direct is None:
            selection = AmbiguousFiles(search)
            if source == "voice":
                raise selection
            return selection.describe_choices()

        if search.direct is None:
            log_command(
                input_text=input_text,
                intent=command.intent.name,
                target=command.target,
                success=False,
                duration_ms=_ms_since(start_time),
                error="file_not_found",
                source=source,
                ai_used=ai_used,
                ai_error=ai_error,
            )

            return f"File not found: {command.target}"

        file_path = search.direct.path
        open_error = (open_file_error(file_path) if can_open_indexed(file_path, db_path)
                      else f"File is no longer available in the approved index: {file_path}")
        success = open_error is None

        log_command(
            input_text=input_text,
            intent=command.intent.name,
            target=command.target,
            success=success,
            duration_ms=_ms_since(start_time),
            error=None if success else "file_open_failed",
            source=source,
            ai_used=ai_used,
            ai_error=ai_error,
        )

        if open_error is not None:
            return open_error

        if on_file_opened is not None:
            on_file_opened(search, file_path)
        return f"Opened file: {file_path}"

    # Evaluate a calculation.
    if command.intent is Intent.CALCULATE and command.target:
        result = calculate(command.target)

        # If parsing fails, try interpreting the calculation once with the local model.
        if result is None and not ai_used:
            ai_used = True

            try:
                ai_command = get_interpreter().interpret(
                    input_text
                )

                if (
                    ai_command.intent is Intent.CALCULATE
                    and ai_command.target
                ):
                    target = ai_command.target
                    command = ai_command
                    result = calculate(target)

            except Exception as error:
                logging.getLogger(__name__).debug("AI calculation fallback failed", exc_info=True)
                ai_error = (
                    f"{type(error).__name__}: {error}"
                )

        success = result is not None

        log_command(
            input_text=input_text,
            intent=command.intent.name,
            target=command.target,
            success=success,
            duration_ms=_ms_since(start_time),
            error=None if success else "calculation_failed",
            source=source,
            ai_used=ai_used,
            ai_error=ai_error,
        )

        if success:
            return f"Result: {result}"

        return "Calculation failed."

    # Retrieve weather information.
    if command.intent is Intent.WEATHER:
        period = _parse_period(command.target) if command.target else None

        if period is None:
            log_command(
                input_text=input_text,
                intent=command.intent.name,
                target=command.target,
                success=False,
                duration_ms=_ms_since(start_time),
                error="invalid_weather_period",
                source=source,
                ai_used=ai_used,
                ai_error=ai_error,
            )

            return "Unknown weather period."

        try:
            day = get_weather_service().get_weather(period)

        except LocationError:
            log_command(
                input_text=input_text,
                intent=command.intent.name,
                target=command.target,
                success=False,
                duration_ms=_ms_since(start_time),
                error="location_failed",
                source=source,
                ai_used=ai_used,
                ai_error=ai_error,
            )

            return "Location unavailable."

        except WeatherError:
            log_command(
                input_text=input_text,
                intent=command.intent.name,
                target=command.target,
                success=False,
                duration_ms=_ms_since(start_time),
                error="weather_failed",
                source=source,
                ai_used=ai_used,
                ai_error=ai_error,
            )

            return "Weather unavailable."

        response = format_weather(day, period)

        log_command(
            input_text=input_text,
            intent=command.intent.name,
            target=command.target,
            success=True,
            duration_ms=_ms_since(start_time),
            error=None,
            source=source,
            ai_used=ai_used,
            ai_error=ai_error,
        )

        return response

    # Record unrecognized commands.
    log_command(
        input_text=input_text,
        intent=command.intent.name,
        target=command.target,
        success=False,
        duration_ms=_ms_since(start_time),
        error="unknown_command",
        source=source,
        ai_used=ai_used,
        ai_error=ai_error,
    )

    return "Unknown command."
