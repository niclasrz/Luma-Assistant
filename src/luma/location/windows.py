"""User-configured coordinates for Windows weather, without IP-based tracking."""

from PySide6.QtCore import QSettings

from luma.location.models import Location
from luma.location.provider import LocationError
from luma.paths import APPLICATION_NAME


class WindowsLocationProvider:
    def __init__(self, settings: QSettings | None = None):
        self.settings = settings if settings is not None else QSettings(APPLICATION_NAME, APPLICATION_NAME)

    def get_location(self) -> Location:
        latitude = self.settings.value("weather_latitude")
        longitude = self.settings.value("weather_longitude")
        if latitude is None or longitude is None:
            raise LocationError("Set weather coordinates under Luma > Setup and Indexed Folders.")
        try:
            lat, lon = float(latitude), float(longitude)
        except (ValueError, TypeError) as error:
            raise LocationError("Invalid weather coordinates.") from error
        if not (-90 <= lat <= 90 and -180 <= lon <= 180):
            raise LocationError("Weather coordinates are outside the valid range.")
        return Location(latitude=lat, longitude=lon)
