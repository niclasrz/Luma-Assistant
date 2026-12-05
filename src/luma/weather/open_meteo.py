import urllib.parse
from datetime import date, datetime, timedelta
from itertools import pairwise
from math import isfinite
from typing import Any
from unicodedata import normalize

from luma.weather.models import NamedForecast, WeatherDay
from luma.weather.provider import WeatherError
from luma.web.network import FetchError, Stop, fetch_json

_BASE_URL = "https://api.open-meteo.com/v1/forecast"

_DAILY_VARIABLES = (
    "weather_code",
    "temperature_2m_max",
    "temperature_2m_min",
    "precipitation_probability_max",
)

_EXPECTED_DAYS = 3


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

    def get_named_forecast(self, place: str) -> NamedForecast:
        city, *qualifiers = place.split(", ")
        query = urllib.parse.urlencode({"name": city, "count": 100, "language": "en"})
        raw = self._fetch(f"https://geocoding-api.open-meteo.com/v1/search?{query}")
        entries = raw.get("results", [])
        if not isinstance(entries, list):
            raise WeatherError("Open-Meteo returned an invalid location response.")
        def key(value: object) -> str:
            if not isinstance(value, str):
                return ""
            return "".join(char for char in normalize("NFKD", value.casefold()) if char.isalnum())

        aliases = {"schweiz": "ch", "deutschland": "de", "osterreich": "at"}
        qualifier_keys = [aliases.get(key(part), key(part)) for part in qualifiers]
        matches = []
        for item in entries:
            if not isinstance(item, dict) or key(item.get("name")) != key(city):
                continue
            if not str(item.get("feature_code", "")).startswith("PPL"):
                continue
            region = {key(item.get(field)) for field in ("country", "country_code", "admin1", "admin2")}
            if all(part in region for part in qualifier_keys):
                matches.append(item)
        if not matches:
            raise WeatherError("No matching city. Include the city and, if needed, its region or country.")
        if len(matches) > 1:
            raise WeatherError("Several cities match. Include the region and country to narrow it down.")
        item = matches[0]
        try:
            latitude = round(float(item["latitude"]), 2)
            longitude = round(float(item["longitude"]), 2)
        except (KeyError, TypeError, ValueError) as error:
            raise WeatherError("The selected city has no usable coordinates.") from error
        names = (item.get("name"), item.get("admin1"), item.get("country"))
        label = ", ".join(dict.fromkeys(value for value in names if isinstance(value, str) and value))
        days, current = self._forecast(latitude, longitude, current=True)
        temperature = code = timestamp = None
        if isinstance(current, dict):
            try:
                stamp = datetime.fromisoformat(current["time"])
                degree = float(current["temperature_2m"])
                condition = int(current["weather_code"])
                if not isfinite(degree) or stamp.date() != days[1].date:
                    raise ValueError
                temperature, code, timestamp = degree, condition, stamp
            except (KeyError, TypeError, ValueError, OverflowError):
                pass
        return NamedForecast(label, tuple(days), temperature, code, timestamp)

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
        try:
            data = fetch_json(url, stop=self._stop, timeout=self._timeout, follow=False)
        except FetchError as error:
            raise WeatherError("Open-Meteo could not be reached or returned an invalid response.") from error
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
