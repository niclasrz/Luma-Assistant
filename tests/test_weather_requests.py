"""Regression coverage for natural weather requests, location resolution and presentation."""

import json
import subprocess
from datetime import date, datetime
from unittest.mock import Mock

import pytest

from luma.core import controller
from luma.core.command import Intent
from luma.location.models import Location
from luma.location.provider import LocationError
from luma.nlu.router import route_command
from luma.paths import application_settings
from luma.weather import locate, report
from luma.weather.models import Current, Day, Forecast, Hour, Place
from luma.weather.open_meteo import OpenMeteoProvider
from luma.weather.provider import WeatherError
from luma.weather.request import WeatherRequest, follow_up, parse

TODAY = date(2026, 11, 30)  # a Monday


@pytest.mark.parametrize(("text", "day", "place", "here", "focus"), [
    ("What's the weather?", "today", "", False, "general"),
    ("What's the weather tomorrow?", "tomorrow", "", False, "general"),
    ("What's the weather tomorrow at my location?", "tomorrow", "", True, "general"),
    ("Will it rain tomorrow?", "tomorrow", "", False, "rain"),
    ("What's the weather tomorrow in Bali?", "tomorrow", "Bali", False, "general"),
    ("What's the weather in Zurich?", "today", "Zurich", False, "general"),
    ("Wie wird das Wetter morgen?", "tomorrow", "", False, "general"),
    ("Regnet es morgen bei mir?", "tomorrow", "", True, "rain"),
    ("Wie wird das Wetter morgen in Zürich?", "tomorrow", "Zürich", False, "general"),
    ("Wie ist das Wetter heute morgen?", "today", "", False, "general"),
    ("What's the weather on Friday in Paris?", "friday", "Paris", False, "general"),
    ("Wetter am 3. Dezember in Bern", "2026-12-03", "Bern", False, "general"),
    ("Wetter in Wien am 2.12.", "2026-12-02", "Wien", False, "general"),
    ("weather on December 5", "2026-12-05", "", False, "general"),
    ("Will it rain the day after tomorrow?", "+2", "", False, "rain"),
    ("What's the temperature right now?", "today", "", False, "temperature"),
    ("Will it be windy on Saturday?", "saturday", "", False, "wind"),
    ("Brauche ich morgen einen Regenschirm?", "tomorrow", "", False, "rain"),
    ("Zürich Wetter", "today", "Zürich", False, "general"),
    ("What is the weather like in New York City tomorrow?", "tomorrow", "New York City", False, "general"),
    # Typed quickly or transcribed from speech, without apostrophes.
    ("whats the weather tomorrow", "tomorrow", "", False, "general"),
    ("Whats the weather like tomorrow?", "tomorrow", "", False, "general"),
    ("hows the weather tomorrow", "tomorrow", "", False, "general"),
    ("whats the weather going to be tomorrow", "tomorrow", "", False, "general"),
    ("whats the forecast for tomorrow", "tomorrow", "", False, "general"),
    ("whats tomorrows weather", "tomorrow", "", False, "general"),
    ("What is tomorrow's weather?", "tomorrow", "", False, "general"),
    ("Tomorrow's weather", "tomorrow", "", False, "general"),
    ("todays weather", "today", "", False, "general"),
    ("whats the weather in berlin", "today", "berlin", False, "general"),
    ("whats the weather in pennsylvania tomorrow", "tomorrow", "pennsylvania", False, "general"),
])
def test_weather_questions_parse_deterministically(text, day, place, here, focus):
    request = parse(text, today=TODAY)
    assert request is not None
    assert (request.day, request.place, request.here, request.focus) == (day, place, here, focus)
    assert route_command(text).intent is Intent.WEATHER


@pytest.mark.parametrize("text", [
    "The weather report is in the folder", "Is the soup warm today?", "Weather today and tomorrow?",
    "What am I doing tomorrow?", "weather next week", "weather in the folder", "weather in Zurich and Bern",
    "wetter vorgestern",
])
def test_non_weather_or_unsupported_text_is_not_weather(text):
    assert parse(text, today=TODAY) is None


