from datetime import date

import pytest

from luma.weather.formatter import format_weather
from luma.weather.models import WeatherDay, WeatherPeriod


def _day(
    weather_code: int = 0,
    temperature_min_c: float = 10.0,
    temperature_max_c: float = 20.0,
    precipitation_probability: int = 0,
) -> WeatherDay:
    """Build a sample weather day; tests override only the relevant values."""
    return WeatherDay(
        date=date(2026, 10, 4),
        temperature_min_c=temperature_min_c,
        temperature_max_c=temperature_max_c,
        weather_code=weather_code,
        precipitation_probability=precipitation_probability,
    )


# Complete forecast output for each period 

def test_formats_today_weather():
    day = _day(
        weather_code=45,
        temperature_min_c=10.9,
        temperature_max_c=23.2,
        precipitation_probability=5,
    )

    result = format_weather(day, WeatherPeriod.TODAY)

    assert result == (
        "Today: 11–23 °C, fog, 5% chance of precipitation."
    )


def test_formats_tomorrow_weather():
    day = _day(
        weather_code=3,
        temperature_min_c=8.0,
        temperature_max_c=15.0,
        precipitation_probability=20,
    )

    result = format_weather(day, WeatherPeriod.TOMORROW)

    assert result == (
        "Tomorrow: 8–15 °C, overcast, 20% chance of precipitation."
    )


def test_formats_yesterday_weather():
    day = _day(
        weather_code=61,
        temperature_min_c=5.4,
        temperature_max_c=12.6,
        precipitation_probability=80,
    )

    result = format_weather(day, WeatherPeriod.YESTERDAY)

    assert result == (
        "Yesterday: 5–13 °C, light rain, "
        "80% chance of precipitation."
    )


# WMO code descriptions

def test_known_wmo_code_is_described():
    day = _day(weather_code=95)

    result = format_weather(day, WeatherPeriod.TODAY)

    assert "thunderstorm" in result


def test_unknown_wmo_code_is_not_invented():
    day = _day(weather_code=123)

    result = format_weather(day, WeatherPeriod.TODAY)

    # Keep the unknown code visible rather than guessing a condition.
    assert "unknown weather condition (WMO 123)" in result


# Temperature rounding

@pytest.mark.parametrize(
    ("temp_min", "temp_max", "expected_fragment"),
    [
        (10.4, 20.6, "10–21 °C"),
        (10.5, 20.5, "10–20 °C"),  # banker's rounding
        (11.5, 21.5, "12–22 °C"),
        (0.0, 0.0, "0–0 °C"),
        (-3.2, -1.8, "-3–-2 °C"),
    ],
)
def test_temperatures_are_rounded(temp_min, temp_max, expected_fragment):
    day = _day(temperature_min_c=temp_min, temperature_max_c=temp_max)

    result = format_weather(day, WeatherPeriod.TODAY)

    assert expected_fragment in result