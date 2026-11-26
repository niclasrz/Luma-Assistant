"""Request packaged macOS microphone access before opening a PortAudio stream."""

import sys
from collections.abc import Callable

from luma.core.permissions import request_if_needed


def microphone_permission(completed: Callable[[bool], None]) -> bool | None:
    """Return current access, or request it asynchronously and return None."""
    if sys.platform != "darwin" or not getattr(sys, "frozen", False):
        return True

    from luma.audio.macos_permissions import MacOSMicrophonePermission

    return request_if_needed(MacOSMicrophonePermission(), completed)