@pytest.mark.parametrize("text", ["whats weather", "how is weather", "what's the tomorrow weather", "wie wetter"])
def test_question_words_are_never_taken_for_a_place(text):
    request = parse(text, today=TODAY)
    assert request is None or request.place == ""


def test_hourly_requests_are_recognized():
    request = parse("hourly forecast for tomorrow in Tokyo", today=TODAY)
    assert request is not None and request.hourly and request.place == "Tokyo"


@pytest.mark.parametrize(("text", "day", "place", "here"), [
    ("What about Friday?", "friday", "", False),
    ("And tomorrow?", "tomorrow", "", False),
    ("And in Bern?", "", "Bern", False),
    ("Und am Freitag?", "friday", "", False),
    ("Wie sieht es am Freitag aus?", "friday", "", False),
    ("What about at my location?", "", "", True),
    ("And what about Friday?", "friday", "", False),
    ("And how about tomorrow?", "tomorrow", "", False),
    ("And what about in Bern?", "", "Bern", False),
    ("Und wie ist es am Freitag?", "friday", "", False),
    ("Und was ist mit Bern?", "", "Bern", False),
])
def test_follow_ups_reduce_to_a_day_or_place(text, day, place, here):
    request = follow_up(text, today=TODAY)
    assert request is not None and (request.day, request.place, request.here) == (day, place, here)


def test_follow_ups_route_to_weather_only_during_a_weather_conversation():
    assert route_command("What about Friday?").intent is Intent.UNKNOWN
    locate.remember(WeatherRequest(place="Zurich"), Place("Zurich, Switzerland", 47.37, 8.55))
    assert route_command("What about Friday?").intent is Intent.WEATHER
    assert route_command("What about my files?").intent is Intent.UNKNOWN


@pytest.mark.parametrize(("day", "expected"), [
    ("today", date(2026, 11, 30)), ("tomorrow", date(2026, 12, 1)), ("yesterday", date(2026, 11, 29)),
    ("+2", date(2026, 12, 2)), ("friday", date(2026, 12, 4)), ("monday", date(2026, 11, 30)),
    ("next monday", date(2026, 12, 7)), ("2026-12-10", date(2026, 12, 10)),
])
def test_days_resolve_in_the_destination_calendar(day, expected):
    assert WeatherRequest(day=day).resolve_day(TODAY) == expected


# Geocoding


def _geo(name, code="PPL", population=None, country="Switzerland", admin1="", item_id=None, lat=47.0, lon=8.0):
    return {"id": item_id or hash((name, admin1, country, lat)), "name": name, "feature_code": code,
            "population": population, "country": country,
            "country_code": {"United States": "US", "Switzerland": "CH"}.get(country, country[:2].upper()),
            "admin1": admin1, "latitude": lat, "longitude": lon}


def _geocoder(monkeypatch, by_language):
    provider = OpenMeteoProvider()
    urls = []

    def fetch(url):
        urls.append(url)
        language = "de" if "language=de" in url else "en"
        return {"results": by_language.get(language, [])}

    monkeypatch.setattr(provider, "_fetch", fetch)
    return provider, urls


def test_a_clearly_larger_place_wins_a_shared_name(monkeypatch):
    provider, urls = _geocoder(monkeypatch, {"en": [
        _geo("Zurich", "PPLA", 415367, item_id=1, lat=47.37, lon=8.55),
        _geo("Zurich", population=145, country="Netherlands", item_id=2),
        _geo("Zurich", country="United States", admin1="Kansas", item_id=3),
        _geo("Zürichberg", "MT", item_id=4),
    ]})
    place = provider.geocode("Zurich")
    assert (place.label, place.latitude, place.longitude, place.kind) == ("Zurich, Switzerland", 47.37, 8.55, "city")
    assert len(urls) == 2


