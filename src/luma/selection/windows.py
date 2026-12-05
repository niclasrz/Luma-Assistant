"""Read a bounded Windows UI Automation TextPattern selection."""

import ctypes
import os
from ctypes import wintypes
from importlib import import_module
from pathlib import PureWindowsPath

from luma.selection import MAX_SELECTION_UNITS, CaptureError, Source, Status

_QUERY_LIMITED_INFORMATION = 0x1000
_TOKEN_QUERY = 0x0008
_TOKEN_ELEVATION = 20


def _function(library, name, result, *arguments):
    function = getattr(library, name)
    function.argtypes = arguments
    function.restype = result
    return function


def create_automation():
    """Load the packaged UIA interfaces, or generate them on Windows source runs."""
    client = import_module("comtypes.client")
    try:
        api = import_module("comtypes.gen.UIAutomationClient")
    except ImportError:
        api = client.GetModule("UIAutomationCore.dll")
    automation = client.CreateObject(api.CUIAutomation8, interface=api.IUIAutomation2)
    automation.ConnectionTimeout = 500
    automation.TransactionTimeout = 500
    return automation, api


def supported_app(path: PureWindowsPath) -> str | None:
    windows = os.environ.get("SystemRoot")
    if windows and path in (PureWindowsPath(windows) / "System32/notepad.exe", PureWindowsPath(windows) / "notepad.exe"):
        return "Notepad"
    for variable in ("ProgramW6432", "ProgramFiles", "ProgramFiles(x86)"):
        root = os.environ.get(variable)
        if not root:
            continue
        try:
            parts = path.relative_to(PureWindowsPath(root)).parts
        except ValueError:
            continue
        relative = tuple(part.casefold() for part in parts)
        if relative in (("microsoft", "edge", "application", "msedge.exe"), ("google", "chrome", "application", "chrome.exe")):
            return "Microsoft Edge" if relative[-1] == "msedge.exe" else "Google Chrome"
        if (len(relative) == 4 and relative[0] == "windowsapps"
                and relative[1].startswith("microsoft.windowsnotepad_")
                and relative[1].endswith("__8wekyb3d8bbwe") and relative[2:] == ("notepad", "notepad.exe")):
            return "Notepad"
    return None


