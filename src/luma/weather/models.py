from dataclasses import dataclass
from datetime import date, datetime
from enum import Enum


class WeatherPeriod(Enum):
    """Weather period shared by routing, formatting, actions, and tests."""

    YESTERDAY = "yesterday"
    TODAY = "today"
    TOMORROW = "tomorrow"


@dataclass(frozen=True)
class WeatherDay:
    """Weather values for one day, independent of the provider.

    Temperatures are in Celsius, precipitation probability in percent,
    and condition codes follow WMO conventions.
    """

    date: date
    temperature_min_c: float
    temperature_max_c: float
    weather_code: int
    precipitation_probability: int

@dataclass(frozen=True, slots=True)
class Place:
    """A resolved forecast location and how Luma found it."""

    label: str
    latitude: float
    longitude: float
    # city, region, device, default or coordinates
    kind: str = "city"
    note: str = ""
    # A few words on which point a broad place stands for, such as "forecast for Harrisburg".
    area: str = ""


@dataclass(frozen=True, slots=True)
class Current:
    time: datetime
    temperature_c: float | None
    apparent_c: float | None
    weather_code: int | None
    wind_kmh: float | None


@dataclass(frozen=True, slots=True)
class Day:
    date: date
    weather_code: int | None
    min_c: float | None
    max_c: float | None
    precipitation_probability: int | None
    precipitation_mm: float | None
    wind_max_kmh: float | None
    gusts_max_kmh: float | None


@dataclass(frozen=True, slots=True)
class Hour:
    time: datetime
    temperature_c: float | None
    weather_code: int | None
    precipitation_probability: int | None
    wind_kmh: float | None


@dataclass(frozen=True, slots=True)
class Forecast:
    """Values exactly as the provider returned them, in the destination's local time."""

    place: Place
    timezone: str
    local_now: datetime
    current: Current | None
    days: tuple[Day, ...]
    hours: tuple[Hour, ...] = ()
    # The destination's offset from UTC, when the provider reported it.
    utc_offset_seconds: int | None = None
