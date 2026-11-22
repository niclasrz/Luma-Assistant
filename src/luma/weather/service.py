from luma.location.provider import LocationProvider
from luma.weather.models import WeatherDay, WeatherPeriod
from luma.weather.provider import WeatherError, WeatherProvider

# WeatherProvider returns the previous, current and following day, in that order.
_PERIOD_INDEX: dict[WeatherPeriod, int] = {
    WeatherPeriod.YESTERDAY: 0,
    WeatherPeriod.TODAY: 1,
    WeatherPeriod.TOMORROW: 2,
}

# Reject a provider response with anything other than the required three days.
_EXPECTED_DAYS = 3

# Round coordinates to two decimal places before requesting weather data.
_COORDINATE_PRECISION = 2


class WeatherService:
    """Connect location and weather providers.

    Select the requested day without depending on provider internals or
    formatting text for the user.
    """

    def __init__(
        self,
        location_provider: LocationProvider,
        weather_provider: WeatherProvider,
    ) -> None:
        self._location_provider = location_provider
        self._weather_provider = weather_provider

    def get_weather(self, period: WeatherPeriod) -> WeatherDay:
        """Return the weather for the requested period.

        Raises:
            LocationError: if the location is unavailable.
            WeatherError: if the forecast fails or has the wrong number of days.
        """
        location = self._location_provider.get_location()

        # Two decimal places are sufficient for a local weather request.
        latitude = round(location.latitude, _COORDINATE_PRECISION)
        longitude = round(location.longitude, _COORDINATE_PRECISION)

        days = self._weather_provider.get_weather(
            latitude=latitude,
            longitude=longitude,
        )

        if len(days) != _EXPECTED_DAYS:
            raise WeatherError(
                f"Weather provider returned {len(days)} days, "
                f"expected exactly {_EXPECTED_DAYS}"
            )

        index = _PERIOD_INDEX[period]

        return days[index]