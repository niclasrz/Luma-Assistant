import json
import urllib.error
import urllib.parse
import urllib.request
from datetime import date
from typing import Any

from luma.weather.models import WeatherDay
from luma.weather.provider import WeatherError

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

    def __init__(self, timeout: float = 10.0) -> None:
        self._timeout = timeout

    def get_weather(
        self,
        latitude: float,
        longitude: float,
    ) -> list[WeatherDay]:
        """Return the previous, current, and following day's weather."""
        if not -90 <= latitude <= 90:
            raise WeatherError("Invalid latitude")

        if not -180 <= longitude <= 180:
            raise WeatherError("Invalid longitude")

        params = {
            "latitude": latitude,
            "longitude": longitude,
            "daily": ",".join(_DAILY_VARIABLES),
            "past_days": 1,
            "forecast_days": 2,
            "timezone": "auto",
        }

        url = f"{_BASE_URL}?{urllib.parse.urlencode(params)}"

        raw = self._fetch(url)
        daily = self._extract_daily(raw)

        return self._parse_daily(daily)

    # HTTP

    def _fetch(self, url: str) -> dict[str, Any]:
        """Request a JSON forecast, wrapping network and HTTP errors in WeatherError."""
        try:
            with urllib.request.urlopen(url, timeout=self._timeout) as response:
                body = response.read()
        except urllib.error.HTTPError as exc:
            raise WeatherError(
                f"Open-Meteo HTTP error: {exc.code}"
            ) from exc
        except urllib.error.URLError as exc:
            raise WeatherError(
                f"Open-Meteo network error: {exc.reason}"
            ) from exc
        except TimeoutError as exc:
            raise WeatherError("Open-Meteo request timed out") from exc

        try:
            data = json.loads(body)
        except json.JSONDecodeError as exc:
            raise WeatherError(
                "Open-Meteo returned invalid JSON"
            ) from exc

        # Valid JSON is not necessarily the expected API response object.
        if not isinstance(data, dict):
            raise WeatherError(
                "Open-Meteo returned an invalid response"
            )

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
            except (IndexError, TypeError, ValueError) as exc:
                raise WeatherError(
                    f"Invalid daily value at index {i}"
                ) from exc

        return days