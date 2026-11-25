"""Keep AppKit material details out of the Qt panel."""

from __future__ import annotations

from dataclasses import dataclass
from importlib import import_module

from PySide6.QtGui import QGuiApplication
from PySide6.QtWidgets import QWidget


@dataclass(frozen=True)
class DisplayOptions:
    reduce_transparency: bool = False
    reduce_motion: bool = False
    high_contrast: bool = False


def system_display_options() -> DisplayOptions:
    if QGuiApplication.platformName() != "cocoa":
        return DisplayOptions()
    try:
        workspace = import_module("AppKit").NSWorkspace.sharedWorkspace()
        return DisplayOptions(
            bool(workspace.accessibilityDisplayShouldReduceTransparency()),
            bool(workspace.accessibilityDisplayShouldReduceMotion()),
            bool(workspace.accessibilityDisplayShouldIncreaseContrast()),
        )
    except (ImportError, AttributeError, RuntimeError):
        return DisplayOptions()


class MacGlass:
    def __init__(self, window, view, glass, appkit, original_mask: int) -> None:
        self._window = window
        self._view = view
        self._glass = glass
        self._appkit = appkit
        self._original_mask = original_mask

    @classmethod
    def attach(cls, widget: QWidget) -> MacGlass | None:
        if QGuiApplication.platformName() != "cocoa":
            return None
        try:
            appkit = import_module("AppKit")
            objc = import_module("objc")
        except ImportError:
            return None
        effect = getattr(appkit, "NSVisualEffectView", None)
        if effect is None:
            return None
        view = objc.objc_object(c_void_p=int(widget.winId()))
        window = view.window()
        if window is None or window.contentView() != view:
            return None
        glass = effect.alloc().initWithFrame_(view.frame())
        if glass is None:
            return None
        # Blend behind this window so a changing Qt surface is never reflected in itself.
        glass.setMaterial_(appkit.NSVisualEffectMaterialPopover)
        glass.setBlendingMode_(appkit.NSVisualEffectBlendingModeBehindWindow)
        glass.setState_(appkit.NSVisualEffectStateActive)
        glass.setWantsLayer_(True)
        glass.layer().setCornerRadius_(20)
        glass.layer().setMasksToBounds_(True)
        original_mask = view.autoresizingMask()
        try:
            window.setContentView_(glass)
            view.setAutoresizingMask_(appkit.NSViewWidthSizable | appkit.NSViewHeightSizable)
            view.setFrame_(glass.bounds())
            glass.addSubview_(view)
            glass.layoutSubtreeIfNeeded()
        except (objc.error, RuntimeError):
            window.setContentView_(view)
            view.setAutoresizingMask_(original_mask)
            return None
        return cls(window, view, glass, appkit, original_mask)

    def set_dark(self, dark: bool) -> None:
        name = self._appkit.NSAppearanceNameDarkAqua if dark else self._appkit.NSAppearanceNameAqua
        self._glass.setAppearance_(self._appkit.NSAppearance.appearanceNamed_(name))

    def detach(self) -> None:
        if self._window.contentView() == self._glass:
            self._view.removeFromSuperview()
            self._window.setContentView_(self._view)
            self._view.setAutoresizingMask_(self._original_mask)
