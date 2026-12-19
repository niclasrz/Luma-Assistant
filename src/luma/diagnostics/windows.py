"""Win32 power requests leave the display's idle policy in effect."""

import ctypes
from ctypes import wintypes

from luma.diagnostics.power import PowerError


class _DetailedReason(ctypes.Structure):
    _fields_ = [
        ("module", wintypes.HMODULE), ("identifier", wintypes.ULONG),
        ("count", wintypes.ULONG), ("strings", ctypes.POINTER(wintypes.LPWSTR)),
    ]


class _Reason(ctypes.Union):
    _fields_ = [("detailed", _DetailedReason), ("simple", wintypes.LPWSTR)]


class _Context(ctypes.Structure):
    _fields_ = [("version", wintypes.ULONG), ("flags", wintypes.DWORD), ("reason", _Reason)]


def _bind(dll, name, result, *arguments):
    function = getattr(dll, name)
    function.argtypes, function.restype = arguments, result
    return function


class WindowsLease:
    def __init__(self, handle: int, clear, release, kinds: tuple[int, ...] = (1,)) -> None:
        self.handle: int | None = handle
        self._clear = clear
        self._release = release
        self._kinds = kinds

    def close(self) -> None:
        if self.handle is None:
            return
        for kind in self._kinds:
            self._clear(self.handle, kind)
        if not self._release(self.handle):
            raise PowerError("Windows did not confirm release of the power request.")
        self.handle = None


def request(_seconds: int | None, *, system: bool = True, display: bool = False) -> WindowsLease:
    loader = getattr(ctypes, "WinDLL", None)
    if loader is None:
        raise PowerError("Native Windows power requests are unavailable.")
    try:
        kernel = loader("kernel32", use_last_error=True)
        handle, boolean = wintypes.HANDLE, wintypes.BOOL
        create = _bind(kernel, "PowerCreateRequest", handle, ctypes.POINTER(_Context))
        set_request = _bind(kernel, "PowerSetRequest", boolean, handle, ctypes.c_int)
        clear = _bind(kernel, "PowerClearRequest", boolean, handle, ctypes.c_int)
        release = _bind(kernel, "CloseHandle", boolean, handle)
    except (OSError, AttributeError) as error:
        raise PowerError("Native Windows power requests are unavailable.") from error
    context = _Context(0, 1, _Reason(simple="Luma Keep Awake"))  # Version 0, simple reason string.
    request_handle = create(ctypes.byref(context))
    if not request_handle or request_handle == ctypes.c_void_p(-1).value:
        raise PowerError("Windows did not create the idle-sleep request.")
    kinds = tuple(kind for enabled, kind in ((system, 1), (display, 0)) if enabled)
    acquired = []
    for kind in kinds:
        if not set_request(request_handle, kind):
            WindowsLease(request_handle, clear, release, tuple(acquired)).close()
            raise PowerError("Windows denied the idle-sleep request.")
        acquired.append(kind)
    return WindowsLease(request_handle, clear, release, kinds)



def sleep_display(window: int) -> None:
    loader = getattr(ctypes, "WinDLL", None)
    if loader is None:
        raise PowerError("Windows display control is unavailable.")
    try:
        user = loader("user32", use_last_error=True)
        notify = _bind(user, "DefWindowProcW", wintypes.LPARAM,
                       wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM)
        notify(window, 0x0112, 0xF170, 2)  # WM_SYSCOMMAND, SC_MONITORPOWER, power off.
    except (OSError, AttributeError) as error:
        raise PowerError("Windows display control is unavailable. Keep Awake is active.") from error
