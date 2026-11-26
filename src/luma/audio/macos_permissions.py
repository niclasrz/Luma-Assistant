"""Packaged macOS microphone permission through AVFoundation."""

from collections.abc import Callable
from importlib import import_module

from luma.core.permissions import PermissionStatus


class MacOSMicrophonePermission:
    def __init__(self) -> None:
        # PyObjC resolves framework symbols dynamically.
        self._framework = import_module("AVFoundation")
        self._device = self._framework.AVCaptureDevice
        self._audio = self._framework.AVMediaTypeAudio

    def status(self) -> PermissionStatus:
        status = self._device.authorizationStatusForMediaType_(self._audio)
        if status == self._framework.AVAuthorizationStatusNotDetermined:
            return PermissionStatus.NOT_DETERMINED
        if status == self._framework.AVAuthorizationStatusAuthorized:
            return PermissionStatus.GRANTED
        return PermissionStatus.DENIED

    def request(self, completed: Callable[[bool], None]) -> None:
        self._device.requestAccessForMediaType_completionHandler_(self._audio, completed)
