"""Tests für den WeatherService.

Kein Test kontaktiert echte Provider. LocationProvider und
WeatherProvider werden durch minimale Fakes ersetzt, die nur
die Methoden implementieren, die der Service aufruft.
"""

from datetime import date

import pytest

from luma.location.models import Location
from luma.location.provider import LocationError
from luma.weather.models import WeatherDay, WeatherPeriod
from luma.weather.provider import WeatherError
from luma.weather.service import WeatherService


def _three_days() -> list[WeatherDay]:
    return [
        WeatherDay(
            date=date(2026, 10, 1),
            temperature_min_c=8.0,
            temperature_max_c=18.0,
            weather_code=0,
            precipitation_probability=5,
        ),
        WeatherDay(
            date=date(2026, 10, 2),
            temperature_min_c=9.5,
            temperature_max_c=20.0,
            weather_code=3,
            precipitation_probability=20,
        ),
        WeatherDay(
            date=date(2026, 10, 3),
            temperature_min_c=7.0,
            temperature_max_c=19.5,
            weather_code=61,
            precipitation_probability=80,
        ),
    ]


class FakeLocationProvider:
    def __init__(self, location: Location | None = None, error: Exception | None = None):
        self._location = location or Location(latitude=52.52, longitude=13.405)
        self._error = error
        self.calls = 0

    def get_location(self) -> Location:
        self.calls += 1
        if self._error is not None:
            raise self._error
        return self._location


class FakeWeatherProvider:
    def __init__(self, days: list[WeatherDay] | None = None, error: Exception | None = None):
        self._days = days if days is not None else _three_days()
        self._error = error
        self.calls: list[tuple[float, float]] = []

    def get_weather(self, latitude: float, longitude: float) -> list[WeatherDay]:
        self.calls.append((latitude, longitude))
        if self._error is not None:
            raise self._error
        return self._days


@pytest.mark.parametrize(
    ("period", "expected_index"),
    [
        (WeatherPeriod.YESTERDAY, 0),
        (WeatherPeriod.TODAY, 1),
        (WeatherPeriod.TOMORROW, 2),
    ],
)
def test_period_selects_correct_day(period, expected_index):
    days = _three_days()
    weather_provider = FakeWeatherProvider(days=days)
    service = WeatherService(FakeLocationProvider(), weather_provider)

    result = service.get_weather(period)

    assert result is days[expected_index]


def test_location_coordinates_are_forwarded():
    weather_provider = FakeWeatherProvider()
    location_provider = FakeLocationProvider(
        location=Location(latitude=48.14, longitude=11.58)
    )
    service = WeatherService(location_provider, weather_provider)

    service.get_weather(WeatherPeriod.TODAY)

    assert weather_provider.calls == [(48.14, 11.58)]


@pytest.mark.parametrize("num_days", [2, 4])
def test_wrong_number_of_days_raises_weather_error(num_days):
    days = _three_days()[:num_days] if num_days < 3 else _three_days() + [_three_days()[2]]
    weather_provider = FakeWeatherProvider(days=days)
    service = WeatherService(FakeLocationProvider(), weather_provider)

    with pytest.raises(WeatherError):
        service.get_weather(WeatherPeriod.TODAY)


def test_location_error_propagates():
    location_provider = FakeLocationProvider(
        error=LocationError("simulated")
    )
    weather_provider = FakeWeatherProvider()
    service = WeatherService(location_provider, weather_provider)

    with pytest.raises(LocationError):
        service.get_weather(WeatherPeriod.TODAY)

    # Wenn Location fehlschlägt, darf Weather gar nicht erst angefragt werden.
    assert weather_provider.calls == []


def test_weather_error_propagates():
    weather_provider = FakeWeatherProvider(
        error=WeatherError("simulated")
    )
    service = WeatherService(FakeLocationProvider(), weather_provider)

    with pytest.raises(WeatherError):
        service.get_weather(WeatherPeriod.TODAY)