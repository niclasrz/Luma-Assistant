"""A passive AppKit status island. All calls run on the existing Qt GUI thread."""

from __future__ import annotations

import logging
from collections.abc import Callable
from functools import cache
from importlib import import_module
from math import ceil

from PySide6.QtCore import QSettings, QTimer
from PySide6.QtGui import QGuiApplication, QPalette
from PySide6.QtWidgets import QApplication, QWidget

from luma.gui.continuous_corners import continuous_rect
from luma.gui.display_options import system_display_options, watch_display_options
from luma.gui.macos_playback import PlaybackView
from luma.gui.notch_geometry import Placement, Rect, place_island
from luma.gui.status_pill import (
    ERROR_STATES,
    MAX_LINES,
    Indication,
    Presentation,
    Status,
    island_without_notch,
)
from luma.paths import resource_path
from luma.playback import COLLAPSE

AppKit = import_module("AppKit")
objc = import_module("objc")
_LOGGER = logging.getLogger(__name__)
_NATIVE_ERRORS = (objc.error, ImportError, AttributeError, RuntimeError, TypeError, ValueError, KeyError)

_LUMA_BLUE = (0.32, 0.62, 1.0)
_SUCCESS = frozenset({Status.READY, Status.CONVERTED, Status.DONE, Status.RESULT, Status.FILES_FOUND, Status.EVENTS,
                      Status.NEXT_EVENT, Status.BATTERY, Status.AUTOMATION, Status.AWAKE})
_FONT_SIZE = 12.5
# Leading inset, indicator, gap and trailing inset around the caption.
_CHROME = 16 + 8 + 9 + 18
_BODY_INSET = 17
_MAX_DETAIL_LINES = MAX_LINES
# Height of the row of buttons under a question.
_ACTIONS_ROW = 32
_TEXT_INSET = 8


def _rect(value) -> Rect:
    return Rect(value.origin.x, value.origin.y, value.size.width, value.size.height)


def _native(rect: Rect):
    return AppKit.NSMakeRect(rect.x, rect.y, rect.width, rect.height)


@cache
def _quartz():
    return import_module("Quartz")


def _window_covers_screen(screen) -> bool:
    """Check fullscreen on this display, excluding windows fitted to the work area."""
    app = AppKit.NSApplication.sharedApplication()
    if any(window.isVisible() and window.isOnActiveSpace() and window.screen() == screen
           and window.styleMask() & AppKit.NSWindowStyleMaskFullScreen for window in app.windows()):
        return True
    quartz = _quartz()
    display = screen.deviceDescription().get("NSScreenNumber")
    if display is None:
        return False
    bounds = _rect(quartz.CGDisplayBounds(display))
    frame, visible = _rect(screen.frame()), _rect(screen.visibleFrame())
    work_area = Rect(bounds.x + visible.x - frame.x, bounds.y + frame.top - visible.top,
                     visible.width, visible.height)
    windows = quartz.CGWindowListCopyWindowInfo(
        quartz.kCGWindowListOptionOnScreenOnly | quartz.kCGWindowListExcludeDesktopElements,
        quartz.kCGNullWindowID,
    )
    for item in windows or ():
        if item.get(quartz.kCGWindowLayer) != 0:
            continue
        box = item.get(quartz.kCGWindowBounds)
        if box is None:
            continue
        window = Rect(box["X"], box["Y"], box["Width"], box["Height"])
        if window.matches(bounds) and not window.matches(work_area):
            return True
    return False


@cache
@cache
def _caption_font():
    name = "Geist-SemiBold"
    try:
        core_text = import_module("CoreText")
        for style in ("Regular", "SemiBold"):
            path = resource_path("assets", "geist", f"Geist-{style}.ttf")
            url = AppKit.NSURL.fileURLWithPath_(str(path))
            core_text.CTFontManagerRegisterFontsForURL(url, core_text.kCTFontManagerScopeProcess, None)
    except (ImportError, AttributeError, RuntimeError):
        pass
    return AppKit.NSFont.fontWithName_size_(name, _FONT_SIZE) or AppKit.NSFont.systemFontOfSize_weight_(
        _FONT_SIZE, AppKit.NSFontWeightMedium,
    )


