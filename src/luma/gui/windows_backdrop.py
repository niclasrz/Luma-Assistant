"""Use the documented Desktop Window Manager backdrop on supported Qt windows."""

from __future__ import annotations

import ctypes
from ctypes import wintypes

from PySide6.QtCore import QOperatingSystemVersion, Qt
from PySide6.QtGui import QGuiApplication
from PySide6.QtWidgets import QWidget

_USE_IMMERSIVE_DARK_MODE = 20
_WINDOW_CORNER_PREFERENCE = 33
_SYSTEM_BACKDROP_TYPE = 38
_ROUND_CORNERS = 2
_BACKDROP_NONE = 1
_BACKDROP_ACRYLIC = 3


def windows_backdrop_flags() -> Qt.WindowType | None:
    if (
        QGuiApplication.platformName() != "windows" or QOperatingSystemVersion.current().microVersion() < 22621
        or not hasattr(Qt.WindowType, "ExpandedClientAreaHint")
    ):
        return None
    # The expanded client area leaves the HWND non-layered so DWM can draw behind Qt's alpha buffer.
    return Qt.WindowType.CustomizeWindowHint | Qt.WindowType.ExpandedClientAreaHint | Qt.WindowType.NoTitleBarBackgroundHint


class WindowsBackdrop:
    backend = "DWM Desktop Acrylic"

    def __init__(self, hwnd: int, setter) -> None:
        self._hwnd = hwnd
        self._setter = setter

    def _set(self, attribute: int, value: int) -> bool:
        data = ctypes.c_int(value)
        return self._setter(self._hwnd, attribute, ctypes.byref(data), ctypes.sizeof(data)) == 0

    @classmethod
    def attach(cls, widget: QWidget, *, dark: bool) -> WindowsBackdrop | None:
        loader = getattr(ctypes, "WinDLL", None)
        if windows_backdrop_flags() is None or loader is None:
            return None
        try:
            setter = loader("dwmapi").DwmSetWindowAttribute
        except (OSError, AttributeError):
            return None
        setter.argtypes = (wintypes.HWND, wintypes.DWORD, ctypes.c_void_p, wintypes.DWORD)
        setter.restype = ctypes.c_long
        backdrop = cls(int(widget.winId()), setter)
        if not backdrop._set(_SYSTEM_BACKDROP_TYPE, _BACKDROP_ACRYLIC):
            return None
        backdrop._set(_WINDOW_CORNER_PREFERENCE, _ROUND_CORNERS)
        backdrop.set_dark(dark)
        return backdrop

    def set_dark(self, dark: bool) -> None:
        self._set(_USE_IMMERSIVE_DARK_MODE, int(dark))

    def detach(self) -> None:
        self._set(_SYSTEM_BACKDROP_TYPE, _BACKDROP_NONE)
