"""Quartz display membership and per-window Accessibility on macOS."""

from importlib import import_module
from threading import Event
from time import monotonic, sleep

from luma.selection.macos import request_accessibility
from luma.window_management import (
    App,
    Display,
    Rect,
    Window,
    WindowError,
    WindowPermissionError,
)


def trusted() -> bool:
    return bool(import_module("ApplicationServices").AXIsProcessTrusted())


def request_permission() -> bool:
    return request_accessibility()


class MacWindows:
    def __init__(self) -> None:
        self.ax = import_module("ApplicationServices")
        self.kit = import_module("AppKit")
        self.quartz = import_module("Quartz")
        self.workspace = self.kit.NSWorkspace.sharedWorkspace()

    def launch(self, app: App) -> None:
        url = self.workspace.URLForApplicationWithBundleIdentifier_(app.bundle) if app.bundle else None
        if url is None or not url.isFileURL():
            raise WindowError(f"{app.name} is not installed in a location macOS recognizes.")
        config = self.kit.NSWorkspaceOpenConfiguration.configuration()
        done = Event()
        accepted = []

        def completed(running, error):
            accepted.append(running is not None and error is None)
            done.set()

        self.workspace.openApplicationAtURL_configuration_completionHandler_(url, config, completed)
        if not done.wait(5):
            raise WindowError("macOS did not report whether the application opened.")
        if not accepted[0]:
            raise WindowError(f"macOS could not open {app.name}.")

    def _read(self, element, key, optional=False):
        error, value = self.ax.AXUIElementCopyAttributeValue(element, key, None)
        if error == self.ax.kAXErrorSuccess:
            return value
        if error == self.ax.kAXErrorAPIDisabled:
            raise WindowPermissionError("Allow Accessibility access for Luma in Privacy & Security.")
        if optional and error in (self.ax.kAXErrorNoValue, self.ax.kAXErrorAttributeUnsupported):
            return None
        raise WindowError("The application no longer exposes the selected window.")

    def _rect(self, element) -> Rect:
        ax = self.ax
        point = self._read(element, ax.kAXPositionAttribute)
        size = self._read(element, ax.kAXSizeAttribute)
        pos_ok, pos = ax.AXValueGetValue(point, ax.kAXValueCGPointType, None)
        size_ok, bounds = ax.AXValueGetValue(size, ax.kAXValueCGSizeType, None)
        if not pos_ok or not size_ok:
            raise WindowError("The application did not expose valid window geometry.")
        return Rect(round(pos.x), round(pos.y), round(bounds.width), round(bounds.height))

    def _settable(self, element, key) -> bool:
        error, allowed = self.ax.AXUIElementIsAttributeSettable(element, key, None)
        return error == self.ax.kAXErrorSuccess and bool(allowed)

    def _onscreen(self, identifiers: set[int]) -> dict[int, list[tuple[int, Rect]]]:
        q = self.quartz
        matches = {}
        options = q.kCGWindowListOptionOnScreenOnly | q.kCGWindowListExcludeDesktopElements
        for item in q.CGWindowListCopyWindowInfo(options, q.kCGNullWindowID) or ():
            pid = int(item.get(q.kCGWindowOwnerPID, 0))
            if pid not in identifiers or item.get(q.kCGWindowLayer) != 0:
                continue
            area = item.get(q.kCGWindowBounds)
            if area:
                rect = Rect(*(round(area[k]) for k in ("X", "Y", "Width", "Height")))
                matches.setdefault(pid, []).append((int(item[q.kCGWindowNumber]), rect))
        return matches

    def windows(self, app: App) -> tuple[Window, ...]:
        ax = self.ax
        if not trusted():
            raise WindowPermissionError("Allow Accessibility access for Luma in Privacy & Security.")
        if not app.bundle:
            return ()
        running = self.kit.NSRunningApplication.runningApplicationsWithBundleIdentifier_(app.bundle)
        ids = {int(process.processIdentifier()) for process in running
               if not process.isTerminated() and not process.isHidden()}
        visible = self._onscreen(ids)
        result = []
        for pid, candidates in visible.items():
            process = ax.AXUIElementCreateApplication(pid)
            ax.AXUIElementSetMessagingTimeout(process, 0.25)
            try:
                focused = self._read(process, ax.kAXFocusedWindowAttribute, optional=True)
                elements = self._read(process, ax.kAXWindowsAttribute, optional=True)
            except WindowPermissionError:
                raise
            except WindowError:
                continue
            for element in elements or ():
                ax.AXUIElementSetMessagingTimeout(element, 0.25)
                try:
                    if self._read(element, ax.kAXSubroleAttribute, optional=True) != ax.kAXStandardWindowSubrole:
                        continue
                    if self._read(element, ax.kAXMinimizedAttribute, optional=True):
                        continue
                    rect = self._rect(element)
                    matching = [number for number, bounds in candidates if bounds.close_to(rect, 4)]
                    if len(matching) != 1 or min(rect.width, rect.height) < 40:
                        continue
                    fullscreen = self._read(element, "AXFullScreen", optional=True)
                    movable = (not fullscreen and self._settable(element, ax.kAXPositionAttribute)
                               and self._settable(element, ax.kAXSizeAttribute))
                    result.append(Window(app, pid, (matching[0], element), rect, element == focused, movable))
                except WindowPermissionError:
                    raise
                except WindowError:
                    continue
        return tuple(result)

    def current(self, window: Window) -> Window:
        if not trusted():
            raise WindowPermissionError("Allow Accessibility access for Luma in Privacy & Security.")
        element = self._element(window)
        assert isinstance(window.token, tuple)
        number = window.token[0]
        ax = self.ax
        error, uid = ax.AXUIElementGetPid(element, None)
        process = self.kit.NSRunningApplication.runningApplicationWithProcessIdentifier_(window.pid)
        visible = self._onscreen({window.pid}).get(window.pid, ())
        if (error != ax.kAXErrorSuccess or uid != window.pid or process is None
                or process.isHidden() or process.bundleIdentifier() != window.app.bundle
                or not any(found == number for found, _ in visible)
                or self._read(element, ax.kAXMinimizedAttribute, optional=True)):
            raise WindowError("The selected window is no longer safely available in this Space.")
        fullscreen = self._read(element, "AXFullScreen", optional=True)
        return Window(window.app, window.pid, window.token, self._rect(element), window.focused,
                      not fullscreen and self._settable(element, ax.kAXPositionAttribute)
                      and self._settable(element, ax.kAXSizeAttribute))

    def displays(self) -> tuple[Display, ...]:
        screens = self.kit.NSScreen.screens()
        if not screens:
            return ()
        top = screens[0].frame().origin.y + screens[0].frame().size.height

        def convert(rect):
            return Rect(round(rect.origin.x), round(top - rect.origin.y - rect.size.height),
                        round(rect.size.width), round(rect.size.height))

        return tuple(Display(str(screen.deviceDescription().objectForKey_("NSScreenNumber")),
                             convert(screen.frame()), convert(screen.visibleFrame()), index == 0)
                     for index, screen in enumerate(screens))

    def _element(self, window: Window):
        token = window.token
        if not isinstance(token, tuple) or len(token) != 2:
            raise WindowError("The selected window is no longer available.")
        return token[1]

    def place(self, window: Window, target: Rect) -> None:
        active = self.current(window)
        if not active.movable:
            raise WindowError("This window is fullscreen or cannot be resized.")
        ax = self.ax
        element = self._element(active)
        attributes = (
            (ax.kAXPositionAttribute, ax.kAXValueCGPointType, (target.x, target.y)),
            (ax.kAXSizeAttribute, ax.kAXValueCGSizeType, (target.width, target.height)),
            # Some applications constrain the new size using the current display.
            (ax.kAXPositionAttribute, ax.kAXValueCGPointType, (target.x, target.y)),
        )
        for key, kind, value in attributes:
            if ax.AXUIElementSetAttributeValue(element, key, ax.AXValueCreate(kind, value)) != ax.kAXErrorSuccess:
                raise WindowError("The application rejected the requested window geometry.")
        deadline = monotonic() + 0.45
        assert isinstance(active.token, tuple)
        number = active.token[0]
        while monotonic() < deadline:
            if self._rect(element).close_to(target) and any(
                found == number and bounds.close_to(target, 4)
                for found, bounds in self._onscreen({active.pid}).get(active.pid, ())
            ):
                return
            sleep(0.02)

    def focus(self, window: Window) -> None:
        current = self.current(window)
        process = self.kit.NSRunningApplication.runningApplicationWithProcessIdentifier_(current.pid)
        if process is None or not (process.isActive() or process.activateWithOptions_(0)):
            raise WindowError("macOS did not allow that application to become active.")
        ax = self.ax
        if ax.AXUIElementPerformAction(self._element(current), ax.kAXRaiseAction) != ax.kAXErrorSuccess:
            raise WindowError("The application did not raise the selected window.")
        deadline = monotonic() + 0.75
        owner = ax.AXUIElementCreateApplication(current.pid)
        ax.AXUIElementSetMessagingTimeout(owner, 0.25)
        while monotonic() < deadline:
            front = self.workspace.frontmostApplication()
            if (front is not None and int(front.processIdentifier()) == current.pid
                    and self._read(owner, ax.kAXFocusedWindowAttribute, optional=True) == self._element(current)):
                return
            sleep(0.025)
        raise WindowError("macOS did not confirm focus for that application.")
