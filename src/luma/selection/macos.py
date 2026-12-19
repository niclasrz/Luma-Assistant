"""Read a bounded selection from the focused text control through HIServices."""

import ctypes
import os
from importlib import import_module
from pathlib import PurePosixPath

from luma.selection import MAX_SELECTION_UNITS, CaptureError, Source, Status

_SUPPORTED = {
    "com.apple.TextEdit": ("TextEdit", "TextEdit.app"),
    "com.apple.Safari": ("Safari", "Safari.app"),
    "com.google.Chrome": ("Google Chrome", "Google Chrome.app"),
}


def request_accessibility() -> bool:
    ax = import_module("ApplicationServices")
    return bool(ax.AXIsProcessTrustedWithOptions({ax.kAXTrustedCheckOptionPrompt: True}))


class MacSelection:
    def __init__(self, target_pid: int | None = None) -> None:
        self.target_pid = target_pid
        self.ax = import_module("ApplicationServices")
        self.workspace = import_module("AppKit").NSWorkspace.sharedWorkspace()
        toolbox = ctypes.CDLL("/System/Library/Frameworks/Carbon.framework/Frameworks/HIToolbox.framework/HIToolbox")
        self.secure_input = toolbox.IsSecureEventInputEnabled
        self.secure_input.argtypes = ()
        self.secure_input.restype = ctypes.c_bool

    def source(self) -> Source:
        app = self.workspace.frontmostApplication()
        if self.target_pid is not None:
            if app is None or int(app.processIdentifier()) not in {os.getpid(), self.target_pid}:
                raise CaptureError(Status.STALE)
            app = import_module("AppKit").NSRunningApplication.runningApplicationWithProcessIdentifier_(self.target_pid)
        if app is None or app.isTerminated():
            raise CaptureError(Status.STALE)
        identifier = app.bundleIdentifier()
        bundle = app.bundleURL()
        if identifier not in _SUPPORTED or bundle is None:
            raise CaptureError(Status.UNSUPPORTED)
        name, filename = _SUPPORTED[identifier]
        path = str(bundle.path())
        if PurePosixPath(path).name != filename:
            raise CaptureError(Status.UNSUPPORTED)
        if self.secure_input():
            raise CaptureError(Status.PROTECTED)
        return Source(f"{identifier}:{path}", name, int(app.processIdentifier()))

    def check_permission(self) -> None:
        if not self.ax.AXIsProcessTrusted():
            raise CaptureError(Status.PERMISSION)

    def _error(self, error: int, missing: Status) -> CaptureError:
        ax = self.ax
        if error in (ax.kAXErrorAttributeUnsupported, ax.kAXErrorParameterizedAttributeUnsupported, ax.kAXErrorNoValue):
            return CaptureError(missing)
        if error == ax.kAXErrorAPIDisabled:
            return CaptureError(Status.PERMISSION)
        if error == ax.kAXErrorInvalidUIElement:
            return CaptureError(Status.STALE)
        return CaptureError(Status.UNAVAILABLE)

    def _attribute(self, element, attribute, *, optional: bool = False):
        ax = self.ax
        error, value = ax.AXUIElementCopyAttributeValue(element, attribute, None)
        if optional and error in (ax.kAXErrorAttributeUnsupported, ax.kAXErrorNoValue):
            return None
        if error != ax.kAXErrorSuccess:
            raise self._error(error, Status.UNSUPPORTED)
        return value

    def _check_control(self, element) -> None:
        ax = self.ax
        role = self._attribute(element, ax.kAXRoleAttribute)
        subrole = self._attribute(element, ax.kAXSubroleAttribute, optional=True)
        if self.secure_input() or subrole == ax.kAXSecureTextFieldSubrole:
            raise CaptureError(Status.PROTECTED)
        if role not in (ax.kAXTextAreaRole, ax.kAXTextFieldRole):
            raise CaptureError(Status.UNSUPPORTED)

    def _range(self, element):
        ax = self.ax
        ranges = self._attribute(element, ax.kAXSelectedTextRangesAttribute, optional=True)
        if ranges is not None and len(ranges) > 1:
            raise CaptureError(Status.MULTIPLE)
        value = ranges[0] if ranges else self._attribute(element, ax.kAXSelectedTextRangeAttribute)
        ok, bounds = ax.AXValueGetValue(value, ax.kAXValueCFRangeType, None)
        if not ok or bounds is None or bounds[0] < 0 or bounds[1] < 0:
            raise CaptureError(Status.UNSUPPORTED)
        if bounds[1] == 0:
            raise CaptureError(Status.EMPTY)
        if bounds[1] > MAX_SELECTION_UNITS:
            raise CaptureError(Status.TOO_LONG)
        return value, tuple(bounds)

    def selected_text(self, source: Source) -> str:
        ax = self.ax
        app = ax.AXUIElementCreateApplication(source.pid)
        ax.AXUIElementSetMessagingTimeout(app, 0.35)
        window = self._attribute(app, ax.kAXFocusedWindowAttribute)
        element = self._attribute(app, ax.kAXFocusedUIElementAttribute)
        ax.AXUIElementSetMessagingTimeout(element, 0.35)
        error, pid = ax.AXUIElementGetPid(element, None)
        if error != ax.kAXErrorSuccess or pid != source.pid:
            raise CaptureError(Status.STALE)
        self._check_control(element)
        value, bounds = self._range(element)
        error, text = ax.AXUIElementCopyParameterizedAttributeValue(
            element, ax.kAXStringForRangeParameterizedAttribute, value, None,
        )
        if error == ax.kAXErrorParameterizedAttributeUnsupported:
            text = self._attribute(element, ax.kAXSelectedTextAttribute)
        elif error != ax.kAXErrorSuccess:
            raise self._error(error, Status.UNSUPPORTED)
        if (self._attribute(app, ax.kAXFocusedWindowAttribute) != window
                or self._attribute(app, ax.kAXFocusedUIElementAttribute) != element):
            raise CaptureError(Status.STALE)
        self._check_control(element)
        if self._range(element)[1] != bounds:
            raise CaptureError(Status.STALE)
        if not isinstance(text, str):
            raise CaptureError(Status.UNSUPPORTED)
        return text