def test_comparable_places_ask_which_one(monkeypatch):
    provider, _ = _geocoder(monkeypatch, {"en": [
        _geo("Springfield", "PPLA2", 170188, "United States", "Missouri", 1),
        _geo("Springfield", "PPLA", 114394, "United States", "Illinois", 2),
    ]})
    with pytest.raises(WeatherError, match="Several places are called Springfield.*Missouri.*Illinois"):
        provider.geocode("Springfield")
    assert provider.geocode("Springfield, Illinois").label == "Springfield, Illinois, United States"


def test_german_names_districts_and_prefix_expansions(monkeypatch):
    provider, _ = _geocoder(monkeypatch, {
        "en": [_geo("Wien", country="United States", item_id=1), _geo("Wiene", population=520, item_id=2)],
        "de": [_geo("Wien", "PPLC", 1691468, "Österreich", item_id=3, lat=48.21, lon=16.37),
               _geo("Wien (Innere Stadt)", "PPLX", 16000, "Österreich", item_id=4)],
    })
    assert provider.geocode("Wien", german=True).label == "Wien, Österreich"


def test_other_spellings_count_only_for_towns(monkeypatch):
    provider, _ = _geocoder(monkeypatch, {"en": [
        _geo("Munich", "PPLA", 1505005, "Germany", item_id=1),
        _geo("München", country="Germany", item_id=2),
        _geo("Belize", "PCLI", 422924, "Belize", item_id=3),
    ]})
    assert provider.geocode("München").label == "Munich, Germany"


def test_broad_regions_name_their_representative_point(monkeypatch):
    provider, _ = _geocoder(monkeypatch, {"en": [
        _geo("Bāli", population=296973, country="India", admin1="West Bengal", item_id=1),
        _geo("Bali", "ISL", 4225384, "Indonesia", "Bali", 2, -8.33333, 115.0),
    ]})
    place = provider.geocode("Bali")
    assert place.kind == "region" and place.label == "Bali, Indonesia"
    assert "island" in place.note and "8.33° S, 115.00° E" in place.note


def test_states_and_provinces_resolve_to_their_capital(monkeypatch):
    # Open-Meteo has no states or provinces, only towns that share their names.
    provider, urls = _geocoder(monkeypatch, {"en": [
        _geo("Harrisburg", "PPLA", 50099, "United States", "Pennsylvania", 1, 40.27, -76.88),
        _geo("Harrisburg", "PPL", 9000, "United States", "Illinois", 2),
        _geo("Pennsylvania Avenue SE", population=5151, country="United States", admin1="District of Columbia",
             item_id=3),
    ]})
    place = provider.geocode("pennsylvania")
    assert (place.label, place.latitude, place.longitude, place.kind) == (
        "Pennsylvania, United States", 40.27, -76.88, "region")
    assert place.note == ("Pennsylvania is a US state; this forecast is for Harrisburg, its capital. "
                          "Name a town for local detail.")
    assert all("Harrisburg" in url for url in urls)


def test_german_state_names_and_qualifiers(monkeypatch):
    provider, _ = _geocoder(monkeypatch, {"en": [_geo("Munich", "PPLA", 1505005, "Germany", item_id=1)]})
    place = provider.geocode("Bayern", german=True)
    assert place.label == "Bayern, Deutschland" and "Munich" in place.note
    assert provider.geocode("Bavaria, Germany").label == "Bavaria, Germany"
    # A qualifier for another country means a town of that name, not the state.
    with pytest.raises(WeatherError, match="No place called Bavaria, Italy"):
        provider.geocode("Bavaria, Italy")


@pytest.mark.parametrize("name", ["New York", "Washington", "Georgia", "Victoria", "Quebec", "Berlin"])
def test_names_shared_with_a_major_city_or_country_are_not_states(name):
    from luma.weather.regions import region

    assert region(name) is None


def test_countries_and_unknown_places_are_explained(monkeypatch):
    provider, _ = _geocoder(monkeypatch, {"en": [_geo("Switzerland", "PCLI", 8_000_000, item_id=1)]})
    with pytest.raises(WeatherError, match="is a country"):
        provider.geocode("Switzerland")
    with pytest.raises(WeatherError, match="No place called Atlantis"):
        provider.geocode("Atlantis")


