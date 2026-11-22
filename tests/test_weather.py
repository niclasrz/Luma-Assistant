"""Tests für den Open-Meteo-Provider.

Kein Test kontaktiert das echte Open-Meteo. Netzwerkzugriffe werden
entweder über ein gepatchtes `_fetch` (für Parsing-Tests) oder über
ein gepatchtes `urllib.request.urlopen` (für HTTP-Fehler) ersetzt.
"""

import urllib.error
from datetime import date
from email.message import Message
from typing import Self

import pytest

from luma.weather.models import WeatherDay
from luma.weather.open_meteo import OpenMeteoProvider
from luma.weather.provider import WeatherError

#Helpers

def _valid_response() -> dict:
    """Eine minimale, gültige Open-Meteo-Antwort mit drei Tagen."""
    return {
        "daily": {
            "time": ["2026-10-01", "2026-10-02", "2026-10-03"],
            "temperature_2m_max": [18.0, 20.0, 19.5],
            "temperature_2m_min": [8.0, 9.5, 7.0],
            "weather_code": [0, 3, 61],
            "precipitation_probability_max": [5, 20, 80],
        }
    }


def _provider_with_response(
    monkeypatch: pytest.MonkeyPatch,
    response: dict,
) -> OpenMeteoProvider:
    """Provider, dessen `_fetch` die gegebene Antwort liefert (kein Netz)."""
    provider = OpenMeteoProvider()
    monkeypatch.setattr(provider, "_fetch", lambda url: response)
    return provider


class _FakeResponse:
    """Minimaler Ersatz für den Rückgabewert von urlopen.

    Wird als Context Manager benutzt (`with urlopen(...) as r`),
    also brauchen wir `__enter__`/`__exit__`.
    """

    def __init__(self, body: bytes) -> None:
        self._body = body

    def read(self) -> bytes:
        return self._body

    def __enter__(self) -> Self:
        return self

    def __exit__(self, *args) -> bool:
        return False


def _patch_urlopen_body(
    monkeypatch: pytest.MonkeyPatch,
    body: bytes,
) -> None:
    """Lässt urlopen eine feste Byte-Antwort liefern."""
    monkeypatch.setattr(
        "urllib.request.urlopen",
        lambda url, timeout: _FakeResponse(body),
    )


def _patch_urlopen_error(
    monkeypatch: pytest.MonkeyPatch,
    error: Exception,
) -> None:
    """Lässt urlopen die gegebene Exception werfen."""
    def fake_urlopen(url, timeout):
        raise error

    monkeypatch.setattr("urllib.request.urlopen", fake_urlopen)


#Erfolgreiche Antwort 

def test_valid_response_returns_three_days(monkeypatch):
    provider = _provider_with_response(monkeypatch, _valid_response())

    days = provider.get_weather(52.52, 13.405)

    assert len(days) == 3


