"""A passive AppKit overlay. All calls run on the existing Qt GUI thread."""

from __future__ import annotations

from collections.abc import Callable
from functools import cache
from importlib import import_module

from PySide6.QtCore import QSettings, QTimer
from PySide6.QtGui import QGuiApplication, QPalette
from PySide6.QtWidgets import QApplication, QWidget

from luma.gui.display_options import system_display_options, watch_display_options
from luma.gui.notch_geometry import Rect, place_pill
from luma.gui.status_pill import PILL_WITHOUT_NOTCH, Indication, Status
from luma.paths import resource_path

AppKit = import_module("AppKit")
objc = import_module("objc")


def _rect(value) -> Rect:
    return Rect(value.origin.x, value.origin.y, value.size.width, value.size.height)


def _native(rect: Rect):
    return AppKit.NSMakeRect(rect.x, rect.y, rect.width, rect.height)


@cache
def _quartz():
    return import_module("Quartz")


def _window_covers_screen(screen) -> bool:
    """Check public bounds only, including for custom borderless fullscreen."""
    quartz = _quartz()
    display = screen.deviceDescription().get("NSScreenNumber")
    if display is None:
        return True
    bounds = _rect(quartz.CGDisplayBounds(display))
    if not bounds.valid:
        return True
    windows = quartz.CGWindowListCopyWindowInfo(
        quartz.kCGWindowListOptionOnScreenOnly | quartz.kCGWindowListExcludeDesktopElements,
        quartz.kCGNullWindowID,
    )
    if windows is None:
        return True
    for item in windows:
        if item.get(quartz.kCGWindowLayer) != 0:
            continue
        box = item.get(quartz.kCGWindowBounds)
        if box is None:
            return True
        window = Rect(box["X"], box["Y"], box["Width"], box["Height"])
        if window.covers(bounds, slop=1):
            return True
    return False


@cache
def _caption_font():
    name = "Geist-SemiBold"
    try:
        core_text = import_module("CoreText")
        path = resource_path("assets", "geist", "Geist-SemiBold.ttf")
        url = AppKit.NSURL.fileURLWithPath_(str(path))
        core_text.CTFontManagerRegisterFontsForURL(url, core_text.kCTFontManagerScopeProcess, None)
    except (ImportError, AttributeError, RuntimeError):
        pass
    return AppKit.NSFont.fontWithName_size_(name, 12) or AppKit.NSFont.systemFontOfSize_weight_(
        12, AppKit.NSFontWeightMedium,
    )


class LumaNotchPanel(AppKit.NSPanel):
    def canBecomeKeyWindow(self):
        return False

    def canBecomeMainWindow(self):
        return False