def test_forecast_keeps_missing_values_missing_and_uses_the_destination_timezone(monkeypatch):
    provider = OpenMeteoProvider()
    response = {
        "timezone": "Asia/Makassar", "utc_offset_seconds": 8 * 3600,
        "current": {"time": "2026-12-01T04:30", "temperature_2m": 24.4, "apparent_temperature": None,
                    "weather_code": 3, "wind_speed_10m": 5.0},
        "daily": {"time": ["2026-11-30", "2026-12-01", "2026-12-02"],
                  "weather_code": [61, 3, None], "temperature_2m_max": [30.1, 31.0, 29.0],
                  "temperature_2m_min": [22.0, 23.5, 21.9], "precipitation_probability_max": [90, 20, None],
                  "precipitation_sum": [12.4, 0.0, None], "wind_speed_10m_max": [10.0, 12.0, None],
                  "wind_gusts_10m_max": [20.0, 25.0, None]},
    }
    seen = []
    monkeypatch.setattr(provider, "_fetch", lambda url: (seen.append(url), response)[1])
    forecast = provider.forecast(Place("Bali, Indonesia", -8.33, 115.0, "region"))
    assert forecast.timezone == "Asia/Makassar"
    assert "timezone=auto" in seen[0] and "forecast_days=16" in seen[0] and "hourly" not in seen[0]
    last = forecast.days[-1]
    assert (last.weather_code, last.precipitation_probability, last.precipitation_mm) == (None, None, None)
    assert forecast.current is not None and forecast.current.apparent_c is None


# Presentation


def _forecast(place=None, now=datetime(2026, 11, 30, 14, 5)):
    days = (
        Day(date(2026, 11, 29), 3, 1.0, 6.0, 10, 0.0, 9.0, 20.0),
        Day(date(2026, 11, 30), 61, 2.4, 7.6, 85, 2.2, 14.0, 28.0),
        Day(date(2026, 12, 1), 45, -1.6, 6.2, 0, 0.0, 41.0, 72.0),
        Day(date(2026, 12, 4), 3, 0.2, 1.4, None, None, None, None),
    )
    hours = tuple(Hour(datetime(2026, 12, 1, hour), float(hour), 1, 5, 3.0) for hour in range(24))
    return Forecast(place or Place("Zurich, Switzerland", 47.37, 8.55), "Europe/Zurich", now,
                    Current(datetime(2026, 11, 30, 14, 0), 5.4, 3.3, 3, 4.8), days, hours)


def test_today_is_short_and_shows_values_exactly_as_provided():
    result = report.compose(_forecast(), WeatherRequest())
    assert result.text.splitlines() == [
        "Zurich, Switzerland",
        "Today, Mon 30 Nov: Light rain, 2 to 8 °C",
        "Now 5 °C, overcast · 85% chance of rain, 2.2 mm",
    ]
    assert result.title == "Weather · Zurich, Switzerland"
    assert result.rows == ("☁ 5 °C · overcast", "Mon 30 Nov · ↓ 2°  ↑ 8° · 85% rain · Open-Meteo")


def test_another_day_needs_two_lines_and_names_the_device_place():
    place = Place("Eglisau", 47.58, 8.52, "device", "Approximate position 47.58, 8.52 from Location Services.")
    result = report.compose(_forecast(place), WeatherRequest(day="tomorrow"))
    assert result.text.splitlines() == [
        "Eglisau · your location",
        "Tomorrow, Tue 1 Dec: Fog, −2 to 6 °C",
        "0% chance of rain · wind up to 41 km/h, gusts to 72 km/h",
    ]
    assert result.title == "Weather · Eglisau"


