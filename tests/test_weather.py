"""Exercise weather parsing and network errors without calling Open-Meteo."""

from datetime import date
from urllib.parse import parse_qs, urlsplit

import pytest

from luma.weather.models import WeatherDay
from luma.weather.open_meteo import OpenMeteoProvider
from luma.weather.provider import WeatherError
from luma.web import network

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


def _patch_fetch_body(monkeypatch: pytest.MonkeyPatch, body: bytes) -> None:
    def fetch(url, **_options):
        return network.Response(url, "application/json", "utf-8", body)

    monkeypatch.setattr(network, "fetch", fetch)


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

@pytest.mark.parametrize("reason", ["Connection refused", "HTTP error", "Request timed out"])
def test_network_error_raises_weather_error(monkeypatch, reason):
    def fetch(_url, **_options):
        raise network.FetchError(reason)

    monkeypatch.setattr(network, "fetch", fetch)
    with pytest.raises(WeatherError):
        OpenMeteoProvider().get_weather(52.52, 13.405)


def test_invalid_json_raises_weather_error(monkeypatch):
    _patch_fetch_body(monkeypatch, b"this is not json")
    with pytest.raises(WeatherError):
        OpenMeteoProvider().get_weather(52.52, 13.405)


def test_json_not_an_object_raises_weather_error(monkeypatch):
    _patch_fetch_body(monkeypatch, b"[]")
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

def test_named_forecast_sends_only_explicit_city_and_uses_local_timestamp(monkeypatch):
    calls = []

    def stop():
        return False

    def fetch(url, **options):
        url = urlsplit(url)
        calls.append((url.hostname, parse_qs(url.query), options))
        if url.hostname == "geocoding-api.open-meteo.com":
            return {"results": [{"id": 1, "name": "Zürich", "country": "Switzerland", "country_code": "CH",
                                 "feature_code": "PPLA", "latitude": 47.378, "longitude": 8.539}]}
        return {"timezone": "Europe/Zurich", "utc_offset_seconds": 3600,
                "current": {"time": "2026-10-02T14:30", "temperature_2m": 15.4, "weather_code": 1},
                "daily": {**_valid_response()["daily"], "precipitation_sum": [0, 0, 1.5],
                          "wind_speed_10m_max": [5, 6, 7], "wind_gusts_10m_max": [9, 10, 11]}}

    monkeypatch.setattr("luma.weather.open_meteo.fetch_json", fetch)
    provider = OpenMeteoProvider(stop_requested=stop)
    place = provider.geocode("Zürich, Switzerland")
    forecast = provider.forecast(place)
    assert place.label == "Zürich, Switzerland"
    assert forecast.current is not None and forecast.current.temperature_c == 15.4
    assert forecast.current.time.isoformat() == "2026-10-02T14:30:00"
    assert [call[1]["name"] for call in calls[:2]] == [["Zürich"], ["Zürich"]]
    assert calls[2][1]["latitude"] == ["47.38"] and calls[2][1]["longitude"] == ["8.54"]
    assert all(options["stop"] is stop and options["follow"] is False for _, _, options in calls)


def test_named_forecast_reports_ambiguity_without_requesting_forecast(monkeypatch):
    urls = []

    def fetch(url):
        urls.append(url)
        return {"results": [
            {"id": 1, "name": "Springfield", "feature_code": "PPL", "admin1": "Illinois"},
            {"id": 2, "name": "Springfield", "feature_code": "PPL", "admin1": "Missouri"},
        ]}

    provider = OpenMeteoProvider()
    monkeypatch.setattr(provider, "_fetch", fetch)
    with pytest.raises(WeatherError, match="Several places are called Springfield"):
        provider.geocode("Springfield")
    assert len(urls) == 2 and all("geocoding-api" in url for url in urls)
