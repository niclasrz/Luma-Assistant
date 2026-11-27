"""Exercise the real AppKit pill and save only the visible Luma-owned view."""

import os
import time
from importlib import import_module
from pathlib import Path
from typing import TYPE_CHECKING
from unittest.mock import patch

from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication, QWidget

from luma.gui.display_options import DisplayOptions
from luma.gui.notch_geometry import Rect
from luma.gui.status_pill import PILL_ENABLED, PILL_WITHOUT_NOTCH

if TYPE_CHECKING:
    from luma.gui.command_center import CommandCenter
    from luma.gui.window import LumaWindow


def _save_native_view(panel, path: Path) -> bool:
    """Capture AppKit's own view pixels. No desktop, titles or app data enter the image."""
    appkit = import_module("AppKit")
    view = panel.contentView()
    bounds = view.bounds()
    bitmap = view.bitmapImageRepForCachingDisplayInRect_(bounds)
    if bitmap is None:
        return False
    view.cacheDisplayInRect_toBitmapImageRep_(bounds, bitmap)
    data = bitmap.representationUsingType_properties_(appkit.NSBitmapImageFileTypePNG, {})
    return bool(data is not None and data.writeToFile_atomically_(str(path), True))


def macos_notch_smoke(window: "LumaWindow", center: "CommandCenter") -> dict[str, bool]:
    appkit = import_module("AppKit")
    from luma.gui.macos_notch import MacNotch, _rect

    results = {"notch_opt_in": window._notch is None}
    center._save_overlay_option(PILL_WITHOUT_NOTCH, True)
    center._save_overlay_option(PILL_ENABLED, True)
    pill = window._notch
    assert pill is not None and isinstance(pill.renderer, MacNotch)
    renderer = pill.renderer
    app = appkit.NSApplication.sharedApplication()
    screenshots = os.environ.get("LUMA_SMOKE_SCREENSHOTS")
    folder = Path(screenshots).resolve() if screenshots else None
    if folder is not None:
        folder.mkdir(parents=True, exist_ok=True)

    def shown(expected: str, screenshot: str | None = None) -> bool:
        QTest.qWait(60)
        panel, label = renderer._panel, renderer._label
        displayed = bool(panel is not None and panel.isVisible() and label is not None and label.stringValue() == expected)
        if displayed and folder is not None and screenshot is not None:
            displayed = _save_native_view(panel, folder / f"notch-{screenshot}.png")
        return displayed

    center.select(center.chat)
    center.present()
    app.activate()
    QTest.qWait(130)
    key_before = app.keyWindow()
    focus_before = QApplication.focusWidget()
    voice = window.manager
    voice.wake_detected.emit()
    voice.listening_started.emit()
    results["notch_listening"] = shown("Listening · wake word", "01-listening")
    panel = renderer._panel
    screen = renderer._screen()
    assert panel is not None and screen is not None
    frame, visible = _rect(panel.frame()), _rect(screen.visibleFrame())
    results["notch_safe_geometry"] = (
        visible.covers(frame)
        and frame.top <= _rect(screen.frame()).top - screen.safeAreaInsets().top - 8
        and panel.ignoresMouseEvents()
        and not panel.canBecomeKeyWindow() and not panel.canBecomeMainWindow()
    )
    results["notch_focus_preserved"] = app.keyWindow() == key_before and QApplication.focusWidget() == focus_before
    label = renderer._label
    results["notch_native_geist"] = label is not None and label.font().fontName() == "Geist-SemiBold"
    voice.processing_started.emit()
    results["notch_thinking"] = shown("Thinking", "02-thinking")
    voice.result_ready.emit("Synthetic private answer that must stay off the overlay")
    results["notch_safe_success"] = shown("Answer ready", "03-success")
    voice.voice_error.emit("Synthetic path and error that must stay off the overlay")
    results["notch_safe_error"] = shown("Check Luma", "04-error")
    window._return_to_idle()

    center.converter.conversion_progress.emit(0, 4)
    center.converter.conversion_progress.emit(2, 4)
    deadline = time.monotonic() + 1.2
    while renderer._label is not None and renderer._label.stringValue() != "Converting · 2/4" and time.monotonic() < deadline:
        QTest.qWait(12)
    results["notch_conversion_progress"] = shown("Converting · 2/4", "05-converting")
    center.converter.task_completed.emit(True)
    center.converter.job_finished.emit()
    results["notch_conversion_completion"] = shown("Conversion complete")

    if window._power is not None and window._power.deadline is not None:
        window._power_status(window._power.deadline, "")
        results["notch_keep_awake"] = shown("Keep Awake active", "06-keep-awake")
    else:
        results["notch_keep_awake"] = False
    baseline_theme = center.theme.currentText()
    center.theme.setCurrentText("Light")
    light = shown("Keep Awake active", "07-light")
    light_appearance = panel.appearance().name() == appkit.NSAppearanceNameAqua
    center.theme.setCurrentText("Dark")
    dark = shown("Keep Awake active", "08-dark")
    dark_appearance = panel.appearance().name() == appkit.NSAppearanceNameDarkAqua
    center.theme.setCurrentText(baseline_theme)
    results["notch_theme_changes"] = light and dark and light_appearance and dark_appearance
    material = renderer._material
    results["notch_native_material"] = material is not None and material.className() in {"NSGlassEffectView", "NSView"}
    with patch("luma.gui.macos_notch.system_display_options", return_value=DisplayOptions(True, True, True)):
        window._refresh_notch()
        accessible = shown("Keep Awake active", "09-accessibility")
        material = renderer._material
        results["notch_accessibility"] = accessible and material is not None and material.className() == "NSView"
    window._refresh_notch()

    window.automations.task_completed.emit(True)
    results["notch_automation"] = shown("Automation complete")
    QTest.qWait(2800)
    results["notch_expires_without_timer"] = (
        not panel.isVisible() and not pill._expiry.isActive() and not renderer._cover_check.isActive()
    )
    voice.listening_started.emit()
    overlay_before_cover = shown("Listening")

    cover = appkit.NSWindow.alloc().initWithContentRect_styleMask_backing_defer_(
        screen.frame(), appkit.NSWindowStyleMaskBorderless, appkit.NSBackingStoreBuffered, False,
    )
    cover.setReleasedWhenClosed_(False)
    cover.setBackgroundColor_(appkit.NSColor.darkGrayColor())
    try:
        cover.setFrame_display_(screen.frame(), True)
        cover.setLevel_(appkit.NSNormalWindowLevel)
        cover.orderFrontRegardless()
        QTest.qWait(670)
        covered_while_visible = not panel.isVisible()
        voice.listening_started.emit()
        QTest.qWait(80)
        results["notch_hidden_in_borderless_fullscreen"] = (
            overlay_before_cover and covered_while_visible
            and _rect(cover.frame()).covers(Rect(visible.x, visible.y, visible.width, visible.height))
            and not panel.isVisible()
        )
        voice.voice_cancelled.emit()
    finally:
        cover.orderOut_(None)
        cover.close()
        QTest.qWait(170)

    if os.environ.get("LUMA_SMOKE_NOTCH_SPACES") == "1":
        fixture = QWidget()
        fixture.setWindowTitle("Luma synthetic fullscreen fixture")
        fixture.resize(400, 300)
        try:
            fixture.show()
            fixture.showFullScreen()
            QTest.qWait(1000)
            objc = import_module("objc")
            native = objc.objc_object(c_void_p=int(fixture.winId())).window()
            entered = bool(native.styleMask() & appkit.NSWindowStyleMaskFullScreen)
            voice.listening_started.emit()
            QTest.qWait(200)
            results["notch_hidden_in_native_fullscreen"] = entered and not panel.isVisible()
            voice.voice_cancelled.emit()
            fixture.showNormal()
            QTest.qWait(850)
        finally:
            fixture.close()
            QTest.qWait(150)

    voice.listening_started.emit()
    results["notch_returns_after_fullscreen"] = shown("Listening")
    window.feedback.settings.setValue("feedback/quiet", True)
    window.feedback.settings_changed()
    results["notch_quiet_releases_window"] = window._notch is None and not panel.isVisible()
    window.feedback.settings.setValue("feedback/quiet", False)
    window.feedback.settings_changed()
    center._save_overlay_option(PILL_ENABLED, False)
    results["notch_disable_releases_window"] = window._notch is None
    center._save_overlay_option(PILL_ENABLED, True)
    voice.listening_started.emit()
    results["notch_enabled_before_shutdown"] = window._notch is not None
    return results
