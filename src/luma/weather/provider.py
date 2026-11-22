from typing import Protocol

from luma.weather.models import WeatherDay


class WeatherError(Exception):
    """Raised for network failures, HTTP errors, and invalid weather data."""


class WeatherProvider(Protocol):
    """Interface for retrieving weather data without UI or formatting concerns."""

    def get_weather(
        self,
        latitude: float,
        longitude: float,
    ) -> list[WeatherDay]:
        """Return weather for yesterday, today, and tomorrow.

        Raises:
            WeatherError: when retrieval or validation fails.
        """
        ...