def test_valid_response_maps_values_correctly(monkeypatch):
    provider = _provider_with_response(monkeypatch, _valid_response())

    days = provider.get_weather(52.52, 13.405)

    expected = [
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

    assert days == expected


# --- Request-Aufbau ---

def test_request_contains_expected_parameters(monkeypatch):
    """Stellt sicher, dass die URL alle erwarteten Parameter enthält."""
    provider = OpenMeteoProvider()

    urls: list[str] = []

    def fake_fetch(url: str) -> dict:
        urls.append(url)
        return _valid_response()

    monkeypatch.setattr(provider, "_fetch", fake_fetch)

    provider.get_weather(52.52, 13.405)

    captured_url, = urls
    assert "latitude=52.52" in captured_url
    assert "longitude=13.405" in captured_url
    assert "past_days=1" in captured_url
    assert "forecast_days=2" in captured_url
    assert "timezone=auto" in captured_url
    assert "weather_code" in captured_url
    assert "temperature_2m_max" in captured_url
    assert "temperature_2m_min" in captured_url
    assert "precipitation_probability_max" in captured_url


#Netzwerk- und HTTP-Fehler

def test_network_error_raises_weather_error(monkeypatch):
    _patch_urlopen_error(
        monkeypatch,
        urllib.error.URLError("connection refused"),
    )

    with pytest.raises(WeatherError):
        OpenMeteoProvider().get_weather(52.52, 13.405)


def test_http_error_raises_weather_error(monkeypatch):
    _patch_urlopen_error(
        monkeypatch,
        urllib.error.HTTPError(
            url="https://api.open-meteo.com",
            code=500,
            msg="Server Error",
            hdrs=Message(),
            fp=None,
        ),
    )

    with pytest.raises(WeatherError):
        OpenMeteoProvider().get_weather(52.52, 13.405)


def test_timeout_raises_weather_error(monkeypatch):
    _patch_urlopen_error(
        monkeypatch,
        TimeoutError("timed out"),
    )

    with pytest.raises(WeatherError):
        OpenMeteoProvider().get_weather(52.52, 13.405)


def test_invalid_json_raises_weather_error(monkeypatch):
    _patch_urlopen_body(monkeypatch, b"this is not json")

    with pytest.raises(WeatherError):
        OpenMeteoProvider().get_weather(52.52, 13.405)


def test_json_not_an_object_raises_weather_error(monkeypatch):
    # Gültiges JSON, aber kein Dict (leere Liste).
    _patch_urlopen_body(monkeypatch, b"[]")

    with pytest.raises(WeatherError):
        OpenMeteoProvider().get_weather(52.52, 13.405)


#Strukturfehler in der Antwort

def test_missing_daily_raises_weather_error(monkeypatch):
    provider = _provider_with_response(monkeypatch, {})

    with pytest.raises(WeatherError):
        provider.get_weather(52.52, 13.405)


def test_missing_daily_field_raises_weather_error(monkeypatch):
    response = _valid_response()
    del response["daily"]["weather_code"]

    provider = _provider_with_response(monkeypatch, response)

    with pytest.raises(WeatherError):
        provider.get_weather(52.52, 13.405)


def test_daily_field_not_list_raises_weather_error(monkeypatch):
    response = _valid_response()
    # weather_code ist hier ein String statt einer Liste.
    response["daily"]["weather_code"] = "invalid"

    provider = _provider_with_response(monkeypatch, response)

    with pytest.raises(WeatherError):
        provider.get_weather(52.52, 13.405)


def test_mismatched_array_lengths_raise_weather_error(monkeypatch):
    response = _valid_response()
    # Eine Liste absichtlich auf zwei Elemente kürzen.
    response["daily"]["temperature_2m_max"] = [18.0, 20.0]

    provider = _provider_with_response(monkeypatch, response)

    with pytest.raises(WeatherError):
        provider.get_weather(52.52, 13.405)


def test_only_two_days_raises_weather_error(monkeypatch):
    response = {
        "daily": {
            "time": ["2026-10-01", "2026-10-02"],
            "temperature_2m_max": [18.0, 20.0],
            "temperature_2m_min": [8.0, 9.5],
            "weather_code": [0, 3],
            "precipitation_probability_max": [5, 20],
        }
    }

    provider = _provider_with_response(monkeypatch, response)

    with pytest.raises(WeatherError):
        provider.get_weather(52.52, 13.405)


def test_invalid_date_raises_weather_error(monkeypatch):
    response = _valid_response()
    # Absichtlich kein ISO-Datum -> date.fromisoformat scheitert.
    response["daily"]["time"][0] = "not-a-date"

    provider = _provider_with_response(monkeypatch, response)

    with pytest.raises(WeatherError):
        provider.get_weather(52.52, 13.405)


def test_invalid_latitude_raises_before_fetch(monkeypatch):
    """Bei ungültigem Breitengrad darf gar kein HTTP-Request rausgehen."""
    provider = OpenMeteoProvider()

    def fail_if_called(url):
        raise AssertionError(
            "_fetch must not be called when latitude is invalid"
        )

    monkeypatch.setattr(provider, "_fetch", fail_if_called)

    with pytest.raises(WeatherError):
        provider.get_weather(91.0, 13.405)


def test_invalid_longitude_raises_before_fetch(monkeypatch):
    """Bei ungültigem Längengrad darf gar kein HTTP-Request rausgehen."""
    provider = OpenMeteoProvider()

    def fail_if_called(url):
        raise AssertionError(
            "_fetch must not be called when longitude is invalid"
        )

    monkeypatch.setattr(provider, "_fetch", fail_if_called)

    with pytest.raises(WeatherError):
        provider.get_weather(52.52, 181.0)
