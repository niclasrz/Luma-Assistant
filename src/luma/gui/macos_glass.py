"""Attach an AppKit Liquid Glass backdrop to a Cocoa Qt window."""

from __future__ import annotations

import logging
from importlib import import_module

from PySide6.QtGui import QGuiApplication
from PySide6.QtWidgets import QWidget


class MacGlass:
    def __init__(self, window, backdrop, glass, appkit) -> None:
        self._window = window
        self._backdrop = backdrop
        self._glass = glass
        self._appkit = appkit
        self._had_shadow = window.hasShadow()
        self._center = appkit.NSNotificationCenter.defaultCenter()
        self._observer = self._center.addObserverForName_object_queue_usingBlock_(
            appkit.NSWindowDidResizeNotification, window, None, self._resize,
        )

    @property
    def backend(self) -> str:
        return str(self._glass.className())

    @classmethod
    def attach(cls, widget: QWidget, radius: float, *, dark: bool) -> MacGlass | None:
        if QGuiApplication.platformName() != "cocoa":
            return None
        try:
            appkit = import_module("AppKit")
            objc = import_module("objc")
        except ImportError:
            return None
        effect = getattr(appkit, "NSGlassEffectView", None)
        if effect is None:
            return None
        material = None
        backdrop = None
        try:
            view = objc.objc_object(c_void_p=int(widget.winId()))
            window = view.window()
            if window is None or window.contentView() != view or window.isOpaque() or view.isOpaque():
                return None
            frame = window.frame()
            backdrop = appkit.NSWindow.alloc().initWithContentRect_styleMask_backing_defer_(
                frame, appkit.NSWindowStyleMaskBorderless, appkit.NSBackingStoreBuffered, False,
            )
            if backdrop is None:
                return None
            backdrop.setReleasedWhenClosed_(False)
            backdrop.setOpaque_(False)
            backdrop.setBackgroundColor_(appkit.NSColor.clearColor())
            backdrop.setHasShadow_(False)
            backdrop.setIgnoresMouseEvents_(True)
            backdrop.setExcludedFromWindowsMenu_(True)
            backdrop.setAccessibilityHidden_(True)
            backdrop.setHidesOnDeactivate_(window.hidesOnDeactivate())
            backdrop.setLevel_(window.level())
            glass = effect.alloc().initWithFrame_(appkit.NSMakeRect(0, 0, frame.size.width, frame.size.height))
            if glass is None:
                backdrop.close()
                return None
            glass.setStyle_(appkit.NSGlassEffectViewStyleRegular)
            glass.setCornerRadius_(radius)
            backdrop.setContentView_(glass)
            material = cls(window, backdrop, glass, appkit)
            material.set_dark(dark)
            # The Cocoa Qt plugin uses its own content view for window geometry and input.
            # A child window follows it without reparenting that view or diffusing Qt content.
            window.setHasShadow_(False)
            window.addChildWindow_ordered_(backdrop, appkit.NSWindowBelow)
            backdrop.orderWindow_relativeTo_(appkit.NSWindowBelow, window.windowNumber())
        except (objc.error, AttributeError, RuntimeError):
            if material is not None:
                material.detach()
            elif backdrop is not None:
                backdrop.close()
            logging.getLogger(__name__).debug("Could not attach AppKit Liquid Glass", exc_info=True)
            return None
        return material

    def _resize(self, _notification) -> None:
        self._backdrop.setFrame_display_(self._window.frame(), True)

    def sync_level(self) -> None:
        self._backdrop.setLevel_(self._window.level())

    def set_dark(self, dark: bool) -> None:
        name = self._appkit.NSAppearanceNameDarkAqua if dark else self._appkit.NSAppearanceNameAqua
        appearance = self._appkit.NSAppearance.appearanceNamed_(name)
        self._backdrop.setAppearance_(appearance)

    def detach(self) -> None:
        self._center.removeObserver_(self._observer)
        self._window.removeChildWindow_(self._backdrop)
        self._backdrop.close()
        self._backdrop.setContentView_(None)
        self._window.setHasShadow_(self._had_shadow)