def _attributed(text: str):
    return AppKit.NSAttributedString.alloc().initWithString_attributes_(
        text, {AppKit.NSFontAttributeName: _caption_font()},
    )


def caption_width(text: str) -> float:
    return float(_attributed(text).size().width)


def _measure_detail(text: str, width: float) -> float:
    measured = _attributed(text).boundingRectWithSize_options_(
        AppKit.NSMakeSize(max(1, width), 10_000), AppKit.NSStringDrawingUsesLineFragmentOrigin
        | AppKit.NSStringDrawingUsesFontLeading,
    )
    return float(ceil(measured.size.height) + 5)


def _detail_layout(text: str, width: float) -> tuple[str, float]:
    if not text or width <= 0:
        return "", 0.0
    width = max(1, width - _TEXT_INSET)
    font = _caption_font()
    line_height = ceil(font.ascender() - font.descender() + font.leading()) + 2
    maximum = line_height * _MAX_DETAIL_LINES + 5
    height = _measure_detail(text, width)
    if height <= maximum:
        return text, max(line_height + 5, height)
    lower, upper = 0, len(text)
    while lower + 1 < upper:
        middle = (lower + upper) // 2
        if _measure_detail(text[:middle].rstrip() + "…", width) <= maximum:
            lower = middle
        else:
            upper = middle
    trimmed = text[:lower].rstrip() + "…"
    return trimmed, min(maximum, _measure_detail(trimmed, width))


def _fill_continuous_body(width: float, height: float) -> None:
    path = AppKit.NSBezierPath.bezierPath()
    continuous_rect(
        path, 0, 0, width, height, min(21, height / 2),
        move=lambda p, x, y: p.moveToPoint_((x, height - y)),
        line=lambda p, x, y: p.lineToPoint_((x, height - y)),
        cubic=lambda p, x1, y1, x2, y2, x, y: p.curveToPoint_controlPoint1_controlPoint2_(
            (x, height - y), (x1, height - y1), (x2, height - y2),
        ),
        close=lambda p: p.closePath(),
    )
    path.fill()


class LumaNotchPanel(AppKit.NSPanel):
    def canBecomeKeyWindow(self):
        return False

    def canBecomeMainWindow(self):
        return False


class LumaIslandButton(AppKit.NSButton):
    """The island never becomes key, so its buttons must take the first click."""

    def acceptsFirstMouse_(self, _event):
        return True


class _ActionTarget(AppKit.NSObject):
    def initWithCallback_(self, callback):
        target = objc.super(_ActionTarget, self).init()
        if target is None:
            return None
        target._callback = callback
        return target

    def pressed_(self, sender):
        self._callback(str(sender.title()))


class LumaIslandView(AppKit.NSView):
    """Draw a black island that continues the hardware notch into a rounded body below the menu bar."""

    band_x = 0.0
    band_width = 0.0

    def isOpaque(self):
        return False

    band_height = 0.0
    band_screen_x = 0.0

    def drawRect_(self, _dirty):
        bounds = self.bounds()
        width, height = bounds.size.width, bounds.size.height
        body = max(0.0, height - self.band_height)
        AppKit.NSColor.blackColor().setFill()
        if body > 0:
            _fill_continuous_body(width, body)
        if self.band_width > 0 and self.band_height > 0:
            window = self.window()
            left = self.band_screen_x - window.frame().origin.x if window is not None else self.band_x
            AppKit.NSBezierPath.fillRect_(
                AppKit.NSMakeRect(left, max(0, body - 2), self.band_width, self.band_height + 2),
            )


