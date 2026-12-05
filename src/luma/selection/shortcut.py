"""Register exactly one opt-in chord with the operating system."""

import ctypes
import sys
from collections.abc import Callable
from ctypes import wintypes
from importlib import import_module
from typing import Literal, Protocol

from PySide6.QtCore import QAbstractNativeEventFilter, QCoreApplication

KEYS = ("K", "J")
PANEL_KEYS = ("Space", "L")
PANEL_SHORTCUT = "panel/global_shortcut"
Purpose = Literal["selection", "panel"]


class Shortcut(Protocol):
    def close(self) -> None: ...


def register(key: str, activate: Callable[[], None], *, purpose: Purpose = "selection") -> Shortcut:
    if key not in (PANEL_KEYS if purpose == "panel" else KEYS):
        raise ValueError("Unsupported shortcut.")
    virtual_key = 0x20 if key == "Space" else ord(key)
    identifier = (0x0800 if purpose == "panel" else 0x0400) + virtual_key
    platform = sys.platform
    if platform == "win32":
        return _WindowsShortcut(virtual_key, identifier, activate, selection=purpose == "selection")
    if platform == "darwin":
        return _MacShortcut(virtual_key, identifier, activate)
    raise OSError("Global shortcuts are unavailable.")


class _WindowsShortcut(QAbstractNativeEventFilter):
    def __init__(
        self, virtual_key: int, identifier: int, activate: Callable[[], None], *, selection: bool,
    ) -> None:
        super().__init__()
        app = QCoreApplication.instance()
        if app is None:
            raise OSError("The desktop application is unavailable.")
        self.app = app
        self.activate = activate
        self.identifier = identifier
        if selection:
            # The capture worker opens its own MTA after COM has been initialized here.
            import_module("comtypes")
        loader = getattr(ctypes, "WinDLL", None)
        if loader is None:
            raise OSError("Windows shortcut registration is unavailable.")
        user = loader("user32", use_last_error=True)
        bind = user.RegisterHotKey
        bind.argtypes = (wintypes.HWND, ctypes.c_int, wintypes.UINT, wintypes.UINT)
        bind.restype = wintypes.BOOL
        self.unbind = user.UnregisterHotKey
        self.unbind.argtypes = (wintypes.HWND, ctypes.c_int)
        self.unbind.restype = wintypes.BOOL
        if not bind(None, self.identifier, 0x4006, virtual_key):  # MOD_NOREPEAT | MOD_CONTROL | MOD_SHIFT
            raise OSError("The shortcut is unavailable.")
        self.app.installNativeEventFilter(self)

    def nativeEventFilter(self, eventType, message):
        if bytes(eventType) == b"windows_dispatcher_MSG":
            data = wintypes.MSG.from_address(int(message))
            if data.message == 0x0312 and data.wParam == self.identifier:  # WM_HOTKEY
                self.activate()
                return True, 0
        return False, 0

    def close(self) -> None:
        self.app.removeNativeEventFilter(self)
        self.unbind(None, self.identifier)


def _code(value: str) -> int:
    return int.from_bytes(value.encode("ascii"), "big")


class _EventType(ctypes.Structure):
    _fields_ = [("event_class", ctypes.c_uint32), ("kind", ctypes.c_uint32)]


class _HotKeyID(ctypes.Structure):
    _fields_ = [("signature", ctypes.c_uint32), ("identifier", ctypes.c_uint32)]


_Handler = ctypes.CFUNCTYPE(ctypes.c_int32, ctypes.c_void_p, ctypes.c_void_p, ctypes.c_void_p)


class _MacShortcut:
    def __init__(self, virtual_key: int, identifier: int, activate: Callable[[], None]) -> None:
        self.native = ctypes.CDLL("/System/Library/Frameworks/Carbon.framework/Frameworks/HIToolbox.framework/HIToolbox")
        self.activate = activate
        self.held = False
        self.event_handler = ctypes.c_void_p()
        self.hotkey = ctypes.c_void_p()
        self.identifier = _HotKeyID(_code("LUMA"), identifier)
        self.callback = _Handler(self._event)
        ref = ctypes.c_void_p
        number = ctypes.c_uint32
        self.native.GetApplicationEventTarget.argtypes = ()
        self.native.GetApplicationEventTarget.restype = ref
        self.native.InstallEventHandler.argtypes = (ref, _Handler, number, ctypes.POINTER(_EventType), ref, ctypes.POINTER(ref))
        self.native.RemoveEventHandler.argtypes = (ref,)
        self.native.RegisterEventHotKey.argtypes = (number, number, _HotKeyID, ref, number, ctypes.POINTER(ref))
        self.native.UnregisterEventHotKey.argtypes = (ref,)
        self.native.GetEventKind.argtypes = (ref,)
        self.native.GetEventKind.restype = number
        self.native.GetEventParameter.argtypes = (ref, number, number, ref, ctypes.c_size_t, ref, ctypes.POINTER(_HotKeyID))
        target = self.native.GetApplicationEventTarget()
        events = (_EventType * 2)(_EventType(_code("keyb"), 5), _EventType(_code("keyb"), 6))
        if self.native.InstallEventHandler(target, self.callback, len(events), events, None, ctypes.byref(self.event_handler)):
            raise OSError("The system could not install the shortcut.")
        virtual_key = {ord("K"): 40, ord("J"): 38, ord("L"): 37, 0x20: 49}[virtual_key]
        # cmdKey | shiftKey, kEventHotKeyExclusive
        if self.native.RegisterEventHotKey(virtual_key, 0x0300, self.identifier, target, 1, ctypes.byref(self.hotkey)):
            self.close()
            raise OSError("The shortcut is unavailable.")

    def _event(self, _next, event, _context) -> int:
        identifier = _HotKeyID()
        error = self.native.GetEventParameter(
            event, _code("----"), _code("hkid"), None, ctypes.sizeof(identifier), None, ctypes.byref(identifier),
        )
        if error or identifier.signature != self.identifier.signature or identifier.identifier != self.identifier.identifier:
            return -9874  # eventNotHandledErr
        if self.native.GetEventKind(event) == 6:  # kEventHotKeyReleased
            self.held = False
        elif not self.held:
            self.held = True
            self.activate()
        return 0

    def close(self) -> None:
        if self.hotkey.value:
            self.native.UnregisterEventHotKey(self.hotkey)
            self.hotkey = ctypes.c_void_p()
        if self.event_handler.value:
            self.native.RemoveEventHandler(self.event_handler)
            self.event_handler = ctypes.c_void_p()
