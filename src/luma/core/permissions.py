"""Interface for checking and explicitly requesting a platform permission."""

from collections.abc import Callable
from enum import Enum, auto
from typing import Protocol


class PermissionStatus(Enum):
    GRANTED = auto()
    DENIED = auto()
    NOT_DETERMINED = auto()


class Permission(Protocol):
    def status(self) -> PermissionStatus:
        """Read the current permission without prompting."""
        ...

    def request(self, completed: Callable[[bool], None]) -> None:
        """Request access and report the decision through the callback."""
        ...


def request_if_needed(permission: Permission, completed: Callable[[bool], None]) -> bool | None:
    """Return current access, or None when an asynchronous request starts."""
    status = permission.status()
    if status is PermissionStatus.NOT_DETERMINED:
        permission.request(completed)
        return None
    return status is PermissionStatus.GRANTED
