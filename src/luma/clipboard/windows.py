"""Win32 clipboard snapshots and a listener owned by a visible Luma session."""

import ctypes
from collections.abc import Callable, Collection
from ctypes import wintypes
from pathlib import PureWindowsPath

from PySide6.QtCore import QAbstractNativeEventFilter, QCoreApplication

from luma.clipboard import (
    MAX_IMAGE_BYTES,
    MAX_TEXT_BYTES,
    ClipboardError,
    Item,
    excluded_app,
    text_item,
)

_MANAGERS = frozenset({"1password.exe", "bitwarden.exe", "keepass.exe", "keepassxc.exe", "dashlane.exe", "rdpclip.exe"})
_CF_UNICODETEXT = 13
_CF_DIB = 8
_CF_DIBV5 = 17
_CF_HDROP = 15


class _GuiThreadInfo(ctypes.Structure):
    _fields_ = [
        ("size", wintypes.DWORD), ("flags", wintypes.DWORD),
        ("active", wintypes.HWND), ("focus", wintypes.HWND), ("capture", wintypes.HWND),
        ("menu", wintypes.HWND), ("move", wintypes.HWND), ("caret", wintypes.HWND),
        ("rect", wintypes.RECT),
    ]


def _dll(name: str):
    loader = getattr(ctypes, "WinDLL", None)
    if loader is None:
        raise ClipboardError("Windows clipboard access is unavailable.")
    return loader(name, use_last_error=True)


def _function(library, name, result, *arguments):
    function = getattr(library, name)
    function.argtypes = arguments
    function.restype = result
    return function


class _Clipboard:
    def __init__(self) -> None:
        user, kernel = _dll("user32"), _dll("kernel32")
        hwnd, uint, boolean, handle = wintypes.HWND, wintypes.UINT, wintypes.BOOL, wintypes.HANDLE
        dword = wintypes.DWORD
        self.open = _function(user, "OpenClipboard", boolean, hwnd)
        self.close = _function(user, "CloseClipboard", boolean)
        self.sequence = _function(user, "GetClipboardSequenceNumber", dword)
        self.owner = _function(user, "GetClipboardOwner", hwnd)
        self.foreground = _function(user, "GetForegroundWindow", hwnd)
        self.thread_info = _function(user, "GetGUIThreadInfo", boolean, dword, ctypes.POINTER(_GuiThreadInfo))
        self.class_name = _function(user, "GetClassNameW", ctypes.c_int, hwnd, wintypes.LPWSTR, ctypes.c_int)
        self.window_style = _function(user, "GetWindowLongW", wintypes.LONG, hwnd, ctypes.c_int)
        self.window_pid = _function(user, "GetWindowThreadProcessId", dword, hwnd, ctypes.POINTER(dword))
        self.available = _function(user, "IsClipboardFormatAvailable", boolean, uint)
        self.data = _function(user, "GetClipboardData", handle, uint)
        self.format = _function(user, "RegisterClipboardFormatW", uint, wintypes.LPCWSTR)
        self.size = _function(kernel, "GlobalSize", ctypes.c_size_t, handle)
        self.lock = _function(kernel, "GlobalLock", ctypes.c_void_p, handle)
        self.unlock = _function(kernel, "GlobalUnlock", boolean, handle)
        self.open_process = _function(kernel, "OpenProcess", handle, dword, boolean, dword)
        self.close_handle = _function(kernel, "CloseHandle", boolean, handle)
        self.image_name = _function(
            kernel, "QueryFullProcessImageNameW", boolean, handle, dword, wintypes.LPWSTR, ctypes.POINTER(dword),
        )

    def identity(self, window) -> tuple[int, str]:
        pid = wintypes.DWORD()
        if not window or not self.window_pid(window, ctypes.byref(pid)):
            return 0, ""
        process = self.open_process(0x1000, False, pid.value)  # PROCESS_QUERY_LIMITED_INFORMATION
        if not process:
            return pid.value, ""
        try:
            size = wintypes.DWORD(32768)
            path = ctypes.create_unicode_buffer(size.value)
            if self.image_name(process, 0, path, ctypes.byref(size)):
                return pid.value, str(PureWindowsPath(path.value)).casefold()
            return pid.value, ""
        finally:
            self.close_handle(process)

    def read(self, kind: int, limit: int) -> bytes:
        handle = self.data(kind)
        size = self.size(handle) if handle else 0
        if not 0 < size <= limit:
            raise ClipboardError("Clipboard data is unavailable or exceeds its size limit.")
        address = self.lock(handle)
        if not address:
            raise ClipboardError("Unable to read clipboard data.")
        try:
            return ctypes.string_at(address, size)
        finally:
            self.unlock(handle)

    def check_markers(self) -> None:
        protected = self.format("ExcludeClipboardContentFromMonitorProcessing")
        if protected and self.available(protected):
            raise ClipboardError("This clipboard item is marked private.")
        for name in ("CanIncludeInClipboardHistory", "CanUploadToCloudClipboard"):
            kind = self.format(name)
            if kind and self.available(kind):
                value = self.read(kind, 64)
                if len(value) < 4 or int.from_bytes(value[:4], "little") != 1:
                    raise ClipboardError("This clipboard item is marked private.")

    def secure_focus(self) -> bool:
        info = _GuiThreadInfo()
        info.size = ctypes.sizeof(info)
        if not self.thread_info(0, ctypes.byref(info)) or not info.focus:
            return False
        name = ctypes.create_unicode_buffer(64)
        return bool(
            self.class_name(info.focus, name, len(name)) and name.value.casefold() == "edit"
            and self.window_style(info.focus, -16) & 0x20  # GWL_STYLE and ES_PASSWORD
        )