def test_rain_question_leads_with_the_probability_and_mentions_strong_wind():
    result = report.compose(_forecast(), WeatherRequest(day="tomorrow", focus="rain"))
    assert result.text.splitlines() == [
        "Zurich, Switzerland",
        "Rain is unlikely tomorrow (0% chance, 0.0 mm expected).",
        "Tomorrow, Tue 1 Dec: Fog, −2 to 6 °C",
        "Wind up to 41 km/h, gusts to 72 km/h",
    ]


def test_missing_values_are_never_filled_in():
    result = report.compose(_forecast(), WeatherRequest(day="friday"))
    assert result.text.splitlines()[1:] == ["Friday, 4 Dec: Overcast, 0 to 1 °C", "Rain chance not available"]
    rain = report.compose(_forecast(), WeatherRequest(day="friday", focus="rain"))
    assert "No precipitation forecast is available on Friday." in rain.text
    assert "Fri 4 Dec · ↓ 0°  ↑ 1°" in result.rows[0]


def test_a_destination_in_another_time_zone_says_whose_clock_is_shown(monkeypatch):
    forecast = _forecast()
    monkeypatch.setattr(report, "_elsewhere", lambda offset: True)
    assert report.compose(forecast, WeatherRequest()).text.splitlines()[-1] == "Times in Europe/Zurich"
    # A day without current values or hours has no times to explain.
    assert "Times in" not in report.compose(forecast, WeatherRequest(day="tomorrow")).text


def test_hourly_and_out_of_range_days():
    hourly = report.compose(_forecast(), WeatherRequest(day="tomorrow", hourly=True))
    assert "06:00 · 6 °C · mainly clear · 5% precipitation" in hourly.text
    with pytest.raises(WeatherError, match="covers Mon 30 Nov to Fri 4 Dec; Sun 20 Dec is not available yet"):
        report.compose(_forecast(), WeatherRequest(day="2026-12-20"))
    with pytest.raises(WeatherError, match="yesterday only"):
        report.compose(_forecast(), WeatherRequest(day="2026-11-20"))


@pytest.mark.parametrize(("place", "first", "title"), [
    (Place("Your current location", 46.95, 7.45, "device", "Approximate."), "Your location", "Your location"),
    (Place("Eglisau", 47.58, 8.52, "device"), "Eglisau · your location", "Eglisau"),
    (Place("Luzern, Schweiz", 47.05, 8.31, "default"), "Luzern, Schweiz · your default location", "Luzern, Schweiz"),
    (Place("Bali, Indonesia", -8.33, 115.0, "region", area="island centre"), "Bali, Indonesia · island centre",
     "Bali, Indonesia"),
    (Place("Pennsylvania, United States", 40.27, -76.88, "region", area="forecast for Harrisburg"),
     "Pennsylvania, United States · forecast for Harrisburg", "Pennsylvania, United States"),
])
def test_the_first_line_says_which_place_is_shown(place, first, title):
    result = report.compose(_forecast(place), WeatherRequest())
    assert result.text.splitlines()[0] == first and result.title == f"Weather · {title}"


# Location resolution


@pytest.fixture
def geocode():
    return Mock(side_effect=lambda name: Place(f"{name}, Resolved", 1.0, 2.0))


BERN = Location(46.95, 7.45)


def _device(location=BERN, error=None):
    def locate_now():
        if error is not None:
            raise error
        return location
    return Mock(side_effect=locate_now)


def test_explicit_place_comes_first(geocode):
    device = _device()
    place = locate.resolve(WeatherRequest(place="Zurich"), geocode, application_settings(), device)
    assert place.label == "Zurich, Resolved"
    device.assert_not_called()


def test_follow_ups_reuse_the_conversation_place_but_my_location_does_not(geocode):
    locate.remember(WeatherRequest(place="Zurich"), Place("Zurich, Switzerland", 47.37, 8.55))
    device = _device()
    follow = WeatherRequest(day="friday", follow_up=True)
    assert locate.resolve(follow, geocode, application_settings(), device).label == "Zurich, Switzerland"
    device.assert_not_called()
    here = WeatherRequest(day="friday", follow_up=True, here=True)
    assert locate.resolve(here, geocode, application_settings(), device).kind == "device"
    # A complete question without a place asks the device, not the previous city.
    locate.forget()
    locate.remember(WeatherRequest(place="Zurich"), Place("Zurich, Switzerland", 47.37, 8.55))
    assert locate.resolve(WeatherRequest(day="tomorrow"), geocode, application_settings(), _device()).kind == "device"


