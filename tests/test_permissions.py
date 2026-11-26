import sys
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from luma.audio.permissions import microphone_permission


@pytest.mark.parametrize(("status", "expected"), [(0, None), (1, False), (2, False), (3, True)])
def test_packaged_mac_microphone_permission_requests_only_when_undetermined(monkeypatch, status, expected):
    device = Mock()
    device.authorizationStatusForMediaType_.return_value = status
    framework = SimpleNamespace(
        AVCaptureDevice=device, AVMediaTypeAudio="audio",
        AVAuthorizationStatusNotDetermined=0, AVAuthorizationStatusAuthorized=3,
    )
    monkeypatch.setattr(sys, "platform", "darwin")
    monkeypatch.setattr(sys, "frozen", True, raising=False)
    monkeypatch.setitem(sys.modules, "AVFoundation", framework)
    completed = Mock()
    assert microphone_permission(completed) is expected
    device.authorizationStatusForMediaType_.assert_called_once_with("audio")
    if expected is None:
        device.requestAccessForMediaType_completionHandler_.assert_called_once_with("audio", completed)
    else:
        device.requestAccessForMediaType_completionHandler_.assert_not_called()
    completed.assert_not_called()


@pytest.mark.parametrize(("platform", "frozen"), [("darwin", False), ("win32", True)])
def test_microphone_defers_to_system_for_other_launch_modes(monkeypatch, platform, frozen):
    monkeypatch.setattr(sys, "platform", platform)
    monkeypatch.setattr(sys, "frozen", frozen, raising=False)
    monkeypatch.setitem(sys.modules, "AVFoundation", None)
    assert microphone_permission(Mock()) is True
