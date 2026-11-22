from typing import Protocol

from luma.location.models import Location


class LocationError(Exception):
    """Raised when permission, location retrieval, or the provider fails."""


class LocationProvider(Protocol):
    """Interface for retrieving a location without UI or formatting concerns."""

    def get_location(self) -> Location:
        """Return the current location, or raise LocationError on failure."""
        ...