"""Explicit desktop window actions with process-local geometry undo."""

from __future__ import annotations

import re
import sys
from collections.abc import Callable
from dataclasses import dataclass
from typing import Literal, Protocol

Operation = Literal["launch", "focus", "left", "right", "center", "monitor", "arrange", "undo"]


class WindowError(RuntimeError):
    pass


class WindowPermissionError(WindowError):
    pass


@dataclass(frozen=True, slots=True)
class App:
    name: str
    aliases: tuple[str, ...]
    bundle: str
    windows_paths: tuple[str, ...] = ()
    browser: bool = False


APPS = (
    App("Visual Studio Code", ("vs code", "visual studio code", "vscode", "code"), "com.microsoft.VSCode",
        (r"Microsoft VS Code\Code.exe", r"Programs\Microsoft VS Code\Code.exe")),
    App("Brave", ("brave", "brave browser"), "com.brave.Browser",
        (r"BraveSoftware\Brave-Browser\Application\brave.exe",), True),
    App("Google Chrome", ("chrome", "google chrome"), "com.google.Chrome",
        (r"Google\Chrome\Application\chrome.exe",), True),
    App("Microsoft Edge", ("edge", "microsoft edge"), "com.microsoft.edgemac",
        (r"Microsoft\Edge\Application\msedge.exe",), True),
    App("Firefox", ("firefox", "mozilla firefox"), "org.mozilla.firefox", (r"Mozilla Firefox\firefox.exe",), True),
    App("Safari", ("safari",), "com.apple.Safari", browser=True),
    App("TextEdit", ("textedit", "text edit"), "com.apple.TextEdit"),
    App("Notepad", ("notepad",), "", (r"System32\notepad.exe",)),
)


@dataclass(frozen=True, slots=True)
class Request:
    operation: Operation
    app: str = ""
    second: str = ""
    monitor: int = 0


def parse(text: str) -> Request | None:
    if text in {"restore previous window geometry", "restore previous layout", "undo window layout"}:
        return Request("undo")
    if match := re.fullmatch(r"put (.{1,60}) on the left and (.{1,60}) on the right", text):
        return Request("arrange", match[1], match[2])
    if match := re.fullmatch(r"(?:move|send) (.{1,60}) to (?:monitor|display) (\d{1,3})", text):
        return Request("monitor", match[1], monitor=int(match[2]))
    if match := re.fullmatch(r"snap (.{1,60}) (?:to the )?(left|right)", text):
        return Request("left" if match[2] == "left" else "right", match[1])
    if match := re.fullmatch(r"(launch|focus|center|open app) (.{1,60})", text):
        actions: dict[str, Operation] = {"launch": "launch", "open app": "launch", "focus": "focus", "center": "center"}
        return Request(actions[match[1]], match[2])
    if text.startswith("open ") and any(text[5:] in app.aliases for app in APPS):
        return Request("launch", text[5:])
    return None


@dataclass(frozen=True, slots=True)
class Rect:
    x: int
    y: int
    width: int
    height: int

    @property
    def right(self) -> int:
        return self.x + self.width

    @property
    def bottom(self) -> int:
        return self.y + self.height

    def intersection(self, other: Rect) -> int:
        return max(0, min(self.right, other.right) - max(self.x, other.x)) * max(
            0, min(self.bottom, other.bottom) - max(self.y, other.y),
        )

    def contains(self, other: Rect) -> bool:
        return self.intersection(other) == other.width * other.height

    def close_to(self, other: Rect, tolerance: int = 3) -> bool:
        return all(abs(first - second) <= tolerance for first, second in (
            (self.x, other.x), (self.y, other.y), (self.width, other.width), (self.height, other.height),
        ))


@dataclass(frozen=True, slots=True)
class Display:
    identity: str
    bounds: Rect
    work: Rect
    primary: bool = False


@dataclass(frozen=True, slots=True)
class Window:
    app: App
    pid: int
    token: object
    rect: Rect
    focused: bool = False
    movable: bool = True


class Adapter(Protocol):
    def launch(self, app: App) -> None: ...
    def windows(self, app: App) -> tuple[Window, ...]: ...
    def displays(self) -> tuple[Display, ...]: ...
    def current(self, window: Window) -> Window: ...
    def place(self, window: Window, target: Rect) -> None: ...
    def focus(self, window: Window) -> None: ...


def adapter() -> Adapter:
    platform = sys.platform
    if platform == "darwin":
        from luma.window_management.macos import MacWindows
        return MacWindows()
    if platform == "win32":
        from luma.window_management.windows import WinWindows
        return WinWindows()
    raise WindowError("Window management is unavailable on this platform.")


def _halves(area: Rect) -> tuple[Rect, Rect]:
    middle = area.width // 2
    return Rect(area.x, area.y, middle, area.height), Rect(area.x + middle, area.y, area.width - middle, area.height)


def display_for(rect: Rect, displays: tuple[Display, ...]) -> Display:
    if not displays or not max(rect.intersection(screen.bounds) for screen in displays):
        raise WindowError("The window is outside the current display layout.")
    return max(displays, key=lambda screen: rect.intersection(screen.bounds))


def destination(window: Rect, source: Rect, target: Rect, operation: Operation) -> Rect:
    if operation in ("left", "right"):
        return _halves(target)[int(operation == "right")]
    if window.width > target.width or window.height > target.height:
        raise WindowError("This window does not fit on the destination display.")
    if operation == "center":
        return Rect(target.x + (target.width - window.width) // 2, target.y + (target.height - window.height) // 2,
                    window.width, window.height)
    x = (window.x - source.x) / max(1, source.width - window.width)
    y = (window.y - source.y) / max(1, source.height - window.height)
    return Rect(
        target.x + round(min(1, max(0, x)) * (target.width - window.width)),
        target.y + round(min(1, max(0, y)) * (target.height - window.height)),
        window.width, window.height,
    )


