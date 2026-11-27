"""Register exactly one opt-in chord with the operating system."""

import ctypes
import sys
from collections.abc import Callable
from ctypes import wintypes
from importlib import import_module
from typing import Protocol

from PySide6.QtCore import QAbstractNativeEventFilter, QCoreApplication

KEYS = ("K", "J")


class Shortcut(Protocol):
    def close(self) -> None: ...


def register(key: str, activate: Callable[[], None]) -> Shortcut:
    if key not in KEYS:
        raise ValueError("Unsupported selection shortcut.")
    platform = sys.platform
    if platform == "win32":
        return _WindowsShortcut(key, activate)
    if platform == "darwin":
        return _MacShortcut(key, activate)
    raise OSError("Global selection shortcuts are unavailable.")


class _WindowsShortcut(QAbstractNativeEventFilter):
    _ID = 421

    def __init__(self, key: str, activate: Callable[[], None]) -> None:
        super().__init__()
        app = QCoreApplication.instance()
        if app is None:
            raise OSError("The desktop application is unavailable.")
        self.app = app
        self.activate = activate
        # Initialize the COM binding on the GUI thread. The capture worker opens its own MTA.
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
        if not bind(None, self._ID, 0x4006, ord(key)):  # MOD_NOREPEAT | MOD_CONTROL | MOD_SHIFT
            raise OSError("The shortcut is unavailable.")
        self.app.installNativeEventFilter(self)

    def nativeEventFilter(self, eventType, message):
        if bytes(eventType) == b"windows_dispatcher_MSG":
            data = wintypes.MSG.from_address(int(message))
            if data.message == 0x0312 and data.wParam == self._ID:  # WM_HOTKEY
                self.activate()
                return True, 0
        return False, 0

    def close(self) -> None:
        self.app.removeNativeEventFilter(self)
        self.unbind(None, self._ID)


def _code(value: str) -> int:
    return int.from_bytes(value.encode("ascii"), "big")


class _EventType(ctypes.Structure):
    _fields_ = [("event_class", ctypes.c_uint32), ("kind", ctypes.c_uint32)]


class _HotKeyID(ctypes.Structure):
    _fields_ = [("signature", ctypes.c_uint32), ("identifier", ctypes.c_uint32)]


_Handler = ctypes.CFUNCTYPE(ctypes.c_int32, ctypes.c_void_p, ctypes.c_void_p, ctypes.c_void_p)


class _MacShortcut:
    def __init__(self, key: str, activate: Callable[[], None]) -> None:
        self.native = ctypes.CDLL("/System/Library/Frameworks/Carbon.framework/Frameworks/HIToolbox.framework/HIToolbox")
        self.activate = activate
        self.held = False
        self.event_handler = ctypes.c_void_p()
        self.hotkey = ctypes.c_void_p()
        self.identifier = _HotKeyID(_code("LUMA"), 1)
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
            raise OSError("The system could not install the selection shortcut.")
        virtual_key = {"K": 40, "J": 38}[key]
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