def test_device_location_is_rounded_and_cached_briefly(geocode):
    device = _device(Location(46.94809, 7.44744))
    first = locate.resolve(WeatherRequest(), geocode, application_settings(), device)
    second = locate.resolve(WeatherRequest(), geocode, application_settings(), device)
    assert (first.latitude, first.longitude) == (46.95, 7.45) and first == second
    assert device.call_count == 1


def test_the_device_location_is_shown_by_its_town_when_the_system_names_it(geocode):
    named = locate.resolve(WeatherRequest(), geocode, application_settings(), _device(Location(47.58, 8.52, "Eglisau")))
    assert (named.label, named.kind) == ("Eglisau", "device")
    locate.forget()
    unnamed = locate.resolve(WeatherRequest(), geocode, application_settings(), _device(Location(47.58, 8.52)))
    assert unnamed.label == "Your current location"


@pytest.mark.parametrize(("kind", "phrase"), [
    ("denied", "isn't allowed to use your location"), ("disabled", "turned off"),
    ("undetermined", "wasn't approved"), ("timeout", "couldn't be determined"), ("unavailable", "isn't available"),
])
def test_unavailable_location_falls_back_to_the_default_or_explains(geocode, kind, phrase, monkeypatch):
    monkeypatch.setattr(locate.sys, "platform", "darwin")
    failing = _device(error=LocationError("simulated", kind))
    with pytest.raises(locate.LocationNeeded, match=phrase) as needed:
        locate.resolve(WeatherRequest(), geocode, application_settings(), failing)
    assert "set a default weather location" in str(needed.value)
    application_settings().setValue(locate.DEFAULT_PLACE_KEY, "Luzern, Schweiz")
    place = locate.resolve(WeatherRequest(), geocode, application_settings(), failing)
    assert place.kind == "default" and place.label == "Luzern, Schweiz, Resolved"
    # "At my location" never silently becomes the default.
    with pytest.raises(locate.LocationNeeded, match=phrase):
        locate.resolve(WeatherRequest(here=True), geocode, application_settings(), failing)


def test_legacy_coordinates_still_work_as_the_default(geocode):
    settings = application_settings()
    settings.setValue("weather_latitude", "47.57")
    settings.setValue("weather_longitude", "8.52")
    place = locate.resolve(WeatherRequest(), geocode, settings, _device(error=LocationError("x", "denied")))
    assert (place.kind, place.latitude, place.longitude) == ("coordinates", 47.57, 8.52)


# End to end through the controller


class FakeProvider:
    def __init__(self, error=None):
        self.error = error
        self.geocoded: list[str] = []
        self.forecasts: list[Place] = []

    def geocode(self, name, *, german=False):
        self.geocoded.append(name)
        return Place(f"{name}, Switzerland", 47.37, 8.55)

    def forecast(self, place, *, hourly=False):
        if self.error is not None:
            raise self.error
        self.forecasts.append(place)
        return _forecast(place)


@pytest.fixture
def weather(monkeypatch):
    provider = FakeProvider()
    monkeypatch.setattr(controller, "OpenMeteoProvider", lambda **options: provider)
    device = _device()
    monkeypatch.setattr(controller, "weather_device_location", lambda: device)
    monkeypatch.setattr(controller, "log_command", lambda **kwargs: None)
    monkeypatch.setattr(controller, "get_interpreter", Mock(side_effect=AssertionError("no model for weather")))
    return provider, device