class WindowsSelection:
    def __init__(self) -> None:
        loader = getattr(ctypes, "WinDLL", None)
        if loader is None:
            raise CaptureError(Status.UNSUPPORTED)
        user, kernel, security = (loader(name, use_last_error=True) for name in ("user32", "kernel32", "advapi32"))
        self.foreground = _function(user, "GetForegroundWindow", wintypes.HWND)
        self.window_pid = _function(user, "GetWindowThreadProcessId", wintypes.DWORD, wintypes.HWND, ctypes.POINTER(wintypes.DWORD))
        self.open_process = _function(kernel, "OpenProcess", wintypes.HANDLE, wintypes.DWORD, wintypes.BOOL, wintypes.DWORD)
        self.close_handle = _function(kernel, "CloseHandle", wintypes.BOOL, wintypes.HANDLE)
        self.image_name = _function(
            kernel, "QueryFullProcessImageNameW", wintypes.BOOL,
            wintypes.HANDLE, wintypes.DWORD, wintypes.LPWSTR, ctypes.POINTER(wintypes.DWORD),
        )
        self.open_token = _function(
            security, "OpenProcessToken", wintypes.BOOL,
            wintypes.HANDLE, wintypes.DWORD, ctypes.POINTER(wintypes.HANDLE),
        )
        self.token_information = _function(
            security, "GetTokenInformation", wintypes.BOOL, wintypes.HANDLE, wintypes.DWORD,
            ctypes.c_void_p, wintypes.DWORD, ctypes.POINTER(wintypes.DWORD),
        )

    def _check_integrity(self, process) -> None:
        token = wintypes.HANDLE()
        if not self.open_token(process, _TOKEN_QUERY, ctypes.byref(token)):
            raise CaptureError(Status.PROTECTED)
        try:
            elevated, used = wintypes.DWORD(), wintypes.DWORD()
            if (not self.token_information(
                token, _TOKEN_ELEVATION, ctypes.byref(elevated), ctypes.sizeof(elevated), ctypes.byref(used),
            ) or elevated.value):
                raise CaptureError(Status.PROTECTED)
        finally:
            self.close_handle(token)

    def source(self) -> Source:
        window = self.foreground()
        pid = wintypes.DWORD()
        if not window or not self.window_pid(window, ctypes.byref(pid)) or not pid.value:
            raise CaptureError(Status.STALE)
        process = self.open_process(_QUERY_LIMITED_INFORMATION, False, pid.value)
        if not process:
            raise CaptureError(Status.PROTECTED)
        try:
            self._check_integrity(process)
            limit = wintypes.DWORD(32768)
            path = ctypes.create_unicode_buffer(limit.value)
            if not self.image_name(process, 0, path, ctypes.byref(limit)):
                raise CaptureError(Status.UNSUPPORTED)
        finally:
            self.close_handle(process)
        name = supported_app(PureWindowsPath(path.value))
        if name is None:
            raise CaptureError(Status.UNSUPPORTED)
        return Source(path.value.casefold(), name, pid.value, int(window))

    def check_permission(self) -> None:
        # Standard UIA has no grant prompt. App approval and the OS integrity boundary still apply.
        pass

    @staticmethod
    def _protected(element, api) -> bool:
        password = element.GetCurrentPropertyValueEx(api.UIA_IsPasswordPropertyId, True)
        return password is not False

    @staticmethod
    def _range(pattern):
        ranges = pattern.GetSelection()
        count = ranges.Length if ranges else 0
        if count == 0:
            raise CaptureError(Status.EMPTY)
        if count != 1:
            raise CaptureError(Status.MULTIPLE)
        return ranges.GetElement(0)

    def _read(self, source: Source, automation, api) -> str:
        element = automation.GetFocusedElement()
        if not element or element.CurrentProcessId != source.pid or self.foreground() != source.window:
            raise CaptureError(Status.STALE)
        if self._protected(element, api):
            raise CaptureError(Status.PROTECTED)
        if element.CurrentControlType not in (api.UIA_EditControlTypeId, api.UIA_DocumentControlTypeId):
            raise CaptureError(Status.UNSUPPORTED)
        raw = element.GetCurrentPattern(api.UIA_TextPatternId)
        if not raw:
            raise CaptureError(Status.UNSUPPORTED)
        pattern = raw.QueryInterface(api.IUIAutomationTextPattern)
        if pattern.SupportedTextSelection == api.SupportedTextSelection_None:
            raise CaptureError(Status.UNSUPPORTED)
        selection = self._range(pattern)
        text = selection.GetText(MAX_SELECTION_UNITS + 1)
        focused = automation.GetFocusedElement()
        if (not focused or self.foreground() != source.window or not automation.CompareElements(element, focused)
                or not selection.Compare(self._range(pattern))):
            raise CaptureError(Status.STALE)
        if self._protected(focused, api):
            raise CaptureError(Status.PROTECTED)
        return text or ""

    def selected_text(self, source: Source) -> str:
        # The shortcut adapter imports comtypes on the GUI thread before this worker starts.
        com = import_module("comtypes")
        try:
            com.CoInitializeEx(com.COINIT_MULTITHREADED)
            try:
                automation, api = create_automation()
                try:
                    return self._read(source, automation, api)
                finally:
                    del automation
            finally:
                com.CoUninitialize()
        except com.COMError as error:
            status = Status.PERMISSION if (error.hresult & 0xFFFFFFFF) == 0x80070005 else Status.UNAVAILABLE
            raise CaptureError(status) from error
