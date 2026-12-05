from dataclasses import replace
from unittest.mock import Mock

import pytest

from luma.core.command import Intent
from luma.core.controller import process_command
from luma.nlu.router import route_command
from luma.window_management import (
    APPS,
    Display,
    Rect,
    Request,
    Window,
    WindowError,
    WindowManager,
    WindowPermissionError,
    destination,
)

CODE, BRAVE = APPS[:2]
PRIMARY = Display("primary", Rect(0, 0, 1600, 1000), Rect(0, 25, 1600, 925), True)
SECONDARY = Display("left", Rect(-1200, -300, 1200, 1500), Rect(-1200, -300, 1200, 1450))
CODE_WINDOW = Window(CODE, 10, 90, Rect(100, 50, 650, 600))
BRAVE_WINDOW = Window(BRAVE, 11, 91, Rect(-1000, 10, 720, 630))


class Desktop:
    def __init__(self):
        self.entries = {90: CODE_WINDOW, 91: BRAVE_WINDOW}
        self.screens: tuple[Display, ...] = (SECONDARY, PRIMARY)
        self.mutations = []
        self.focused = None
        self.launched = None
        self.reject: int | None = None

    def launch(self, app):
        self.launched = app

    def windows(self, app):
        return tuple(window for window in self.entries.values() if window.app == app)

    def displays(self):
        return self.screens

    def current(self, window):
        current = self.entries.get(window.token)
        if current is None or current.pid != window.pid:
            raise WindowError("The window has closed.")
        return current

    def place(self, window, target):
        if window.token == self.reject:
            raise WindowError("This app refused the change.")
        self.entries[window.token] = replace(window, rect=target)
        self.mutations.append((window.token, target))

    def focus(self, window):
        self.focused = window.token


def no_cancel():
    return False


def test_arrange_and_undo_with_taskbar_and_displays_on_both_sides():
    desktop = Desktop()
    manager = WindowManager(desktop)
    assert "Arranged Visual Studio Code and Brave" in manager.execute(Request("arrange", "vs code", "brave"), no_cancel)
    assert desktop.entries[90].rect == Rect(0, 25, 800, 925)
    assert desktop.entries[91].rect == Rect(800, 25, 800, 925)
    assert "Restored" in manager.execute(Request("undo"), no_cancel)
    assert desktop.entries == {90: CODE_WINDOW, 91: BRAVE_WINDOW}


def test_centers_without_resize_moves_to_numbered_display_and_checks_destination():
    desktop = Desktop()
    manager = WindowManager(desktop)
    manager.execute(Request("center", "vs code"), no_cancel)
    assert desktop.entries[90].rect == Rect(475, 187, 650, 600)
    manager.execute(Request("monitor", "vs code", monitor=2), no_cancel)
    assert SECONDARY.work.contains(desktop.entries[90].rect)
    assert desktop.entries[90].rect.width == CODE_WINDOW.rect.width
    with pytest.raises(WindowError, match="already"):
        manager.execute(Request("monitor", "vs code", monitor=2), no_cancel)
    with pytest.raises(WindowError, match="1 to 2"):
        manager.execute(Request("monitor", "vs code", monitor=3), no_cancel)
    assert [token for token, _ in desktop.mutations] == [90, 90]


def test_no_modification_if_app_window_is_ambiguous_or_not_movable():
    desktop = Desktop()
    desktop.entries[92] = replace(CODE_WINDOW, token=92)
    manager = WindowManager(desktop)
    with pytest.raises(WindowError, match="Several windows"):
        manager.execute(Request("left", "vs code"), no_cancel)
    desktop.entries[92] = replace(desktop.entries[92], focused=True, movable=False)
    with pytest.raises(WindowError, match="fullscreen"):
        manager.execute(Request("right", "vs code"), no_cancel)
    assert desktop.mutations == []
    manager.execute(Request("focus", "vs code"), no_cancel)
    assert desktop.focused == 92


def test_two_window_failure_rolls_back_only_the_windows_already_moved():
    desktop = Desktop()
    desktop.reject = 91
    manager = WindowManager(desktop)
    with pytest.raises(WindowError, match="refused"):
        manager.execute(Request("arrange", "vs code", "brave"), no_cancel)
    assert desktop.entries == {90: CODE_WINDOW, 91: BRAVE_WINDOW}
    assert [token for token, _ in desktop.mutations] == [90, 90]
    assert not manager.previous


