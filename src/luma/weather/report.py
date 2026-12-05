"""Turn a provider forecast into Luma's full answer and its compact result card.

Every value shown comes from the forecast; a missing value is reported as missing.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date, datetime, timedelta

from luma.weather.formatter import describe_weather_code
from luma.weather.models import Day, Forecast, Hour, Place
from luma.weather.provider import WeatherError
from luma.weather.request import WeatherRequest

SOURCE = "Open-Meteo · CC BY 4.0"
_SNOW = frozenset({71, 73, 75, 77, 85, 86})
_ICONS = {0: "☀", 1: "☀", 2: "⛅", 3: "☁", 45: "🌫", 48: "🌫"}
# Wind is mentioned without being asked from a fresh breeze or strong gusts.
_NOTABLE_WIND_KMH = 30
_NOTABLE_GUST_KMH = 50


@dataclass(frozen=True)
class WeatherReport:
    text: str
    title: str
    rows: tuple[str, ...]
    day: date


def short_date(day: date) -> str:
    return f"{day:%a} {day.day} {day:%b}"


def degrees(value: float | None) -> str:
    if value is None:
        return "n/a"
    whole = round(value)
    return f"−{abs(whole)}" if whole < 0 else str(whole)


def compose(forecast: Forecast, request: WeatherRequest) -> WeatherReport:
    """A short answer: where, the day at a glance, then only the details that matter."""
    today = forecast.local_now.date()
    try:
        wanted = request.resolve_day(today)
    except ValueError as error:
        raise WeatherError("That date isn't valid.") from error
    day = next((entry for entry in forecast.days if entry.date == wanted), None)
    if day is None:
        upcoming = [entry.date for entry in forecast.days if entry.date >= today]
        if not upcoming:
            raise WeatherError("Open-Meteo returned no forecast days.")
        if wanted < today:
            raise WeatherError("Past weather is available for yesterday only.")
        raise WeatherError(f"Open-Meteo's forecast for {forecast.place.label} covers {short_date(upcoming[0])} "
                           f"to {short_date(upcoming[-1])}; {short_date(wanted)} is not available yet.")
    label = _day_label(wanted, today)
    condition = describe_weather_code(day.weather_code) if day.weather_code is not None else None
    current = forecast.current if wanted == today else None
    if current is not None and current.temperature_c is None:
        current = None
    lines = [headline(forecast.place)]
    lead = _lead(request, day, label, current)
    if lead is not None:
        lines.append(lead)
    summary = f"{label}, {short_date(wanted)}: " if label in {"Today", "Tomorrow", "Yesterday"} else (
        f"{label}, {wanted.day} {wanted:%b}: ")
    summary += (f"{condition.capitalize()}, " if condition else "")
    summary += (f"{degrees(day.min_c)} to {degrees(day.max_c)} °C" if day.min_c is not None or day.max_c is not None
                else "temperature not available")
    lines.append(summary)
    details = []
    if current is not None and request.focus not in {"temperature", "now"}:
        now_condition = describe_weather_code(current.weather_code) if current.weather_code is not None else ""
        details.append(f"now {degrees(current.temperature_c)} °C" + (f", {now_condition}" if now_condition else ""))
    if request.focus != "rain":
        details.append(_rain_detail(day))
    wind = _wind_line(day)
    if wind and (request.focus == "wind" or _windy(day)):
        details.append(wind)
    if details:
        text = " · ".join(details)
        lines.append(text[0].upper() + text[1:])
    hours = _hours(forecast.hours, wanted, forecast.local_now) if request.hourly else ()
    if request.hourly:
        lines.append("Hourly:" if hours else "Hourly values are not available for that day.")
        lines.extend(_hour_line(hour) for hour in hours)
    if (hours or current is not None) and _elsewhere(forecast.utc_offset_seconds):
        lines.append(f"Times in {forecast.timezone}")

    rows: list[str] = []
    if current is not None:
        icon = _ICONS.get(current.weather_code or -1, "")
        now_condition = describe_weather_code(current.weather_code) if current.weather_code is not None else ""
        rows.append(" · ".join(part for part in (
            f"{icon} {degrees(current.temperature_c)} °C".strip(), now_condition) if part))
    probability = f" · {day.precipitation_probability}% rain" if day.precipitation_probability is not None else ""
    rows.append(f"{short_date(wanted)} · ↓ {degrees(day.min_c)}°  ↑ {degrees(day.max_c)}°{probability}")
    if request.focus == "rain" and lead:
        rows.insert(0, lead)
    elif request.focus == "wind" and wind:
        rows.append(wind.capitalize())
    rows.extend(_hour_line(hour) for hour in hours[:3])
    rows[-1] += " · Open-Meteo"
    return WeatherReport("\n".join(lines), f"Weather · {short_place(forecast.place)}", tuple(rows), wanted)


def headline(place: Place) -> str:
    """Name the place, and say why Luma chose it when the user did not name it."""
    if place.kind == "device":
        return f"{place.label} · your location" if place.label != "Your current location" else "Your location"
    if place.kind == "default":
        return f"{place.label} · your default location"
    if place.area:
        return f"{place.label} · {place.area}"
    return place.label


def short_place(place: Place) -> str:
    if place.kind == "device":
        return place.label if place.label != "Your current location" else "Your location"
    parts = place.label.split(", ")
    return ", ".join((parts[0], parts[-1])) if len(parts) > 2 else place.label


def _elsewhere(offset_seconds: int | None) -> bool:
    """Whether the destination's clock differs from this computer's."""
    local = datetime.now().astimezone().utcoffset()
    return offset_seconds is not None and local is not None and offset_seconds != int(local.total_seconds())


def _rain_detail(day: Day) -> str:
    kind = "snow" if day.weather_code in _SNOW else "rain"
    if day.precipitation_probability is None:
        if day.precipitation_mm is None:
            return f"{kind} chance not available"
        return f"{day.precipitation_mm:.1f} mm of {kind} expected"
    amount = f", {day.precipitation_mm:.1f} mm" if day.precipitation_mm is not None and day.precipitation_mm >= 0.1 else ""
    return f"{day.precipitation_probability}% chance of {kind}{amount}"


def _day_label(wanted: date, today: date) -> str:
    offset = (wanted - today).days
    return {0: "Today", 1: "Tomorrow", -1: "Yesterday"}.get(offset, f"{wanted:%A}")


def _lead(request: WeatherRequest, day: Day, label: str, current) -> str | None:
    when = label.lower() if label in {"Today", "Tomorrow", "Yesterday"} else f"on {label}"
    if request.focus == "rain":
        kind = "Snow" if day.weather_code in _SNOW else "Rain"
        amount = f", {day.precipitation_mm:.1f} mm expected" if day.precipitation_mm is not None else ""
        if day.precipitation_probability is None:
            if day.precipitation_mm is None:
                return f"No precipitation forecast is available {when}."
            return f"{day.precipitation_mm:.1f} mm of precipitation expected {when}; no probability is available."
        chance = day.precipitation_probability
        likelihood = "likely" if chance >= 60 else "possible" if chance >= 30 else "unlikely"
        return f"{kind} is {likelihood} {when} ({chance}% chance{amount})."
    if request.focus in {"temperature", "now"} and current is not None:
        return f"It's {degrees(current.temperature_c)} °C now ({current.time:%H:%M} local time)."
    if request.focus == "temperature":
        return f"{degrees(day.min_c)} to {degrees(day.max_c)} °C {when}."
    return None


def _wind_line(day: Day) -> str:
    if day.wind_max_kmh is None:
        return ""
    gusts = f", gusts to {round(day.gusts_max_kmh)} km/h" if day.gusts_max_kmh is not None else ""
    return f"wind up to {round(day.wind_max_kmh)} km/h{gusts}"


def _windy(day: Day) -> bool:
    return (day.wind_max_kmh or 0) >= _NOTABLE_WIND_KMH or (day.gusts_max_kmh or 0) >= _NOTABLE_GUST_KMH


def _hours(hours: tuple[Hour, ...], wanted: date, local_now: datetime) -> tuple[Hour, ...]:
    if wanted == local_now.date():
        start = local_now.replace(minute=0, second=0, microsecond=0)
        return tuple(hour for hour in hours if start <= hour.time < start + timedelta(hours=12))
    return tuple(hour for hour in hours if hour.time.date() == wanted and hour.time.hour in (6, 9, 12, 15, 18, 21))


def _hour_line(hour: Hour) -> str:
    parts = [f"{hour.time:%H:%M}", f"{degrees(hour.temperature_c)} °C"]
    if hour.weather_code is not None:
        parts.append(describe_weather_code(hour.weather_code))
    if hour.precipitation_probability is not None:
        parts.append(f"{hour.precipitation_probability}% precipitation")
    return " · ".join(parts)