def test_conversation_without_a_model(weather):
    provider, device = weather
    cards = []
    reply = controller.process_command("What's the weather?", source="voice", on_card=cards.append)
    assert reply.startswith("Your location") and device.call_count == 1
    assert controller.process_command("What's the weather in Zurich?", source="chat").startswith("Zurich, Switzerland")
    friday = controller.process_command("What about Friday?", source="chat")
    assert friday.startswith("Zurich, Switzerland") and "Friday, 4 Dec" in friday
    here = controller.process_command("What's the weather tomorrow at my location?", source="chat")
    assert here.startswith("Your location") and provider.geocoded == ["Zurich"]
    assert cards and cards[0].title == "Weather · Your location"


def test_provider_failures_are_reported_without_invented_values(weather):
    provider, _ = weather
    provider.error = WeatherError("Couldn't get weather from Open-Meteo. Weather needs an internet connection; "
                                  "check it and try again.")
    outcome = []
    reply = controller.process_command("Wie wird das Wetter morgen in Zürich?", source="chat", on_outcome=outcome.append)
    assert reply.startswith("Couldn't get weather from Open-Meteo") and outcome == [False]


def test_network_failure_maps_to_the_connection_message(monkeypatch):
    from luma.web.network import FetchError

    def offline(*args, **kwargs):
        raise FetchError("offline")

    monkeypatch.setattr("luma.weather.open_meteo.fetch_json", offline)
    with pytest.raises(WeatherError, match="needs an internet connection"):
        OpenMeteoProvider().geocode("Zurich")


# Windows location service


def _windows(monkeypatch, tmp_path, stdout=None, error=None):
    from luma.location import windows

    shell = tmp_path / "System32" / "WindowsPowerShell" / "v1.0" / "powershell.exe"
    shell.parent.mkdir(parents=True)
    shell.touch()
    monkeypatch.setenv("SystemRoot", str(tmp_path))

    def run(*args, **kwargs):
        if error is not None:
            raise error
        return subprocess.CompletedProcess(args, 0, stdout=json.dumps(stdout), stderr="")

    monkeypatch.setattr(subprocess, "run", run)
    return windows.WindowsDeviceLocationProvider()


@pytest.mark.parametrize(("reading", "kind"), [
    ({"permission": "Denied", "status": "Disabled"}, "denied"),
    ({"permission": "Granted", "status": "Disabled"}, "disabled"),
    ({"permission": "Granted", "status": "NoData", "latitude": None, "longitude": None}, "timeout"),
])
def test_windows_location_failures_are_classified(monkeypatch, tmp_path, reading, kind):
    with pytest.raises(LocationError) as failure:
        _windows(monkeypatch, tmp_path, reading).get_location()
    assert failure.value.kind == kind


def test_windows_location_reading_and_timeout(monkeypatch, tmp_path):
    reading = {"permission": "Granted", "status": "Ready", "latitude": 47.37, "longitude": 8.55}
    assert _windows(monkeypatch, tmp_path, reading).get_location() == Location(47.37, 8.55)
    with pytest.raises(LocationError) as failure:
        _windows(monkeypatch, tmp_path / "t", error=subprocess.TimeoutExpired("powershell", 25)).get_location()
    assert failure.value.kind == "timeout"


def test_setup_saves_the_default_weather_location(app, tmp_path):
    from luma.gui.setup import SetupDialog

    dialog = SetupDialog(tmp_path / "db")
    dialog.mode.setCurrentIndex(dialog.mode.findData("off"))
    dialog.default_place.setText("  Zürich,   Switzerland ")
    dialog.accept()
    assert application_settings().value(locate.DEFAULT_PLACE_KEY) == "Zürich, Switzerland"
    again = SetupDialog(tmp_path / "db")
    assert again.default_place.text() == "Zürich, Switzerland"
    again.default_place.clear()
    again.accept()
    assert application_settings().value(locate.DEFAULT_PLACE_KEY) is None