def test_permission_denial_never_changes_geometry(monkeypatch):
    desktop = Desktop()
    manager = WindowManager(desktop)
    deny = Mock(side_effect=WindowPermissionError("Accessibility was denied."))
    monkeypatch.setattr(desktop, "windows", deny)
    with pytest.raises(WindowPermissionError):
        manager.execute(Request("left", "vs code"), no_cancel)
    assert desktop.mutations == []
    manager.execute(Request("launch", "vs code"), no_cancel)
    assert desktop.launched == CODE


@pytest.mark.parametrize("change", ["window", "display", "process"])
def test_undo_skips_manual_changes_topology_changes_and_replaced_processes(change):
    desktop = Desktop()
    manager = WindowManager(desktop)
    manager.execute(Request("left", "vs code"), no_cancel)
    if change == "display":
        desktop.screens = (PRIMARY,)
    else:
        current = desktop.entries[90]
        desktop.entries[90] = replace(current, pid=99) if change == "process" else replace(current, rect=CODE_WINDOW.rect)
    before = dict(desktop.entries)
    with pytest.raises(WindowError):
        manager.execute(Request("undo"), no_cancel)
    assert desktop.entries == before


def test_odd_width_and_oversized_geometry():
    work = Rect(-111, 71, 601, 300)
    assert destination(Rect(0, 0, 100, 100), work, work, "right") == Rect(189, 71, 301, 300)
    with pytest.raises(WindowError, match="does not fit"):
        destination(Rect(0, 0, 900, 900), work, work, "center")


@pytest.mark.parametrize(("text", "canonical"), [
    ("Hey Luma, put VS Code on the left and Brave on the right.", "put vs code on the left and brave on the right"),
    ("Launch VS Code.", "launch vs code"),
    ("Open Brave", "open brave"),
    ("Snap Firefox right.", "snap firefox right"),
    ("Move Firefox to monitor 2.", "move firefox to monitor 2"),
    ("Restore previous layout.", "restore previous layout"),
])
def test_window_commands_use_deterministic_registry(text, canonical):
    routed = route_command(text)
    assert routed.intent is Intent.WINDOW and routed.target == canonical
    opened = Mock()
    assert "Checking" in process_command(text, on_tool_opened=opened)
    opened.assert_called_once_with(f"window:{canonical}")


def test_existing_open_file_and_converter_grammar_is_preserved():
    assert route_command("Open quarterly report").intent is Intent.OPEN_FILE
    assert route_command("Open Converter").intent is Intent.OPEN_CONVERTER


def test_native_windows_layout_on_isolated_external_window():
    """Exercise real Win32 placement in an interactive Windows test session."""
    import subprocess
    import sys
    from pathlib import PureWindowsPath
    from time import monotonic, sleep

    platform = sys.platform
    if platform != "win32":
        pytest.skip("Windows-only window adapter fixture")
    from luma.window_management.windows import WinWindows

    fixture = subprocess.Popen([sys.executable, "-c", """
from PySide6.QtWidgets import QApplication, QWidget
app = QApplication([])
window = QWidget()
window.setWindowTitle("Luma isolated window placement fixture")
window.setGeometry(140, 120, 320, 240)
window.show()
app.exec()
"""])
    try:
        class FixtureDesktop(WinWindows):
            def _allowed(self, _app):
                return {str(PureWindowsPath(sys.executable)).casefold()}

            def windows(self, app):
                return tuple(window for window in super().windows(app) if window.pid == fixture.pid)

        native = FixtureDesktop()
        deadline = monotonic() + 8
        selected = ()
        while monotonic() < deadline and fixture.poll() is None:
            selected = native.windows(CODE)
            if len(selected) == 1:
                break
            sleep(0.06)
        assert len(selected) == 1
        window = selected[0]
        manager = WindowManager(native)
        assert "Moved" in manager.execute(Request("left", "vs code"), no_cancel)
        assert native.current(window).rect != window.rect
        assert "Restored" in manager.execute(Request("undo"), no_cancel)
        assert native.current(window).rect.close_to(window.rect)
    finally:
        if fixture.poll() is None:
            fixture.terminate()
        fixture.wait(timeout=8)
