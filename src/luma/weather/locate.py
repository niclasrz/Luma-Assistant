"""Choose where a weather request is about.

Order: the place named in the request, the place of an ongoing weather conversation
for elliptical follow-ups, the device's authorized current location, the default
weather location from Setup, and only then a short request for a place.
"""

from __future__ import annotations

import sys
import threading
import time
from collections.abc import Callable
from dataclasses import dataclass

from PySide6.QtCore import QSettings

from luma.location.models import Location
from luma.location.provider import LocationError
from luma.weather.models import Place
from luma.weather.request import WeatherRequest

DEFAULT_PLACE_KEY = "weather/default_place"
# A follow-up such as "What about Friday?" refers to the last answer only for a short while.
CONVERSATION_SECONDS = 10 * 60
# One location fix serves repeated questions briefly; Luma never tracks location continuously.
DEVICE_FIX_SECONDS = 10 * 60


class LocationNeeded(Exception):
    """No usable location; the message tells the user how to provide one."""


@dataclass(frozen=True)
class _Answer:
    request: WeatherRequest
    place: Place
    at: float


_lock = threading.Lock()
_last: _Answer | None = None
_fix: tuple[Place, float] | None = None


def remember(request: WeatherRequest, place: Place) -> None:
    global _last
    with _lock:
        _last = _Answer(request, place, time.monotonic())


def recent() -> tuple[WeatherRequest, Place] | None:
    with _lock:
        if _last is None or time.monotonic() - _last.at > CONVERSATION_SECONDS:
            return None
        return _last.request, _last.place


def answered_at() -> float | None:
    """When the last weather answer was given, on the monotonic clock."""
    with _lock:
        return _last.at if _last is not None else None


def forget() -> None:
    """Clear the conversation place and the cached device fix."""
    global _last, _fix
    with _lock:
        _last = None
        _fix = None


def device_provider() -> Callable[[], Location]:
    platform: str = sys.platform
    if platform == "darwin":
        from luma.location.macos import MacOSLocationProvider

        return MacOSLocationProvider().get_location
    if platform == "win32":
        from luma.location.windows import WindowsDeviceLocationProvider

        return WindowsDeviceLocationProvider().get_location

    def unsupported() -> Location:
        raise LocationError("Current location is not supported on this system", "unavailable")

    return unsupported


def device_place(locate: Callable[[], Location] | None = None) -> Place:
    global _fix
    with _lock:
        if _fix is not None and time.monotonic() - _fix[1] <= DEVICE_FIX_SECONDS:
            return _fix[0]
    location = (locate or device_provider())()
    # Two decimals (about 1 km) are enough for a forecast and all that leaves the device.
    latitude, longitude = round(location.latitude, 2), round(location.longitude, 2)
    place = Place(location.name or "Your current location", latitude, longitude, "device",
                  f"Approximate position {latitude:.2f}, {longitude:.2f} from {_service_name()}.")
    with _lock:
        _fix = (place, time.monotonic())
    return place


def default_place(settings: QSettings, geocode: Callable[[str], Place]) -> Place | None:
    name = settings.value(DEFAULT_PLACE_KEY, "")
    if isinstance(name, str) and name.strip():
        place = geocode(name.strip())
        return Place(place.label, place.latitude, place.longitude, "default",
                     "Your default weather location from Setup." + (f" {place.note}" if place.note else ""))
    latitude, longitude = settings.value("weather_latitude"), settings.value("weather_longitude")
    if latitude is None or longitude is None:
        return None
    try:
        lat, lon = float(latitude), float(longitude)
    except (TypeError, ValueError):
        return None
    if not (-90 <= lat <= 90 and -180 <= lon <= 180):
        return None
    return Place("Default weather location", round(lat, 2), round(lon, 2), "coordinates",
                 f"Coordinates {lat:.2f}, {lon:.2f} from Setup.")


def resolve(
    request: WeatherRequest,
    geocode: Callable[[str], Place],
    settings: QSettings,
    locate: Callable[[], Location] | None = None,
) -> Place:
    if request.place:
        return geocode(request.place)
    if request.follow_up and not request.here and (previous := recent()) is not None:
        return previous[1]
    try:
        return device_place(locate)
    except LocationError as error:
        failure = error
    if not request.here and (fallback := default_place(settings, geocode)) is not None:
        return fallback
    raise LocationNeeded(_recovery(failure, here=request.here))


def _service_name() -> str:
    return "Location Services" if sys.platform == "darwin" else "the Windows location service" \
        if sys.platform == "win32" else "the system"


def _recovery(error: LocationError, *, here: bool) -> str:
    mac = sys.platform == "darwin"
    reasons = {
        "disabled": ("Location Services are turned off on this Mac. Turn them on in System Settings › "
                     "Privacy & Security › Location Services." if mac else
                     "Location is turned off in Windows. Turn it on in Settings › Privacy & security › Location."),
        "denied": ("Luma Assistant isn't allowed to use your location. Allow it in System Settings › "
                   "Privacy & Security › Location Services." if mac else
                   "Windows doesn't let desktop apps use your location. Turn on “Let desktop apps access your "
                   "location” in Settings › Privacy & security › Location."),
        "undetermined": "Location access wasn't approved. Choose Allow when Luma asks, then try again.",
        "timeout": "Your current location couldn't be determined right now.",
    }
    reason = reasons.get(error.kind, "Your current location isn't available on this computer.")
    if here:
        return f"{reason} Or name a city, for example “weather in Zürich”."
    return (f"{reason} You can also name a city, for example “weather in Zürich”, or set a default weather "
            "location in Setup and Indexed Folders.")