@dataclass(frozen=True, slots=True)
class Change:
    window: Window
    target: Rect


class WindowManager:
    def __init__(self, native: Adapter | None = None) -> None:
        self.native = native
        self.previous: tuple[Change, ...] = ()
        self.topology: tuple[Display, ...] = ()

    def _app(self, name: str) -> App:
        available = tuple(app for app in APPS if name in app.aliases)
        if len(available) != 1:
            raise WindowError("Name a supported application, such as VS Code, Brave, Chrome, or Firefox.")
        return available[0]

    def _window(self, native: Adapter, name: str) -> Window:
        if name not in {"my browser", "browser"}:
            app = self._app(name)
            candidates = native.windows(app)
        else:
            app = None
            candidates = tuple(window for browser in APPS if browser.browser for window in native.windows(browser))
            if len({window.app for window in candidates}) > 1:
                raise WindowError("Several browsers are open. Name the browser to use.")
        focused = [window for window in candidates if window.focused]
        if len(candidates) == 1:
            return candidates[0]
        if len(focused) == 1:
            return focused[0]
        if candidates:
            raise WindowError("Several windows match. Focus the window you want and try again.")
        raise WindowError(f"No eligible {app.name if app else 'browser'} window is visible on this desktop.")

    def execute(self, request: Request, cancelled: Callable[[], bool]) -> str:
        if cancelled():
            raise InterruptedError
        native = self.native
        if native is None:
            native = self.native = adapter()
        if request.operation == "launch":
            app = self._app(request.app)
            native.launch(app)
            return f"Opened {app.name}."
        if request.operation == "undo":
            return self._undo(native, cancelled)
        window = self._window(native, request.app)
        if request.operation == "focus":
            native.focus(window)
            return f"Focused {window.app.name}."
        screens = self._displays(native)
        source = display_for(window.rect, screens)
        if request.operation == "arrange":
            second = self._window(native, request.second)
            if window.pid == second.pid and window.token == second.token:
                raise WindowError("Choose two distinct windows.")
            left, right = _halves(source.work)
            plan = (Change(window, left), Change(second, right))
            message = f"Arranged {window.app.name} and {second.app.name}."
        else:
            target = source
            if request.operation == "monitor":
                if not 1 <= request.monitor <= len(screens):
                    raise WindowError(f"Choose a display number from 1 to {len(screens)}.")
                target = screens[request.monitor - 1]
                if target == source:
                    raise WindowError("The window is already on that display.")
            rect = destination(window.rect, source.work, target.work, request.operation)
            plan = (Change(window, rect),)
            message = f"Moved {window.app.name}."
        self._apply(native, plan, screens, cancelled)
        self.previous, self.topology = plan, screens
        return message + " Say “restore previous layout” to undo."

    def _displays(self, native: Adapter) -> tuple[Display, ...]:
        return tuple(sorted(native.displays(), key=lambda display: (
            not display.primary, display.bounds.x, display.bounds.y, display.identity,
        )))

    def _apply(
        self, native: Adapter, plan: tuple[Change, ...], screens: tuple[Display, ...],
        cancelled: Callable[[], bool],
    ) -> None:
        for change in plan:
            if not change.window.movable:
                raise WindowError("Restore the window from fullscreen or maximized mode before moving it.")
            if not any(screen.work.contains(change.target) for screen in screens):
                raise WindowError("The requested geometry does not fit inside a display's work area.")
            if not native.current(change.window).rect.close_to(change.window.rect):
                raise WindowError("A selected window moved. Try the command again.")
        attempted = []
        try:
            for change in plan:
                if cancelled():
                    raise InterruptedError
                if self._displays(native) != screens:
                    raise WindowError("The display layout changed before the action finished.")
                if not native.current(change.window).rect.close_to(change.window.rect):
                    raise WindowError("A selected window moved. Try the command again.")
                attempted.append(change)
                native.place(change.window, change.target)
                if not native.current(change.window).rect.close_to(change.target):
                    raise WindowError("The application did not accept the requested size or position.")
        except (InterruptedError, WindowError) as error:
            failed = False
            for change in reversed(attempted):
                try:
                    if self._displays(native) != screens:
                        raise WindowError("The display layout changed.")
                    current = native.current(change.window)
                    if not current.rect.close_to(change.window.rect):
                        native.place(current, change.window.rect)
                        failed |= not native.current(current).rect.close_to(change.window.rect)
                except WindowError:
                    failed = True
            if failed:
                raise WindowError("The layout could not be completed and at least one window could not be restored.") from error
            raise

    def _undo(self, native: Adapter, cancelled: Callable[[], bool]) -> str:
        if not self.previous:
            raise WindowError("There is no previous layout to restore in this session.")
        screens = self._displays(native)
        if screens != self.topology:
            raise WindowError("The display layout changed. The previous layout cannot be restored safely.")
        inverse = []
        for change in self.previous:
            current = native.current(change.window)
            if not current.rect.close_to(change.target):
                raise WindowError("A window moved after the last action. Its current position was preserved.")
            inverse.append(Change(current, change.window.rect))
        self._apply(native, tuple(inverse), screens, cancelled)
        self.previous, self.topology = (), ()
        return "Restored the previous window geometry."
