"""Public Win32 window operations in per-monitor physical pixels."""

import ctypes
import os
import subprocess
from contextlib import contextmanager
from ctypes import wintypes
from functools import partial
from pathlib import Path, PureWindowsPath
from time import monotonic, sleep

from luma.window_management import App, Display, Rect, Window, WindowError


class _Monitor(ctypes.Structure):
    _fields_ = [
        ("size", wintypes.DWORD), ("bounds", wintypes.RECT), ("work", wintypes.RECT),
        ("flags", wintypes.DWORD), ("name", wintypes.WCHAR * 32),
    ]


def _bind(dll, name, result, *arguments):
    entry = getattr(dll, name)
    entry.argtypes, entry.restype = arguments, result
    return entry


def _rect(value: wintypes.RECT) -> Rect:
    return Rect(value.left, value.top, value.right - value.left, value.bottom - value.top)


class WinWindows:
    def __init__(self) -> None:
        loader = getattr(ctypes, "WinDLL", None)
        callback = getattr(ctypes, "WINFUNCTYPE", None)
        if loader is None or callback is None:
            raise WindowError("Windows window management is unavailable.")
        user = partial(_bind, loader("user32", use_last_error=True))
        kernel = partial(_bind, loader("kernel32", use_last_error=True))
        dwm = partial(_bind, loader("dwmapi", use_last_error=True))
        hwnd, boolean, ptr = wintypes.HWND, wintypes.BOOL, ctypes.c_void_p
        uint, dword = wintypes.UINT, wintypes.DWORD
        self.window_callback = callback(boolean, hwnd, wintypes.LPARAM)
        self.monitor_callback = callback(boolean, wintypes.HMONITOR, wintypes.HDC, wintypes.LPRECT, wintypes.LPARAM)
        self._enum_windows = user("EnumWindows", boolean, self.window_callback, wintypes.LPARAM)
        self._enum_monitors = user("EnumDisplayMonitors", boolean, wintypes.HDC, wintypes.LPRECT,
                                   self.monitor_callback, wintypes.LPARAM)
        self._monitor_info = user("GetMonitorInfoW", boolean, wintypes.HMONITOR, ctypes.POINTER(_Monitor))
        self._visible = user("IsWindowVisible", boolean, hwnd)
        self._iconic = user("IsIconic", boolean, hwnd)
        self._zoomed = user("IsZoomed", boolean, hwnd)
        self._hung = user("IsHungAppWindow", boolean, hwnd)
        self._related = user("GetWindow", hwnd, hwnd, uint)
        self._style = user("GetWindowLongW", wintypes.LONG, hwnd, ctypes.c_int)
        self._foreground = user("GetForegroundWindow", hwnd)
        self._shell = user("GetShellWindow", hwnd)
        self._window_pid = user("GetWindowThreadProcessId", dword, hwnd, ctypes.POINTER(dword))
        self._window_rect = user("GetWindowRect", boolean, hwnd, wintypes.LPRECT)
        self._foreground_set = user("SetForegroundWindow", boolean, hwnd)
        self._monitor_from = user("MonitorFromWindow", wintypes.HMONITOR, hwnd, dword)
        self._position = user("SetWindowPos", boolean, hwnd, hwnd, ctypes.c_int, ctypes.c_int,
                              ctypes.c_int, ctypes.c_int, uint)
        self._dpi = user("SetThreadDpiAwarenessContext", ptr, ptr)
        self._attribute = dwm("DwmGetWindowAttribute", wintypes.LONG, hwnd, dword, ptr, dword)
        self._open = kernel("OpenProcess", wintypes.HANDLE, dword, boolean, dword)
        self._close = kernel("CloseHandle", boolean, wintypes.HANDLE)
        self._image = kernel("QueryFullProcessImageNameW", boolean, wintypes.HANDLE, dword,
                             wintypes.LPWSTR, ctypes.POINTER(dword))
        self._times = kernel("GetProcessTimes", boolean, wintypes.HANDLE,
                              *(ctypes.POINTER(wintypes.FILETIME),) * 4)

    @contextmanager
    def _physical(self):
        previous = self._dpi(ctypes.c_void_p(-4))  # Per-monitor aware V2.
        if not previous:
            raise WindowError("Windows could not provide physical display coordinates.")
        try:
            yield
        finally:
            self._dpi(previous)

    def _paths(self, app: App) -> tuple[Path, ...]:
        roots = tuple(Path(root) for key in ("ProgramW6432", "ProgramFiles", "ProgramFiles(x86)", "LOCALAPPDATA", "SystemRoot")
                      if (root := os.environ.get(key)) and Path(root).is_absolute())
        return tuple(dict.fromkeys(root / relative for relative in app.windows_paths for root in roots))

    def launch(self, app: App) -> None:
        path = next((path for path in self._paths(app) if path.is_file()), None)
        if path is None:
            raise WindowError(f"{app.name} was not found in its standard install locations.")
        try:
            subprocess.Popen([str(path)], executable=str(path), cwd=path.parent, shell=False)
        except OSError as error:
            raise WindowError(f"Windows could not open {app.name}.") from error

    def _identity(self, window: int) -> tuple[int, int, str]:
        pid = wintypes.DWORD()
        if not self._window_pid(window, ctypes.byref(pid)) or pid.value == os.getpid():
            return 0, 0, ""
        process = self._open(0x1000, False, pid.value)
        if not process:
            return 0, 0, ""
        try:
            size = wintypes.DWORD(32768)
            path = ctypes.create_unicode_buffer(size.value)
            created, exited, kernel, user = (wintypes.FILETIME() for _ in range(4))
            if not self._image(process, 0, path, ctypes.byref(size)) or not self._times(
                process, ctypes.byref(created), ctypes.byref(exited), ctypes.byref(kernel), ctypes.byref(user),
            ):
                return 0, 0, ""
            birth = (created.dwHighDateTime << 32) | created.dwLowDateTime
            return pid.value, birth, str(PureWindowsPath(path.value)).casefold()
        finally:
            self._close(process)

    def _boxes(self, window: int) -> tuple[Rect, Rect]:
        outer, frame = wintypes.RECT(), wintypes.RECT()
        if not self._window_rect(window, ctypes.byref(outer)):
            raise WindowError("The selected window no longer exposes its geometry.")
        bounds = _rect(outer)
        visible = _rect(frame) if self._attribute(window, 9, ctypes.byref(frame), ctypes.sizeof(frame)) == 0 else bounds
        if min(visible.width, visible.height) <= 0 or not bounds.contains(visible):
            visible = bounds
        return bounds, visible

    def _monitor(self, handle: int) -> Display | None:
        info = _Monitor()
        info.size = ctypes.sizeof(info)
        if handle and self._monitor_info(handle, ctypes.byref(info)):
            return Display(info.name, _rect(info.bounds), _rect(info.work), bool(info.flags & 1))
        return None

    def displays(self) -> tuple[Display, ...]:
        screens = []

        @self.monitor_callback
        def collect(handle, _context, _bounds, _arg):
            display = self._monitor(handle)
            if display is not None:
                screens.append(display)
            return True

        with self._physical():
            if not self._enum_monitors(None, None, collect, 0):
                raise WindowError("Windows could not enumerate the displays.")
        return tuple(screens)

    def _candidate(self, window: int, app: App, allowed: set[str]) -> Window | None:
        if (window == self._shell() or not self._visible(window) or self._iconic(window) or self._hung(window)
                or self._related(window, 4) or self._style(window, -20) & (0x80 | 0x08000000)
                or self._style(window, -16) & 0x08000000):
            return None
        pid, birth, path = self._identity(window)
        if not pid or (path not in allowed and not self._packaged_notepad(app, path)):
            return None
        cloaked = wintypes.DWORD()
        if self._attribute(window, 14, ctypes.byref(cloaked), ctypes.sizeof(cloaked)) != 0 or cloaked.value:
            return None
        _, visible = self._boxes(window)
        if min(visible.width, visible.height) < 40:
            return None
        monitor = self._monitor(self._monitor_from(window, 0))
        if not monitor:
            return None
        movable = not self._zoomed(window) and not visible.close_to(monitor.bounds)
        return Window(app, pid, (window, birth), visible, window == self._foreground(), movable)

    def _allowed(self, app: App) -> set[str]:
        return {str(PureWindowsPath(path)).casefold() for path in self._paths(app)}

    def _packaged_notepad(self, app: App, path: str) -> bool:
        files = os.environ.get("ProgramW6432") or os.environ.get("ProgramFiles")
        if app.name != "Notepad" or not files:
            return False
        try:
            parts = PureWindowsPath(path).relative_to(PureWindowsPath(files) / "WindowsApps").parts
        except ValueError:
            return False
        return len(parts) == 3 and parts[0].startswith("microsoft.windowsnotepad_") and parts[1:] == ("notepad", "notepad.exe")

    def windows(self, app: App) -> tuple[Window, ...]:
        allowed = self._allowed(app)
        if not allowed:
            return ()
        handles = []

        @self.window_callback
        def collect(window, _arg):
            handles.append(window)
            return True

        with self._physical():
            if not self._enum_windows(collect, 0):
                raise WindowError("Windows could not inspect windows on this desktop.")
            items = []
            for handle in handles:
                try:
                    candidate = self._candidate(handle, app, allowed)
                except WindowError:
                    continue
                if candidate is not None:
                    items.append(candidate)
        return tuple(items)

    def current(self, window: Window) -> Window:
        token = window.token
        if not isinstance(token, tuple) or len(token) != 2:
            raise WindowError("The selected window is no longer available.")
        with self._physical():
            current = self._candidate(token[0], window.app, self._allowed(window.app))
        if current is None or current.pid != window.pid or current.token != token:
            raise WindowError("The selected window is no longer safely available.")
        return current

    def place(self, window: Window, target: Rect) -> None:
        current = self.current(window)
        if not current.movable:
            raise WindowError("Restore the window from fullscreen or maximized mode before moving it.")
        assert isinstance(current.token, tuple)
        handle = current.token[0]
        with self._physical():
            for _attempt in range(2):
                outer, frame = self._boxes(handle)
                left, top = frame.x - outer.x, frame.y - outer.y
                width, height = outer.width - frame.width, outer.height - frame.height
                # No Z-order change, activation or owner change. The async flag
                # prevents waiting on a different application's GUI thread.
                flags = 0x0004 | 0x0010 | 0x0200 | 0x4000
                if not self._position(handle, None, target.x - left, target.y - top,
                                      target.width + width, target.height + height, flags):
                    raise WindowError("Windows denied the requested position or size.")
                deadline = monotonic() + 0.28
                while monotonic() < deadline:
                    if self._boxes(handle)[1].close_to(target):
                        return
                    sleep(0.025)
                self.current(current)

    def focus(self, window: Window) -> None:
        current = self.current(window)
        assert isinstance(current.token, tuple)
        handle = current.token[0]
        if self._foreground() == handle:
            return
        if not self._foreground_set(handle):
            raise WindowError("Windows did not allow Luma to bring that window to the foreground.")
        deadline = monotonic() + 0.33
        while monotonic() < deadline:
            if self._foreground() == handle:
                return
            sleep(0.02)
        raise WindowError("Windows did not confirm the requested focus change.")
