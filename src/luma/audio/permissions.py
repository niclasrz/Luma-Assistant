"""Request packaged macOS microphone access before opening a PortAudio stream."""

import sys
from collections.abc import Callable
from importlib import import_module


def microphone_permission(completed: Callable[[bool], None]) -> bool | None:
    """Return current access, or request it asynchronously and return None."""
    if sys.platform != "darwin" or not getattr(sys, "frozen", False):
        return True

    # PyObjC resolves framework symbols dynamically.
    framework = import_module("AVFoundation")
    device = framework.AVCaptureDevice
    audio = framework.AVMediaTypeAudio
    status = device.authorizationStatusForMediaType_(audio)
    if status == framework.AVAuthorizationStatusNotDetermined:
        device.requestAccessForMediaType_completionHandler_(audio, completed)
        return None
    return status == framework.AVAuthorizationStatusAuthorized
