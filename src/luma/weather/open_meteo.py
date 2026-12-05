import time
import urllib.parse
from datetime import UTC, date, datetime, timedelta
from itertools import pairwise
from math import isfinite
from typing import Any
from unicodedata import normalize

from luma.weather.models import (
    Current,
    Day,
    Forecast,
    Hour,
    Place,
    WeatherDay,
)
from luma.weather.provider import WeatherError
from luma.weather.regions import Region, region
from luma.web.network import (
    BlockedAddress,
    FetchError,
    HTTPStatusError,
    Stop,
    fetch_json,
)

_BASE_URL = "https://api.open-meteo.com/v1/forecast"

_DAILY_VARIABLES = (
    "weather_code",
    "temperature_2m_max",
    "temperature_2m_min",
    "precipitation_probability_max",
)

_EXPECTED_DAYS = 3
_GEOCODING_URL = "https://geocoding-api.open-meteo.com/v1/search"
# Open-Meteo forecasts reach 16 days ahead; one past day answers "yesterday".
FORECAST_DAYS = 16
_FULL_DAILY = (*_DAILY_VARIABLES, "precipitation_sum", "wind_speed_10m_max", "wind_gusts_10m_max")
_CURRENT = ("temperature_2m", "apparent_temperature", "weather_code", "wind_speed_10m")
_HOURLY = ("temperature_2m", "weather_code", "precipitation_probability", "wind_speed_10m")
_REGIONS = {"ISL": "island", "ISLS": "islands", "ADM1": "region", "ADM2": "district", "ADM3": "district",
            "RGN": "region", "AREA": "area", "PEN": "peninsula"}
_COUNTRIES = {"PCLI", "PCLD", "PCLF", "PCLS", "PCL"}
_COUNTRY_ALIASES = {"schweiz": "ch", "suisse": "ch", "svizzera": "ch", "deutschland": "de", "osterreich": "at",
                    "usa": "us", "unitedstates": "us", "uk": "gb", "england": "gb", "frankreich": "fr",
                    "italien": "it", "spanien": "es", "indonesien": "id"}
# A clearly larger place is the obvious meaning of a shared name, such as Zurich or Paris.
_DOMINANCE = 10


def _key(value: object) -> str:
    if not isinstance(value, str):
        return ""
    return "".join(char for char in normalize("NFKD", value.casefold()) if char.isalnum())


def _population(item: dict[str, Any]) -> int:
    value = item.get("population")
    return value if isinstance(value, int) and value > 0 else 0


def _optional_float(values: object, index: int) -> float | None:
    if not isinstance(values, list) or not 0 <= index < len(values):
        return None
    value = values[index]
    if value is None or isinstance(value, bool):
        return None
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    return number if isfinite(number) else None


def _optional_int(values: object, index: int) -> int | None:
    number = _optional_float(values, index)
    return round(number) if number is not None else None