def read_windows(exclusions: Collection[str], *, image_only: bool, recording_apps: Collection[str]) -> Item:
    api = _Clipboard()
    if not api.open(None):
        raise ClipboardError("The clipboard is busy. Try again.")
    try:
        revision, owner = api.sequence(), api.owner()
        if not revision:
            raise ClipboardError("Clipboard permission is unavailable.")
        owner_pid, identity = api.identity(owner)
        foreground_pid, foreground = api.identity(api.foreground())
        deny = _MANAGERS.union(exclusions)
        if excluded_app(identity, deny) or excluded_app(foreground, deny):
            raise ClipboardError("The clipboard source is excluded.")
        if api.secure_focus():
            raise ClipboardError("A protected edit field has focus. Clipboard capture was skipped.")
        if recording_apps and (
            identity not in recording_apps or not owner_pid or owner_pid != foreground_pid
        ):
            raise ClipboardError("The clipboard owner is unapproved or cannot be verified.")
        api.check_markers()
        if api.available(_CF_HDROP) or any(
            kind and api.available(kind) for kind in (api.format("FileGroupDescriptorW"), api.format("FileContents"))
        ):
            raise ClipboardError("File references are not imported into clipboard history.")
        for kind in (api.format("PNG"), api.format("JFIF"), _CF_DIBV5, _CF_DIB):
            if kind and api.available(kind):
                result = Item("image", api.read(kind, MAX_IMAGE_BYTES))
                break
        else:
            if image_only or not api.available(_CF_UNICODETEXT):
                raise ClipboardError("The clipboard does not contain a supported image." if image_only else
                                     "Copy plain text, a web link, or a supported image.")
            data = api.read(_CF_UNICODETEXT, MAX_TEXT_BYTES * 2 + 2)
            try:
                result = text_item(data[:len(data) & ~1].decode("utf-16-le").split("\0", 1)[0])
            except UnicodeError as error:
                raise ClipboardError("The clipboard contains invalid Unicode text.") from error
        if api.sequence() != revision or api.owner() != owner:
            raise ClipboardError("The clipboard changed. Copy the item again.")
        return result
    finally:
        api.close()


class Listener(QAbstractNativeEventFilter):
    def __init__(self, window: int, changed: Callable[[], None], pause: Callable[[], None]) -> None:
        super().__init__()
        app = QCoreApplication.instance()
        if app is None:
            raise ClipboardError("The desktop application is unavailable.")
        self.app, self.window = app, window
        self.changed, self.pause = changed, pause
        user, session = _dll("user32"), _dll("wtsapi32")
        self.sequence = _function(user, "GetClipboardSequenceNumber", wintypes.DWORD)
        self.revision = self.sequence()
        if not self.revision:
            raise ClipboardError("Windows clipboard permission is unavailable.")
        add = _function(user, "AddClipboardFormatListener", wintypes.BOOL, wintypes.HWND)
        self.remove = _function(user, "RemoveClipboardFormatListener", wintypes.BOOL, wintypes.HWND)
        watch = _function(session, "WTSRegisterSessionNotification", wintypes.BOOL, wintypes.HWND, wintypes.DWORD)
        self.unwatch = _function(session, "WTSUnRegisterSessionNotification", wintypes.BOOL, wintypes.HWND)
        if not watch(window, 0):
            raise ClipboardError("Windows session monitoring is unavailable. Use manual import.")
        if not add(window):
            self.unwatch(window)
            raise ClipboardError("Windows clipboard recording is unavailable. Use manual import.")
        app.installNativeEventFilter(self)

    def nativeEventFilter(self, eventType, message):
        if bytes(eventType) == b"windows_generic_MSG":
            data = wintypes.MSG.from_address(int(message))
            if data.hWnd == self.window:
                if data.message == 0x031D:  # WM_CLIPBOARDUPDATE
                    revision = self.sequence()
                    if revision and revision != self.revision:
                        self.revision = revision
                        self.changed()
                elif ((data.message == 0x02B1 and data.wParam in (2, 4, 6, 7))
                      or (data.message == 0x0218 and data.wParam == 4)):  # session change / suspend
                    self.pause()
        return False, 0

    def close(self) -> None:
        self.app.removeNativeEventFilter(self)
        self.remove(self.window)
        self.unwatch(self.window)
