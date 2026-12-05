from typing import Protocol

from luma.location.models import Location


class LocationError(Exception):
    """Raised when permission, location retrieval, or the provider fails.

    `kind` is one of disabled, denied, undetermined, timeout or unavailable, so
    callers can give specific recovery steps.
    """

    def __init__(self, message: str, kind: str = "unavailable") -> None:
        super().__init__(message)
        self.kind = kind


class LocationProvider(Protocol):
    """Interface for retrieving a location without UI or formatting concerns."""

    def get_location(self) -> Location:
        """Return the current location, or raise LocationError on failure."""
        ...