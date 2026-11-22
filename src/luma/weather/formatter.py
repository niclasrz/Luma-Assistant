from luma.weather.models import WeatherDay, WeatherPeriod

_PERIOD_LABEL: dict[WeatherPeriod, str] = {
    WeatherPeriod.YESTERDAY: "Yesterday",
    WeatherPeriod.TODAY: "Today",
    WeatherPeriod.TOMORROW: "Tomorrow",
}

# Descriptions follow the WMO weather codes returned by Open-Meteo.
# Reference: https://open-meteo.com/en/docs
_WMO_DESCRIPTIONS: dict[int, str] = {
    0: "clear sky",
    1: "mainly clear",
    2: "partly cloudy",
    3: "overcast",
    45: "fog",
    48: "depositing rime fog",
    51: "light drizzle",
    53: "moderate drizzle",
    55: "dense drizzle",
    56: "light freezing drizzle",
    57: "dense freezing drizzle",
    61: "light rain",
    63: "moderate rain",
    65: "heavy rain",
    66: "light freezing rain",
    67: "heavy freezing rain",
    71: "light snowfall",
    73: "moderate snowfall",
    75: "heavy snowfall",
    77: "snow grains",
    80: "light rain showers",
    81: "moderate rain showers",
    82: "heavy rain showers",
    85: "light snow showers",
    86: "heavy snow showers",
    95: "thunderstorm",
    96: "thunderstorm with light hail",
    99: "thunderstorm with heavy hail",
}


def format_weather(day: WeatherDay, period: WeatherPeriod) -> str:
    """Format a weather forecast for display in the Windows application."""
    period_label = _PERIOD_LABEL[period]
    condition = _describe_weather_code(day.weather_code)

    # Whole-degree temperatures are easier to read in a short forecast.
    temperature = (
        f"{round(day.temperature_min_c)}–"
        f"{round(day.temperature_max_c)} °C"
    )

    precipitation = (
        f"{day.precipitation_probability}% chance of precipitation"
    )

    return f"{period_label}: {temperature}, {condition}, {precipitation}."


def _describe_weather_code(code: int) -> str:
    """Describe a WMO condition; retain unknown codes for diagnosis."""
    return _WMO_DESCRIPTIONS.get(
        code,
        f"unknown weather condition (WMO {code})",
    )
