"""Read accessibility preferences that affect panel rendering."""

from __future__ import annotations

from ctypes import byref, c_int
from dataclasses import dataclass
from importlib import import_module
from typing import TYPE_CHECKING

from PySide6.QtCore import QSettings, Qt
from PySide6.QtGui import QGuiApplication

if TYPE_CHECKING:
    from collections.abc import Callable


@dataclass(frozen=True)
class DisplayOptions:
    reduce_transparency: bool = False
    reduce_motion: bool = False
    high_contrast: bool = False


def system_display_options() -> DisplayOptions:
    platform = QGuiApplication.platformName()
    if platform == "cocoa":
        try:
            workspace = import_module("AppKit").NSWorkspace.sharedWorkspace()
            return DisplayOptions(
                bool(workspace.accessibilityDisplayShouldReduceTransparency()),
                bool(workspace.accessibilityDisplayShouldReduceMotion()),
                bool(workspace.accessibilityDisplayShouldIncreaseContrast()),
            )
        except (ImportError, AttributeError, RuntimeError):
            return DisplayOptions()
    if platform == "windows":
        theme = QSettings(
            r"HKEY_CURRENT_USER\Software\Microsoft\Windows\CurrentVersion\Themes\Personalize",
            QSettings.Format.NativeFormat,
        )
        high_contrast = False
        hints = QGuiApplication.styleHints()
        if hasattr(hints, "accessibility"):
            high_contrast = hints.accessibility().contrastPreference() == Qt.ContrastPreference.HighContrast
        animate = c_int(1)
        reduce_motion = False
        try:
            user32 = import_module("ctypes").windll.user32
            if user32.SystemParametersInfoW(0x1042, 0, byref(animate), 0):  # SPI_GETCLIENTAREAANIMATION
                reduce_motion = not bool(animate.value)
        except (AttributeError, OSError):
            pass
        return DisplayOptions(
            reduce_transparency=theme.value("EnableTransparency", 1, type=int) == 0,
            reduce_motion=reduce_motion,
            high_contrast=high_contrast,
        )
    return DisplayOptions()


def watch_display_options(callback: Callable[[], None]) -> Callable[[], None] | None:
    if QGuiApplication.platformName() != "cocoa":
        return None
    try:
        appkit = import_module("AppKit")
        center = appkit.NSWorkspace.sharedWorkspace().notificationCenter()
        token = center.addObserverForName_object_queue_usingBlock_(
            appkit.NSWorkspaceAccessibilityDisplayOptionsDidChangeNotification, None,
            appkit.NSOperationQueue.mainQueue(), lambda _notification: callback(),
        )
    except (ImportError, AttributeError, RuntimeError):
        return None
    return lambda: center.removeObserver_(token)