class OpenMeteoProvider:
    """Weather provider backed by the Open-Meteo forecast API.

    Documentation: https://open-meteo.com/en/docs
    """

    def __init__(self, timeout: float = 4.0, stop_requested: Stop = None) -> None:
        self._timeout = timeout
        self._stop = stop_requested

    def get_weather(
        self,
        latitude: float,
        longitude: float,
    ) -> list[WeatherDay]:
        """Return the previous, current, and following day's weather."""
        return self._forecast(latitude, longitude)[0]

    def geocode(self, place: str, *, german: bool = False) -> Place:
        """Resolve a named place. Shared names resolve to a clearly dominant place or ask to be narrowed."""
        city, *qualifiers = [part.strip() for part in place.split(",") if part.strip()]
        if (state := region(city, qualifiers)) is not None:
            return self._region(state, german=german)
        wanted = [_COUNTRY_ALIASES.get(_key(part), _key(part)) for part in qualifiers]
        found: dict[object, dict[str, Any]] = {}
        decision: Place | list[dict[str, Any]] = []
        for language in (("de", "en") if german else ("en", "de")):
            query = urllib.parse.urlencode({"name": city, "count": 20, "language": language, "format": "json"})
            raw = self._fetch(f"{_GEOCODING_URL}?{query}")
            entries = raw.get("results", [])
            if not isinstance(entries, list):
                raise WeatherError("Open-Meteo returned an invalid location response.")
            for item in entries:
                if isinstance(item, dict):
                    found.setdefault(item.get("id") or tuple(
                        str(item.get(field)) for field in ("name", "admin1", "country", "latitude", "longitude")), item)
        # Both languages are merged: "Wien" only finds Vienna in German, "Munich" only in English.
        decision = self._choose(city, wanted, list(found.values()))
        if isinstance(decision, Place):
            return decision
        if not decision:
            raise WeatherError(f"No place called {place} was found. Check the spelling or add the country.")
        if any(str(item.get("feature_code")) in _COUNTRIES for item in decision[:1]):
            raise WeatherError(f"{city} is a country. Name a city there, for example “weather in <city>, {city}”.")
        options = "; ".join(self._label(item, detailed=True) for item in decision[:3])
        raise WeatherError(f"Several places are called {city}: {options}. Say which one, for example "
                           f"“weather in {self._label(decision[0], detailed=True)}”.")

    def _region(self, state: Region, *, german: bool) -> Place:
        """A state or province, forecast for its capital because Open-Meteo has no regions."""
        capital = self.geocode(", ".join(filter(None, (state.capital, state.admin1, state.country(german=False)))))
        name = state.name(german=german)
        note = (f"{name} is {state.kind}; this forecast is for {state.capital}, its capital. "
                "Name a town for local detail.")
        return Place(f"{name}, {state.country(german=german)}", capital.latitude, capital.longitude, "region", note,
                     area=f"forecast for {state.capital}")

    def _choose(self, city: str, wanted: list[str], entries: list[dict[str, Any]]) -> Place | list[dict[str, Any]]:
        target = _key(city)
        candidates = []
        for item in entries:
            name = _key(item.get("name"))
            code = str(item.get("feature_code", ""))
            # Drop one-word extensions of the request, such as Zürichberg or Balikpapan, but keep
            # official names that add words, such as Frankfurt am Main.
            spelled = " ".join(str(item.get("name", "")).casefold().split())
            extension = spelled.removeprefix(city.casefold()) if spelled.startswith(city.casefold() + " ") else None
            if name != target and name.startswith(target) and (
                extension is None or any(char.isdigit() or char in "()" for char in extension)
            ):
                # Districts such as "Paris 15 Vaugirard" never stand for the city.
                continue
            # PPLX marks a district of a city, such as "Zürich (Kreis 11)", never the city itself.
            if code == "PPLX" or not (code.startswith("PPL") or code in _REGIONS or code in _COUNTRIES):
                continue
            # Other spellings (Munich for München) count only for towns and cities.
            if name != target and not code.startswith("PPL"):
                continue
            region = {_key(item.get(field)) for field in ("country", "country_code", "admin1", "admin2")}
            if all(part in region for part in wanted):
                candidates.append(item)
        candidates.sort(key=_population, reverse=True)
        if not candidates:
            return []
        top = candidates[0]
        second = _population(candidates[1]) if len(candidates) > 1 else 0
        clear = len(candidates) == 1 or (_population(top) > 0 and _population(top) >= _DOMINANCE * second)
        if not clear or str(top.get("feature_code")) in _COUNTRIES:
            return candidates
        try:
            latitude = round(float(top["latitude"]), 2)
            longitude = round(float(top["longitude"]), 2)
        except (KeyError, TypeError, ValueError) as error:
            raise WeatherError("The selected place has no usable coordinates.") from error
        code = str(top.get("feature_code", ""))
        if code in _REGIONS:
            north = f"{abs(latitude):.2f}° {'N' if latitude >= 0 else 'S'}"
            east = f"{abs(longitude):.2f}° {'E' if longitude >= 0 else 'W'}"
            note = (f"{top.get('name')} is an {_REGIONS[code]}" if _REGIONS[code][0] in "aeiou"
                    else f"{top.get('name')} is a {_REGIONS[code]}")
            note += f"; this forecast is for its central point ({north}, {east}). Name a town for local detail."
            return Place(self._label(top), latitude, longitude, "region", note, area=f"{_REGIONS[code]} centre")
        return Place(self._label(top), latitude, longitude, "city")

    @staticmethod
    def _label(item: dict[str, Any], *, detailed: bool = False) -> str:
        fields = ["name"]
        if detailed or item.get("country_code") in {"US", "CA", "AU", "IN", "BR", "MX"}:
            fields.append("admin1")
        fields.append("country")
        values = [item.get(field) for field in fields]
        return ", ".join(dict.fromkeys(value for value in values if isinstance(value, str) and value))

    def forecast(self, place: Place, *, hourly: bool = False) -> Forecast:
        """Current conditions and up to 16 days in the place's own timezone."""
        if not -90 <= place.latitude <= 90 or not -180 <= place.longitude <= 180:
            raise WeatherError("Invalid forecast coordinates.")
        params: dict[str, object] = {
            "latitude": round(place.latitude, 2), "longitude": round(place.longitude, 2),
            "daily": ",".join(_FULL_DAILY), "current": ",".join(_CURRENT),
            "past_days": 1, "forecast_days": FORECAST_DAYS, "timezone": "auto",
        }
        if hourly:
            params["hourly"] = ",".join(_HOURLY)
        raw = self._fetch(f"{_BASE_URL}?{urllib.parse.urlencode(params)}")
        offset = raw.get("utc_offset_seconds")
        timezone = raw.get("timezone")
        daily = raw.get("daily")
        if not isinstance(offset, int) or not isinstance(timezone, str) or not isinstance(daily, dict):
            raise WeatherError("Open-Meteo returned an incomplete forecast.")
        local_now = (datetime.now(UTC) + timedelta(seconds=offset)).replace(tzinfo=None)
        times = daily.get("time")
        if not isinstance(times, list) or not times:
            raise WeatherError("Open-Meteo returned no forecast days.")
        days = []
        for index, stamp in enumerate(times):
            try:
                day = date.fromisoformat(stamp)
            except (TypeError, ValueError) as error:
                raise WeatherError(f"Invalid date in Open-Meteo response: {stamp!r}") from error
            values = {name: daily.get(name) for name in _FULL_DAILY}
            minimum = _optional_float(values["temperature_2m_min"], index)
            maximum = _optional_float(values["temperature_2m_max"], index)
            probability = _optional_int(values["precipitation_probability_max"], index)
            if minimum is not None and maximum is not None and minimum > maximum or (
                probability is not None and not 0 <= probability <= 100
            ):
                raise WeatherError("Open-Meteo returned invalid forecast values.")
            days.append(Day(
                day, _optional_int(values["weather_code"], index), minimum, maximum, probability,
                _optional_float(values["precipitation_sum"], index),
                _optional_float(values["wind_speed_10m_max"], index),
                _optional_float(values["wind_gusts_10m_max"], index),
            ))
        current = None
        if isinstance(observed := raw.get("current"), dict):
            try:
                observed_at = datetime.fromisoformat(observed["time"])
            except (KeyError, TypeError, ValueError):
                observed_at = None
            if observed_at is not None:
                current = Current(
                    observed_at, _optional_float([observed.get("temperature_2m")], 0),
                    _optional_float([observed.get("apparent_temperature")], 0),
                    _optional_int([observed.get("weather_code")], 0), _optional_float([observed.get("wind_speed_10m")], 0),
                )
        hours = []
        if isinstance(series := raw.get("hourly"), dict) and isinstance(series.get("time"), list):
            for index, stamp in enumerate(series["time"]):
                try:
                    moment = datetime.fromisoformat(stamp)
                except (TypeError, ValueError):
                    continue
                hours.append(Hour(
                    moment, _optional_float(series.get("temperature_2m"), index),
                    _optional_int(series.get("weather_code"), index),
                    _optional_int(series.get("precipitation_probability"), index),
                    _optional_float(series.get("wind_speed_10m"), index),
                ))
        return Forecast(place, timezone, local_now, current, tuple(days), tuple(hours), offset)

    def _forecast(
        self, latitude: float, longitude: float, *, current: bool = False,
    ) -> tuple[list[WeatherDay], object]:
        if not -90 <= latitude <= 90 or not -180 <= longitude <= 180:
            raise WeatherError("Invalid forecast coordinates.")
        params = {
            "latitude": latitude,
            "longitude": longitude,
            "daily": ",".join(_DAILY_VARIABLES),
            "past_days": 1,
            "forecast_days": 2,
            "timezone": "auto",
        }
        if current:
            params["current"] = "temperature_2m,weather_code"
        url = f"{_BASE_URL}?{urllib.parse.urlencode(params)}"
        raw = self._fetch(url)
        days = self._parse_daily(self._extract_daily(raw))
        if any(second.date != first.date + timedelta(days=1) for first, second in pairwise(days)):
            raise WeatherError("Open-Meteo returned non-consecutive forecast dates.")
        return days, raw.get("current")

    def _fetch(self, url: str) -> dict[str, Any]:
        # Forecast and geocoding requests are idempotent, so one transient failure is retried.
        for attempt in (1, 2):
            try:
                data = fetch_json(url, stop=self._stop, timeout=self._timeout, follow=False)
                break
            except BlockedAddress as error:
                raise WeatherError("Open-Meteo resolved to an address Luma does not contact.") from error
            except FetchError as error:
                permanent = isinstance(error, HTTPStatusError) and error.status < 500 and error.status != 429
                if attempt == 2 or permanent or (self._stop is not None and self._stop()):
                    raise WeatherError("Couldn't get weather from Open-Meteo. Weather needs an internet connection; "
                                       "check it and try again.") from error
                time.sleep(0.3)
        if not isinstance(data, dict):
            raise WeatherError("Open-Meteo returned an invalid response.")
        return data

    # Validation
    def _extract_daily(self, raw: dict[str, Any]) -> dict[str, list]:
        """Validate the expected daily forecast arrays."""
        daily = raw.get("daily")

        if not isinstance(daily, dict):
            raise WeatherError("Open-Meteo response missing 'daily'")

        required = ("time", *_DAILY_VARIABLES)

        for key in required:
            if key not in daily:
                raise WeatherError(
                    f"Open-Meteo response missing daily.{key}"
                )

            if not isinstance(daily[key], list):
                raise WeatherError(
                    f"Open-Meteo daily.{key} is not a list"
                )

        lengths = {len(daily[key]) for key in required}

        if len(lengths) != 1:
            raise WeatherError(
                "Open-Meteo daily arrays have mismatched lengths"
            )

        if len(daily["time"]) != _EXPECTED_DAYS:
            raise WeatherError(
                "Open-Meteo did not return exactly three days"
            )

        return daily

    # Parsing

    def _parse_daily(self, daily: dict[str, list]) -> list[WeatherDay]:
        """Build WeatherDay objects from parallel daily arrays."""
        days: list[WeatherDay] = []

        for i, time_str in enumerate(daily["time"]):
            try:
                parsed_date = date.fromisoformat(time_str)
            except (ValueError, TypeError) as exc:
                raise WeatherError(
                    f"Invalid date in Open-Meteo response: {time_str!r}"
                ) from exc

            try:
                days.append(
                    WeatherDay(
                        date=parsed_date,
                        temperature_min_c=float(
                            daily["temperature_2m_min"][i]
                        ),
                        temperature_max_c=float(
                            daily["temperature_2m_max"][i]
                        ),
                        weather_code=int(daily["weather_code"][i]),
                        precipitation_probability=int(
                            daily["precipitation_probability_max"][i]
                        ),
                    )
                )
            except (IndexError, TypeError, ValueError, OverflowError) as exc:
                raise WeatherError(
                    f"Invalid daily value at index {i}"
                ) from exc

        if any(not (
            isfinite(day.temperature_min_c) and isfinite(day.temperature_max_c)
            and day.temperature_min_c <= day.temperature_max_c and 0 <= day.precipitation_probability <= 100
        ) for day in days):
            raise WeatherError("Open-Meteo returned invalid forecast values.")
        return days