def test_one_transient_provider_failure_is_retried(monkeypatch):
    from luma.web.network import BlockedAddress, FetchError

    attempts = []

    def flaky(url, **options):
        attempts.append(url)
        if len(attempts) == 1:
            raise FetchError("Could not connect to the source.")
        return {"results": []}

    monkeypatch.setattr("luma.weather.open_meteo.fetch_json", flaky)
    monkeypatch.setattr("luma.weather.open_meteo.time.sleep", lambda seconds: None)
    assert OpenMeteoProvider()._fetch("https://geocoding-api.open-meteo.com/v1/search?name=x") == {"results": []}
    assert len(attempts) == 2

    def blocked(url, **options):
        attempts.append(url)
        raise BlockedAddress("private")

    attempts.clear()
    monkeypatch.setattr("luma.weather.open_meteo.fetch_json", blocked)
    with pytest.raises(WeatherError, match="does not contact"):
        OpenMeteoProvider()._fetch("https://api.open-meteo.com/v1/forecast")
    assert len(attempts) == 1

    def failing(url, **options):
        attempts.append(url)
        raise FetchError("down")

    attempts.clear()
    monkeypatch.setattr("luma.weather.open_meteo.fetch_json", failing)
    with pytest.raises(WeatherError, match="needs an internet connection"):
        OpenMeteoProvider(stop_requested=lambda: True)._fetch("https://api.open-meteo.com/v1/forecast")
    assert len(attempts) == 1


def test_a_stalled_handshake_moves_on_to_the_next_address(monkeypatch):
    from luma.web import network

    connected = []

    class Socket:
        def __init__(self, address):
            self.address = address

        def close(self):
            pass

    class Context:
        def wrap_socket(self, sock, server_hostname):
            if sock.address == "2001:db8::1":
                raise TimeoutError("The handshake operation timed out")
            connected.append(sock.address)
            return sock

    monkeypatch.setattr(network.socket, "create_connection", lambda pair, timeout: Socket(pair[0]))
    monkeypatch.setattr(network, "_tls", lambda: Context())
    connection = network._PinnedConnection("example.org", ["2001:db8::1", "192.0.2.1"], 443, 1.0)
    connection.connect()
    assert connected == ["192.0.2.1"]


@pytest.mark.parametrize("ask", [
    "What is the weather tomorrow?", "What's the weather today?", "Will it rain tomorrow?",
    "How warm will it be tomorrow?", "What's the weather like outside?", "Wie wird das Wetter morgen?",
    "Regnet es morgen?", "Wie warm wird es morgen?", "whats the weather tomorrow", "hows the weather tomorrow",
    "Tomorrow's weather?",
])
def test_questions_without_a_place_use_the_current_location(weather, ask):
    provider, device = weather
    reply = controller.process_command(ask, source="chat")
    assert reply.startswith("Your location") and device.call_count == 1
    assert provider.geocoded == [] and provider.forecasts[0].kind == "device"


def test_named_places_override_once_and_own_location_resolves_again(weather):
    provider, _ = weather
    settings = application_settings()
    settings.setValue(locate.DEFAULT_PLACE_KEY, "Luzern, Schweiz")
    assert controller.process_command("What is the weather tomorrow?", source="chat").startswith("Your location")
    assert controller.process_command("What is the weather tomorrow in Zurich?", source="chat").startswith("Zurich")
    assert controller.process_command("What is the weather tomorrow in Bali?", source="chat").startswith("Bali")
    friday = controller.process_command("And what about Friday?", source="chat")
    assert friday.startswith("Bali") and "Friday, 4 Dec" in friday
    again = controller.process_command("What is the weather tomorrow?", source="chat")
    assert again.startswith("Your location")
    german = controller.process_command("Wie wird das Wetter morgen in Zürich?", source="chat")
    assert german.startswith("Zürich")
    assert controller.process_command("Regnet es morgen?", source="chat").startswith("Your location")
    # Named places were geocoded only when named, and never replaced the default from Setup.
    assert provider.geocoded == ["Zurich", "Bali", "Zürich"]
    assert settings.value(locate.DEFAULT_PLACE_KEY) == "Luzern, Schweiz"
    assert [place.kind for place in provider.forecasts].count("device") == 3