class MacNotch:
    def __init__(
        self, anchor: QWidget, settings: QSettings, refresh: Callable[[], None], clear: Callable[[], None],
    ) -> None:
        self.anchor = anchor
        self.settings = settings
        self._refresh = refresh
        self._clear = clear
        self._panel = None
        self._material = None
        self._label = None
        self._dot = None
        self._style: tuple[bool, bool] | None = None
        self._cover_check = QTimer(anchor)
        self._cover_check.setInterval(500)
        self._cover_check.timeout.connect(self._check_cover)
        self._stop_display_options = watch_display_options(self._refresh)
        self._qt_window = anchor.windowHandle()
        if self._qt_window is not None:
            self._qt_window.screenChanged.connect(self._screen_changed)
        app = QGuiApplication.instance()
        self._application = app if isinstance(app, QGuiApplication) else None
        if self._application is not None:
            self._application.paletteChanged.connect(self._palette_changed)
        self._observers = []
        workspace = AppKit.NSWorkspace.sharedWorkspace().notificationCenter()
        self._observe(AppKit.NSNotificationCenter.defaultCenter(), AppKit.NSApplicationDidChangeScreenParametersNotification,
                      self._clear)
        for name in (
            AppKit.NSWorkspaceActiveSpaceDidChangeNotification, AppKit.NSWorkspaceScreensDidSleepNotification,
            AppKit.NSWorkspaceSessionDidResignActiveNotification,
        ):
            self._observe(workspace, name, self._clear)
        self._observe(workspace, AppKit.NSWorkspaceDidActivateApplicationNotification, self._foreground_changed)

    def _observe(self, center, name, callback: Callable[[], None]) -> None:
        observer = center.addObserverForName_object_queue_usingBlock_(
            name, None, AppKit.NSOperationQueue.mainQueue(), lambda _event: callback(),
        )
        self._observers.append((center, observer))

    def _screen_changed(self, _screen) -> None:
        self._clear()

    def _palette_changed(self, _palette) -> None:
        self._refresh()

    def _foreground_changed(self) -> None:
        if self._panel is not None and self._panel.isVisible():
            self._refresh()

    def _check_cover(self) -> None:
        # Some apps resize into borderless fullscreen without activating or
        # changing Spaces. Check only while the indicator is already visible.
        if self._panel is None or not self._panel.isVisible():
            self._cover_check.stop()
            return
        try:
            screen = self._screen()
            if screen is None or not self._panel.isOnActiveSpace() or _window_covers_screen(screen):
                self._clear()
        except (objc.error, AttributeError, RuntimeError, TypeError, ValueError, KeyError):
            self._clear()

    def _screen(self):
        # Treat the native Qt handle as an NSView, as the existing glass bridge does.
        if not self.anchor.isVisible():
            return None
        window = objc.objc_object(c_void_p=int(self.anchor.winId())).window()
        if window is None or not window.isOnActiveSpace():
            return None
        return window.screen()

    def present(self, indication: Indication) -> bool:
        try:
            screen = self._screen()
            if screen is None:
                self.hide()
                return False
            insets = screen.safeAreaInsets()
            placement = place_pill(
                _rect(screen.frame()), _rect(screen.visibleFrame()), insets.top,
                _rect(screen.auxiliaryTopLeftArea()), _rect(screen.auxiliaryTopRightArea()),
                safe_left=insets.left, safe_right=insets.right, safe_bottom=insets.bottom,
                without_notch=self.settings.value(PILL_WITHOUT_NOTCH, False, type=bool) is True,
            )
            if placement is None or _window_covers_screen(screen):
                self.hide()
                return False
            panel = self._panel
            if panel is None:
                panel = self._create_panel(placement)
            if panel is None or not panel.isOnActiveSpace():
                self.hide()
                return False
            self._apply_material()
            assert self._label is not None and self._dot is not None
            self._label.setStringValue_(indication.label)
            color = {
                Status.WAKE: AppKit.NSColor.systemBlueColor,
                Status.LISTENING: AppKit.NSColor.systemBlueColor,
                Status.LISTENING_AFTER_WAKE: AppKit.NSColor.systemBlueColor,
                Status.ERROR: AppKit.NSColor.systemOrangeColor,
            }.get(indication.status, AppKit.NSColor.secondaryLabelColor)()
            self._dot.layer().setBackgroundColor_(color.CGColor())
            if _rect(panel.frame()) != placement:
                panel.setFrame_display_(_native(placement), True)
            if not panel.isVisible():
                panel.orderFrontRegardless()
            visible = bool(panel.isVisible())
            if visible and not self._cover_check.isActive():
                self._cover_check.start()
            return visible
        except (objc.error, AttributeError, RuntimeError, TypeError, ValueError, KeyError):
            self.hide()
            return False

    def _create_panel(self, placement: Rect):
        flags = AppKit.NSWindowStyleMaskBorderless | AppKit.NSWindowStyleMaskNonactivatingPanel
        panel = LumaNotchPanel.alloc().initWithContentRect_styleMask_backing_defer_(
            _native(placement), flags, AppKit.NSBackingStoreBuffered, False,
        )
        if panel is None:
            return None
        panel.setReleasedWhenClosed_(False)
        panel.setOpaque_(False)
        panel.setBackgroundColor_(AppKit.NSColor.clearColor())
        panel.setHasShadow_(False)
        panel.setHidesOnDeactivate_(False)
        panel.setIgnoresMouseEvents_(True)
        panel.setExcludedFromWindowsMenu_(True)
        panel.setLevel_(AppKit.NSFloatingWindowLevel)
        panel.setAnimationBehavior_(AppKit.NSWindowAnimationBehaviorNone)
        panel.setCollectionBehavior_(
            AppKit.NSWindowCollectionBehaviorFullScreenNone | AppKit.NSWindowCollectionBehaviorTransient
            | AppKit.NSWindowCollectionBehaviorIgnoresCycle,
        )
        self._panel = panel
        return panel

    def _apply_material(self) -> None:
        panel = self._panel
        assert panel is not None
        options = system_display_options()
        mode = self.settings.value("command_center_theme", "System", type=str)
        dark = mode == "Dark" or (
            mode == "System" and QApplication.palette().color(QPalette.ColorRole.Window).lightness() < 128
        )
        opaque = options.reduce_transparency or options.high_contrast
        if self._style == (dark, opaque):
            return
        self._style = (dark, opaque)
        name = AppKit.NSAppearanceNameDarkAqua if dark else AppKit.NSAppearanceNameAqua
        panel.setAppearance_(AppKit.NSAppearance.appearanceNamed_(name))
        bounds = AppKit.NSMakeRect(0, 0, panel.frame().size.width, panel.frame().size.height)
        height = bounds.size.height
        glass = getattr(AppKit, "NSGlassEffectView", None)
        if not opaque and glass is not None:
            material = glass.alloc().initWithFrame_(bounds)
            material.setCornerRadius_(height / 2)
            material.setStyle_(AppKit.NSGlassEffectViewStyleRegular)
            material.setEffectIsInteractive_(False)
            content = AppKit.NSView.alloc().initWithFrame_(bounds)
            material.setContentView_(content)
        else:
            kind = AppKit.NSView if opaque else AppKit.NSVisualEffectView
            material = content = kind.alloc().initWithFrame_(bounds)
            material.setWantsLayer_(True)
            material.layer().setCornerRadius_(height / 2)
            material.layer().setMasksToBounds_(True)
            if opaque:
                fill = AppKit.NSColor.colorWithWhite_alpha_(0.09 if dark else 0.99, 1)
                material.layer().setBackgroundColor_(fill.CGColor())
            else:
                material.setMaterial_(AppKit.NSVisualEffectMaterialHUDWindow)
                material.setBlendingMode_(AppKit.NSVisualEffectBlendingModeBehindWindow)
                material.setState_(AppKit.NSVisualEffectStateActive)
        label = AppKit.NSTextField.labelWithString_("")
        label.setFont_(_caption_font())
        label.setTextColor_(AppKit.NSColor.labelColor())
        label.setAlignment_(AppKit.NSTextAlignmentCenter)
        label.setLineBreakMode_(AppKit.NSLineBreakByTruncatingTail)
        label.setFrame_(AppKit.NSMakeRect(23, 7, bounds.size.width - 38, 18))
        dot = AppKit.NSView.alloc().initWithFrame_(AppKit.NSMakeRect(13, height / 2 - 3, 6, 6))
        dot.setWantsLayer_(True)
        dot.layer().setCornerRadius_(3)
        content.addSubview_(label)
        content.addSubview_(dot)
        panel.setContentView_(material)
        self._material, self._label, self._dot = material, label, dot

    def hide(self) -> None:
        self._cover_check.stop()
        if self._panel is not None and self._panel.isVisible():
            self._panel.orderOut_(None)

    def close(self) -> None:
        self._cover_check.stop()
        self._cover_check.deleteLater()
        for center, token in self._observers:
            center.removeObserver_(token)
        self._observers.clear()
        if self._stop_display_options is not None:
            self._stop_display_options()
            self._stop_display_options = None
        if self._qt_window is not None:
            self._qt_window.screenChanged.disconnect(self._screen_changed)
            self._qt_window = None
        if self._application is not None:
            self._application.paletteChanged.disconnect(self._palette_changed)
            self._application = None
        if self._panel is not None:
            self.hide()
            self._panel.close()
            self._panel.setContentView_(None)
            self._panel = self._material = self._label = self._dot = None
        self._style = None