class MacNotch:
    def __init__(self, anchor: QWidget, settings: QSettings, refresh: Callable[[], None]) -> None:
        self.anchor = anchor
        self.settings = settings
        self._refresh = refresh
        self._panel = None
        self._material = None
        self._label = None
        self._accents = ()
        self._detail = None
        self._dot = None
        self._buttons: list = []
        self._button_titles: tuple[str, ...] = ()
        # Set by StatusPill; receives the title of the button the user pressed.
        self.on_action: Callable[[str], None] | None = None
        self.on_seek: Callable[[float], None] | None = None
        self.on_suspend: Callable[[bool], None] | None = None
        self._action_target = _ActionTarget.alloc().initWithCallback_(self._pressed)
        self._playback: PlaybackView | None = None
        self._playback_body = 0.
        self._playback_expanded = False
        self._away_ticks = 0
        self._pointer = QTimer(anchor)
        self._pointer.setInterval(120)
        self._pointer.timeout.connect(self._media_mouse)
        self._style: tuple[bool, bool, bool] | None = None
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
        self._transition = 0
        self._target: Placement | None = None
        self._target_screen = None
        self._session_active = True
        self._screens_awake = True
        self._failure: tuple[str, str] | None = None
        workspace = AppKit.NSWorkspace.sharedWorkspace().notificationCenter()
        self._observe(AppKit.NSNotificationCenter.defaultCenter(), AppKit.NSApplicationDidChangeScreenParametersNotification,
                      self._refresh)
        self._observe(workspace, AppKit.NSWorkspaceActiveSpaceDidChangeNotification, self._refresh)
        self._observe(workspace, AppKit.NSWorkspaceDidActivateApplicationNotification, self._refresh)
        self._observe(workspace, AppKit.NSWorkspaceScreensDidSleepNotification, lambda: self._set_screens_awake(False))
        self._observe(workspace, AppKit.NSWorkspaceScreensDidWakeNotification, lambda: self._set_screens_awake(True))
        self._observe(workspace, AppKit.NSWorkspaceSessionDidResignActiveNotification, lambda: self._set_session_active(False))
        self._observe(workspace, AppKit.NSWorkspaceSessionDidBecomeActiveNotification, lambda: self._set_session_active(True))

    def _pressed(self, title: str) -> None:
        if self.on_action is not None:
            self.on_action(title)

    def _seek(self, value: float) -> None:
        if self.on_seek is not None:
            self.on_seek(value)

    def _media_mouse(self) -> None:
        panel = self._panel
        if panel is not None and self._playback_body:
            point = panel.mouseLocationOutsideOfEventStream()
            frame = panel.frame()
            body = min(self._playback_body, frame.size.height)
            ignored = not (0 <= point.y < body and 0 <= point.x < frame.size.width)
            if bool(panel.ignoresMouseEvents()) != ignored:
                panel.setIgnoresMouseEvents_(ignored)
            self._away_ticks = self._away_ticks + 1 if ignored and self._playback_expanded else 0
            if self._away_ticks == 10:
                self._pressed(COLLAPSE)

    def _observe(self, center, name, callback: Callable[[], None]) -> None:
        observer = center.addObserverForName_object_queue_usingBlock_(
            name, None, AppKit.NSOperationQueue.mainQueue(), lambda _event: callback(),
        )
        self._observers.append((center, observer))

    def _screen_changed(self, _screen) -> None:
        self._refresh()

    def _palette_changed(self, _palette) -> None:
        self._refresh()

    def _set_screens_awake(self, awake: bool) -> None:
        self._screens_awake = awake
        if self.on_suspend is not None:
            self.on_suspend(not (awake and self._session_active))
        self._refresh()

    def _set_session_active(self, active: bool) -> None:
        self._session_active = active
        if self.on_suspend is not None:
            self.on_suspend(not (active and self._screens_awake))
        self._refresh()

    def _report_failure(self, stage: str, error: Exception) -> None:
        failure = stage, type(error).__name__
        if self._failure != failure:
            _LOGGER.warning("Dynamic Island %s failed (%s)", *failure)
            self._failure = failure

    def _check_cover(self) -> None:
        try:
            screen = self._screen()
            panel = self._panel
            if (screen is None or screen != self._target_screen or panel is None or not panel.isVisible()
                    or not panel.isOnActiveSpace() or _window_covers_screen(screen)):
                self._refresh()
        except _NATIVE_ERRORS as error:
            self._report_failure("visibility check", error)
            self._refresh()

    def _screen(self):
        screens = AppKit.NSScreen.screens()
        if not island_without_notch(self.settings):
            # An explicit external-display opt-out can still use a connected MacBook notch.
            screens = [screen for screen in screens if screen.safeAreaInsets().top > 0]
        if not screens:
            return None
        point = self.anchor.frameGeometry().center()
        quartz = _quartz()
        # Qt and Quartz use the top-left desktop origin. AppKit uses the bottom-left origin.
        for screen in screens:
            display = screen.deviceDescription().get("NSScreenNumber")
            if display is not None and quartz.CGRectContainsPoint(quartz.CGDisplayBounds(display), (point.x(), point.y())):
                return screen
        return screens[0]

    def _placement(self, screen, indication: Indication) -> Placement | None:
        insets = screen.safeAreaInsets()
        options = {
            "safe_left": insets.left, "safe_right": insets.right, "safe_bottom": insets.bottom,
            "without_notch": island_without_notch(self.settings),
        }
        frame, visible = _rect(screen.frame()), _rect(screen.visibleFrame())
        left, right = _rect(screen.auxiliaryTopLeftArea()), _rect(screen.auxiliaryTopRightArea())
        if indication.playback is not None:
            media = indication.playback
            width = min(356, max(248, caption_width(media.title) + 112)) if indication.expanded else max(
                154, caption_width(f"{media.state} · {media.source}") + 88,
            )
            return place_island(frame, visible, insets.top, left, right, content_width=width,
                                content_height=108 if indication.expanded else 32, **options)
        detail = indication.detail
        width = caption_width(indication.title) + _CHROME + _TEXT_INSET
        if detail:
            lines = max(caption_width(line) for line in detail.splitlines())
            cap = min(460, max(240, visible.width * 0.42))
            width = max(width, min(lines + 2 * _BODY_INSET + _TEXT_INSET, cap))
        row = _ACTIONS_ROW if indication.actions else 0
        if row:
            actions_width = sum(max(55, caption_width(label) + 30) for label in indication.actions)
            width = max(width, 320, actions_width + 2 * _BODY_INSET + 10)
        base = place_island(frame, visible, insets.top, left, right, content_width=width, **options)
        if base is None or not (detail or row):
            return base
        # The island grows with the text, one to three lines, then the buttons.
        _, height = _detail_layout(detail, base.frame.width - 2 * _BODY_INSET)
        return place_island(
            frame, visible, insets.top, left, right, content_width=width,
            content_height=38 + height + row, **options,
        ) or base

    def present(self, indication: Indication) -> bool:
        with objc.autorelease_pool():
            return self._present(indication)

    def _present(self, indication: Indication) -> bool:
        try:
            if not self._session_active or not self._screens_awake:
                self._hide_now()
                return False
            screen = self._screen()
            if screen is None:
                self._hide_now()
                return False
            placement = self._placement(screen, indication)
            if placement is None or _window_covers_screen(screen):
                self._hide_now()
                return False
            panel = self._panel if self._panel is not None else self._create_panel(placement)
            if panel is None:
                raise RuntimeError("AppKit did not create a status panel")
            self._transition += 1
            self._apply_material(placement)
            self._indicate(indication)
            if isinstance(self._material, LumaIslandView):
                self._material.band_x, self._material.band_width = placement.band_x, placement.band_width
                self._material.band_screen_x = placement.frame.x + placement.band_x
                self._material.band_height = placement.frame.height - placement.body_height
                self._material.setNeedsDisplay_(True)
            appearing = not panel.isVisible() or not panel.isOnActiveSpace()
            target = _native(placement.frame)
            if appearing:
                panel.setFrame_display_(target, False)
                panel.setAlphaValue_(0.0)
                panel.orderFrontRegardless()
            elif self._target_screen != screen:
                panel.setFrame_display_(target, True)

            def change() -> None:
                if self._target != placement and not appearing:
                    panel.animator().setFrame_display_(target, True)
                panel.animator().setAlphaValue_(1.0)
            self._animate(change)
            self._target = placement
            self._target_screen = screen
            self._layout(indication, placement)
            visible = bool(panel.isVisible() and panel.isOnActiveSpace())
            if visible and not self._cover_check.isActive():
                self._cover_check.start()
            self._failure = None
            return visible
        except _NATIVE_ERRORS as error:
            self._report_failure("presentation", error)
            self._hide_now()
            return False

    def _layout(self, indication: Indication, placement: Placement) -> None:
        assert self._label is not None and self._detail is not None and self._dot is not None
        body, width = placement.body_height, placement.frame.width
        accents = (indication.expanded if indication.playback is not None
                   else indication.presentation is not Presentation.COMPACT) and body >= 48
        for view, left in zip(self._accents, (10.0, width - 11.5), strict=True):
            view.setFrame_(AppKit.NSMakeRect(left, (body - 11) / 2, 1.5, 11))
            view.setHidden_(not accents)
        if indication.playback is not None:
            for view in (self._label, self._detail, self._dot):
                view.setHidden_(True)
            self._layout_actions((), width)
            if self._playback is None:
                self._playback = PlaybackView(self._label.superview(), LumaIslandButton, _caption_font(),
                                              self._pressed, self._seek)
            self._playback.layout(indication, width, body, placement.notched)
            if self._panel is not None:
                self._panel.setAccessibilityLabel_(f"{indication.playback.state}: {indication.playback.title}")
                self._playback_body = body
                if self._playback_expanded != indication.expanded:
                    self._away_ticks = 0
                self._playback_expanded = indication.expanded
                self._media_mouse()
                if not self._pointer.isActive():
                    self._pointer.start()
            return
        self._playback_body = 0
        self._playback_expanded = False
        self._pointer.stop()
        if self._playback is not None:
            self._playback.root.setHidden_(True)
        self._label.setHidden_(False)
        self._dot.setHidden_(False)
        expanded = indication.presentation is not Presentation.COMPACT and body >= 48
        baseline = body - 22 if expanded else body / 2
        self._label.setStringValue_(indication.title)
        self._label.setAlignment_(AppKit.NSTextAlignmentLeft if expanded else AppKit.NSTextAlignmentCenter)
        self._label.setFrame_(AppKit.NSMakeRect(33, baseline - 9, max(0, width - _CHROME + 2), 18))
        self._dot.setFrameOrigin_((16, baseline - 4))
        self._detail.setHidden_(not expanded)
        detail_width = width - 2 * _BODY_INSET
        text, _ = _detail_layout(indication.detail, detail_width) if expanded else ("", 0)
        self._detail.setStringValue_(text)
        actions = indication.actions if expanded else ()
        row = _ACTIONS_ROW if actions else 0
        if expanded:
            detail_height = max(0, body - 36 - row)
            self._detail.setFrame_(AppKit.NSMakeRect(_BODY_INSET, 7 + row, detail_width, detail_height))
        self._layout_actions(actions, width)
        panel = self._panel
        if panel is not None:
            # Clicks pass through to the app below unless the island asks a question.
            panel.setIgnoresMouseEvents_(not actions)
            panel.setAccessibilityLabel_(" · ".join(part for part in (indication.title, indication.detail) if part))

    def _layout_actions(self, actions: tuple[str, ...], width: float) -> None:
        assert self._label is not None
        if actions != self._button_titles:
            for button in self._buttons:
                button.removeFromSuperview()
            self._buttons = []
            content = self._label.superview()
            for index, title in enumerate(actions):
                button = LumaIslandButton.buttonWithTitle_target_action_(title, self._action_target, "pressed:")
                button.setBezelStyle_(AppKit.NSBezelStylePush)
                button.setControlSize_(AppKit.NSControlSizeSmall)
                button.setFont_(_caption_font())
                if index == 0:
                    # The first action is the one the question proposes.
                    button.setBezelColor_(AppKit.NSColor.colorWithSRGBRed_green_blue_alpha_(*_LUMA_BLUE, 1.0))
                button.setAccessibilityLabel_(title)
                content.addSubview_(button)
                self._buttons.append(button)
            self._button_titles = actions
        # The proposed action sits on the right, as in macOS dialogs.
        right = width - _BODY_INSET + 6
        for button in self._buttons:
            button.sizeToFit()
            size = button.frame().size
            right -= size.width
            button.setFrameOrigin_((right, 6))
            right -= 4

    def _hide_now(self) -> None:
        """Hide without a fade, for fullscreen apps, Space changes and missing screens."""
        self._cover_check.stop()
        self._pointer.stop()
        self._transition += 1
        self._target = None
        self._target_screen = None
        if self._panel is not None and self._panel.isVisible():
            self._panel.setAlphaValue_(0.0)
            self._panel.orderOut_(None)

    def _animate(self, change: Callable[[], object], done: Callable[[], None] | None = None) -> None:
        if system_display_options().reduce_motion:
            AppKit.NSAnimationContext.beginGrouping()
            AppKit.NSAnimationContext.currentContext().setDuration_(0)
            change()
            AppKit.NSAnimationContext.endGrouping()
            if done is not None:
                done()
            return

        def group(context) -> None:
            context.setDuration_(0.24)
            context.setTimingFunction_(
                _quartz().CAMediaTimingFunction.functionWithName_(_quartz().kCAMediaTimingFunctionEaseInEaseOut),
            )
            change()

        AppKit.NSAnimationContext.runAnimationGroup_completionHandler_(group, done)

    def _indicate(self, indication: Indication) -> None:
        assert self._dot is not None
        layer = self._dot.layer()
        if indication.active:
            color = AppKit.NSColor.colorWithSRGBRed_green_blue_alpha_(*_LUMA_BLUE, 1.0)
        elif indication.status in ERROR_STATES:
            color = AppKit.NSColor.systemOrangeColor()
        elif indication.status in _SUCCESS:
            color = AppKit.NSColor.systemGreenColor()
        else:
            color = AppKit.NSColor.secondaryLabelColor()
        layer.setBackgroundColor_(color.CGColor())
        layer.removeAnimationForKey_("pulse")
        if indication.active and not system_display_options().reduce_motion:
            # Core Animation runs the pulse without waking the Python process.
            pulse = _quartz().CABasicAnimation.animationWithKeyPath_("opacity")
            pulse.setFromValue_(1.0)
            pulse.setToValue_(0.35)
            pulse.setDuration_(0.9)
            pulse.setAutoreverses_(True)
            pulse.setRepeatCount_(float("inf"))
            layer.addAnimation_forKey_(pulse, "pulse")

    def _create_panel(self, placement: Placement):
        flags = AppKit.NSWindowStyleMaskBorderless | AppKit.NSWindowStyleMaskNonactivatingPanel
        panel = LumaNotchPanel.alloc().initWithContentRect_styleMask_backing_defer_(
            _native(placement.frame), flags, AppKit.NSBackingStoreBuffered, False,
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
        panel.setTitle_("Luma status")
        panel.setAnimationBehavior_(AppKit.NSWindowAnimationBehaviorNone)
        panel.setCollectionBehavior_(
            AppKit.NSWindowCollectionBehaviorFullScreenNone | AppKit.NSWindowCollectionBehaviorCanJoinAllSpaces
            | AppKit.NSWindowCollectionBehaviorIgnoresCycle,
        )
        self._panel = panel
        return panel

    def _apply_material(self, placement: Placement) -> None:
        panel = self._panel
        assert panel is not None
        options = system_display_options()
        mode = self.settings.value("command_center_theme", "System", type=str)
        dark = mode == "Dark" or (
            mode == "System" and QApplication.palette().color(QPalette.ColorRole.Window).lightness() < 128
        )
        opaque = options.reduce_transparency or options.high_contrast
        notched = placement.notched
        # The island merges with the black notch above the menu bar.
        panel.setLevel_(AppKit.NSStatusWindowLevel if notched else AppKit.NSFloatingWindowLevel)
        if self._style == (dark, opaque, notched):
            if self._material is not None and hasattr(self._material, "setCornerRadius_"):
                self._material.setCornerRadius_(min(21, placement.body_height / 2))
            return
        name = AppKit.NSAppearanceNameDarkAqua if dark or notched else AppKit.NSAppearanceNameAqua
        panel.setAppearance_(AppKit.NSAppearance.appearanceNamed_(name))
        frame = placement.frame
        bounds = AppKit.NSMakeRect(0, 0, frame.width, frame.height)
        sizing = AppKit.NSViewWidthSizable | AppKit.NSViewHeightSizable
        glass = getattr(AppKit, "NSGlassEffectView", None)
        if notched:
            material = content = LumaIslandView.alloc().initWithFrame_(bounds)
            material.setLayerContentsRedrawPolicy_(AppKit.NSViewLayerContentsRedrawDuringViewResize)
            material.setWantsLayer_(True)
        elif not opaque and glass is not None:
            material = glass.alloc().initWithFrame_(bounds)
            material.setCornerRadius_(min(21, placement.body_height / 2))
            material.setStyle_(AppKit.NSGlassEffectViewStyleRegular)
            material.setEffectIsInteractive_(False)
            content = AppKit.NSView.alloc().initWithFrame_(bounds)
            content.setAutoresizingMask_(sizing)
            material.setContentView_(content)
        else:
            kind = AppKit.NSView if opaque else AppKit.NSVisualEffectView
            material = content = kind.alloc().initWithFrame_(bounds)
            material.setWantsLayer_(True)
            material.layer().setCornerRadius_(min(21, placement.body_height / 2))
            if hasattr(material.layer(), "setCornerCurve_"):
                material.layer().setCornerCurve_("continuous")
            material.layer().setMasksToBounds_(True)
            if opaque:
                fill = AppKit.NSColor.colorWithWhite_alpha_(0.09 if dark else 0.99, 1)
                material.layer().setBackgroundColor_(fill.CGColor())
            else:
                material.setMaterial_(AppKit.NSVisualEffectMaterialHUDWindow)
                material.setBlendingMode_(AppKit.NSVisualEffectBlendingModeBehindWindow)
                material.setState_(AppKit.NSVisualEffectStateActive)
        material.setAutoresizingMask_(sizing)
        body = placement.body_height
        accents = []
        for _ in range(2):
            accent = AppKit.NSView.alloc().initWithFrame_(AppKit.NSZeroRect)
            accent.setWantsLayer_(True)
            tint = AppKit.NSColor.colorWithWhite_alpha_(1 if notched or dark else 0, 0.24 if opaque else 0.17)
            accent.layer().setBackgroundColor_(tint.CGColor())
            accent.layer().setCornerRadius_(0.75)
            accent.setAccessibilityElement_(False)
            content.addSubview_(accent)
            accents.append(accent)
        self._accents = tuple(accents)
        label = AppKit.NSTextField.labelWithString_("")
        label.setFont_(_caption_font())
        label.setTextColor_(AppKit.NSColor.whiteColor() if notched else AppKit.NSColor.labelColor())
        label.setAlignment_(AppKit.NSTextAlignmentCenter)
        label.setLineBreakMode_(AppKit.NSLineBreakByTruncatingTail)
        label.setFrame_(AppKit.NSMakeRect(33, body / 2 - 9, frame.width - 51, 18))
        detail = AppKit.NSTextField.wrappingLabelWithString_("")
        detail.setFont_(_caption_font())
        detail.setTextColor_(AppKit.NSColor.whiteColor() if notched else AppKit.NSColor.labelColor())
        detail.setMaximumNumberOfLines_(_MAX_DETAIL_LINES)
        detail.setLineBreakMode_(AppKit.NSLineBreakByWordWrapping)
        detail.cell().setUsesSingleLineMode_(False)
        detail.cell().setWraps_(True)
        dot = AppKit.NSView.alloc().initWithFrame_(AppKit.NSMakeRect(16, body / 2 - 4, 8, 8))
        dot.setWantsLayer_(True)
        dot.layer().setCornerRadius_(4)
        content.addSubview_(label)
        content.addSubview_(detail)
        content.addSubview_(dot)
        panel.setContentView_(material)
        self._material, self._label, self._detail, self._dot = material, label, detail, dot
        self._playback = None
        self._style = (dark, opaque, notched)
        # Buttons belonged to the previous content view.
        self._buttons, self._button_titles = [], ()

    def hide(self) -> None:
        self._cover_check.stop()
        self._pointer.stop()
        panel = self._panel
        if panel is None:
            return
        # Clicks reach the app below as soon as the island starts to fade, including its buttons.
        panel.setIgnoresMouseEvents_(True)
        if not panel.isVisible():
            return

        self._transition += 1
        transition = self._transition

        def gone() -> None:
            if self._transition == transition and self._panel is panel:
                panel.orderOut_(None)
                self._target = None

        self._animate(lambda: panel.animator().setAlphaValue_(0.0), gone)

    def close(self) -> None:
        self._cover_check.stop()
        self._cover_check.deleteLater()
        self._pointer.stop()
        self._pointer.deleteLater()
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
            self._panel.orderOut_(None)
            self._panel.close()
            self._panel.setContentView_(None)
            self._panel = self._material = self._label = self._detail = self._dot = None
            self._accents = ()
        self._buttons, self._button_titles = [], ()
        self.on_action = None
        self.on_seek = self.on_suspend = None
        self._playback = None
        self._style = None
