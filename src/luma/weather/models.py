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
class NamedForecast:
    location: str
    days: tuple[WeatherDay, ...]
    current_c: float | None
    current_code: int | None
    current_time: datetime | None
