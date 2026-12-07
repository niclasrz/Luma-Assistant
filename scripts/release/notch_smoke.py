"""Exercise the real AppKit pill and save only the visible Luma-owned view."""

import os
import shutil
import tempfile
import time
from functools import partial
from importlib import import_module
from pathlib import Path
from typing import TYPE_CHECKING
from unittest.mock import patch

from PySide6.QtCore import QTimer
from PySide6.QtGui import QGuiApplication
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication, QWidget

from luma.core.presentation import ResultCard
from luma.gui.display_options import DisplayOptions
from luma.gui.notch_geometry import Rect
from luma.gui.status_pill import (
    PILL_ENABLED,
    PILL_PUBLIC_RESULTS,
    Status,
)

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


def _onscreen_window(panel):
    if panel is None or not panel.isVisible():
        return None
    quartz = import_module("Quartz")
    windows = quartz.CGWindowListCopyWindowInfo(quartz.kCGWindowListOptionIncludingWindow, panel.windowNumber())
    return next((item for item in windows or () if item.get(quartz.kCGWindowIsOnscreen)
                 and item.get(quartz.kCGWindowAlpha, 0.0) > 0.9), None)


def macos_notch_smoke(window: "LumaWindow", center: "CommandCenter") -> dict[str, bool]:
    appkit = import_module("AppKit")
    from luma.gui.macos_notch import LumaIslandView, MacNotch, _rect
    from luma.gui.notch_geometry import ISLAND_BODY

    # The island is on by default; it can be switched off in Settings.
    results = {"notch_on_by_default": window._notch is not None}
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
        QTest.qWait(320)  # The island animates its frame for about 0.24 s.
        panel, label = renderer._panel, renderer._label
        displayed = bool(_onscreen_window(panel) and label is not None and label.stringValue() == expected)
        if displayed and folder is not None and screenshot is not None:
            displayed = _save_native_view(panel, folder / f"notch-{screenshot}.png")
        return displayed

    def detail_text() -> str:
        detail = renderer._detail
        return str(detail.stringValue()) if detail is not None else ""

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
    island = renderer._material
    notched = isinstance(island, LumaIslandView)
    if notched:
        # Only the band inside the hardware notch may enter the menu bar row.
        left, right = _rect(screen.auxiliaryTopLeftArea()), _rect(screen.auxiliaryTopRightArea())
        placed = (
            abs(frame.top - _rect(screen.frame()).top) <= 1 and frame.y >= visible.y
            and frame.y + ISLAND_BODY <= visible.top + 1
            and abs(frame.x + island.band_x - left.right) <= 1 and abs(island.band_width - (right.x - left.right)) <= 1
        )
    else:
        placed = visible.covers(frame) and frame.top <= _rect(screen.frame()).top - screen.safeAreaInsets().top - 8
    results["notch_safe_geometry"] = (
        placed and panel.ignoresMouseEvents()
        and not panel.canBecomeKeyWindow() and not panel.canBecomeMainWindow()
    )
    results["notch_focus_preserved"] = app.keyWindow() == key_before and QApplication.focusWidget() == focus_before
    label = renderer._label
    results["notch_native_geist"] = label is not None and label.font().fontName() == "Geist-SemiBold"
    compact_height = frame.height
    window._panel_activity("voice", "reading", 3)
    results["notch_expanded_operation"] = (
        shown("Reading 3 sources…", "10-expanded-operation")
        and _rect(panel.frame()).height > compact_height
        and detail_text() == "Checking pages for relevant passages"
    )
    voice.processing_started.emit()
    results["notch_recognizing"] = shown("Recognizing speech…", "02-recognizing")
    voice.result_ready.emit("Synthetic private answer that must stay off the overlay")
    results["notch_safe_success"] = shown("Answer ready", "03-success")
    public_answer = (
        "The James Webb Space Telescope observes infrared light. Its instruments let astronomers examine stellar "
        "nurseries, the atmospheres of planets, and the light from some of the earliest galaxies."
    )
    center.chat.response_started.emit()
    center.chat.result_presented.emit(None, public_answer)
    results["notch_public_text_opt_in"] = shown("Answer ready") and detail_text() == ""
    center._save_overlay_option(PILL_PUBLIC_RESULTS, True)
    center.chat.response_started.emit()
    center.chat.result_presented.emit(None, public_answer)
    # The island grows to three lines at most; a longer answer ends with an ellipsis.
    preview = detail_text()
    results["notch_expanded_text"] = (
        shown("Answer ready", "11-expanded-text") and _rect(panel.frame()).height > compact_height
        and (preview == public_answer or (preview.endswith("…") and public_answer.startswith(preview[:-1])))
        and len(preview) > 80
    )
    center._save_overlay_option(PILL_PUBLIC_RESULTS, False)
    results["notch_revokes_text_preview"] = shown("Answer ready") and detail_text() == ""
    center.chat.response_started.emit()
    center.chat.result_presented.emit(ResultCard("Calculator", ("3 × 7 = 21",)), "")
    results["notch_calculator_card"] = shown("Calculator", "12-calculator") and "21" in detail_text()
    if os.environ.get("LUMA_SMOKE_LIVE_WEATHER") == "1":
        # Let the production chat worker perform both real network requests.
        from PySide6.QtCore import QEventLoop, QTimer

        center.chat.question.setText("Weather in Zürich, Switzerland")
        loop = QEventLoop()
        center.chat.job_finished.connect(loop.quit)
        guard = QTimer()
        guard.setSingleShot(True)
        guard.timeout.connect(loop.quit)
        guard.start(28_000)
        center.chat.send_button.click()
        if center.chat.busy:
            loop.exec()
        guard.stop()
        center.chat.job_finished.disconnect(loop.quit)
        weather_title = str(renderer._label.stringValue()) if renderer._label is not None else ""
        results["notch_live_weather"] = (
            weather_title.startswith("Weather · ") and shown(weather_title, "13-weather")
            and "Open-Meteo" in detail_text()
        )
    else:
        weather = ResultCard("Weather · Zürich, Switzerland", (
            "☁ 12 °C · partly cloudy · 13:15 local", "Mon 30 Nov · ↓ 4°  ↑ 13° · 20% precipitation", "Open-Meteo · CC BY 4.0",
        ))
        center.chat.response_started.emit()
        center.chat.result_presented.emit(weather, "")
        results["notch_weather_card"] = (
            shown(weather.title, "13-weather-fixture") and _rect(panel.frame()).height > compact_height
            and "12 °C" in detail_text()
        )
    window._begin_notch("voice", Status.LISTENING)
    voice.voice_error.emit("Synthetic path and error that must stay off the overlay")
    results["notch_safe_error"] = shown("Check Luma", "04-error")
    window._return_to_idle()

    target = center.converter.format.currentText().upper()
    converting = f"Converting to {target} · 2/4" if target.isalnum() and 2 <= len(target) <= 5 else "Converting · 2/4"
    center.converter.conversion_progress.emit(0, 4)
    center.converter.conversion_progress.emit(2, 4)
    deadline = time.monotonic() + 1.2
    while renderer._label is not None and renderer._label.stringValue() != converting and time.monotonic() < deadline:
        QTest.qWait(12)
    results["notch_conversion_progress"] = shown(converting, "05-converting")
    center.converter.task_completed.emit(True)
    center.converter.job_finished.emit()
    results["notch_conversion_completion"] = shown("Conversion complete")

    QTest.qWait(3200)  # Let the conversion result yield to the active session.
    power_label = window._power_label()
    if window._power is not None and power_label:
        window._power_status(window._power.deadline, "")
        results["notch_keep_awake"] = shown(power_label, "06-keep-awake")
    else:
        results["notch_keep_awake"] = False
    baseline_theme = center.theme.currentText()
    center.theme.setCurrentText("Light")
    light = shown(power_label, "07-light")
    light_appearance = panel.appearance().name() == appkit.NSAppearanceNameAqua
    center.theme.setCurrentText("Dark")
    dark = shown(power_label, "08-dark")
    dark_appearance = panel.appearance().name() == appkit.NSAppearanceNameDarkAqua
    center.theme.setCurrentText(baseline_theme)
    # The island continues the black notch, so it keeps a dark appearance in both themes.
    results["notch_theme_changes"] = light and dark and (notched or light_appearance) and dark_appearance
    material = renderer._material
    results["notch_native_material"] = material is not None and material.className() in {
        "NSGlassEffectView", "NSView", "LumaIslandView",
    }
    with patch("luma.gui.macos_notch.system_display_options", return_value=DisplayOptions(True, True, True)):
        window._refresh_notch()
        accessible = shown(power_label, "09-accessibility")
        material = renderer._material
        results["notch_accessibility"] = accessible and material is not None and material.className() in {
            "NSView", "LumaIslandView",
        }
    window._refresh_notch()

    window.automations.task_completed.emit(True)
    results["notch_automation"] = shown("Automation complete")
    if window._power is not None:
        window._power.stop()
    QTest.qWait(3300)  # 2.6 s hold plus the fade.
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
    finally:
        cover.orderOut_(None)
        cover.close()
        QTest.qWait(170)
    deadline = time.monotonic() + 1.2
    restored = shown("Listening")
    while not restored and time.monotonic() < deadline:
        restored = shown("Listening")
    results["notch_restores_active_after_borderless_fullscreen"] = restored
    voice.voice_cancelled.emit()

    ordinary = appkit.NSWindow.alloc().initWithContentRect_styleMask_backing_defer_(
        screen.visibleFrame(), appkit.NSWindowStyleMaskBorderless, appkit.NSBackingStoreBuffered, False,
    )
    ordinary.setReleasedWhenClosed_(False)
    try:
        ordinary.orderFrontRegardless()
        voice.listening_started.emit()
        results["notch_visible_over_maximized_window"] = shown("Listening")
        voice.voice_cancelled.emit()
    finally:
        ordinary.orderOut_(None)
        ordinary.close()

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
    voice.voice_cancelled.emit()
    results.update(_approval_round_trip(window, renderer))
    results.update(_calendar_round_trip(window, renderer))
    window.feedback.settings.setValue("feedback/quiet", True)
    window.feedback.settings_changed()
    # Quiet mode mutes sounds only; the island keeps showing what Luma is doing.
    results["notch_stays_in_quiet_mode"] = window._notch is pill
    window.feedback.settings.setValue("feedback/quiet", False)
    window.feedback.settings_changed()
    results.update(macos_playback_smoke(window, center))
    center._save_overlay_option(PILL_ENABLED, False)
    results["notch_disable_releases_window"] = window._notch is None
    center._save_overlay_option(PILL_ENABLED, True)
    voice.listening_started.emit()
    results["notch_enabled_before_shutdown"] = window._notch is not None
    if os.environ.get("LUMA_SMOKE_ISLAND_REQUESTS") == "1":
        from island_requests_smoke import exercise_requests

        results.update(exercise_requests(window, center, folder))
    if power_label and window._power is not None:
        window._request_power(True, 60)
    return results


def macos_playback_smoke(window: "LumaWindow", center: "CommandCenter") -> dict[str, bool]:
    import json
    from dataclasses import replace

    import psutil

    from luma.gui.macos_notch import MacNotch
    from luma.gui.now_playing import MEDIA
    from luma.playback import EXPAND, PAUSE, Playback

    pill, monitor = window._notch, window._now_playing
    assert pill is not None and isinstance(pill.renderer, MacNotch) and monitor is not None
    renderer = pill.renderer
    target = os.environ.get("LUMA_SMOKE_SCREENSHOTS")
    folder = Path(target).resolve() if target else None
    measurements = {}
    results = {}

    def record(name):
        wall, cpu = time.monotonic(), time.process_time()
        QTest.qWait(2500)
        measurements[name] = {
            "cpu_percent_of_one_core": round(100 * (time.process_time() - cpu) / (time.monotonic() - wall), 2),
            "rss_mib": round(psutil.Process().memory_info().rss / (1024 * 1024), 1),
        }

    def capture(name):
        panel = renderer._panel
        return bool(_onscreen_window(panel) and (folder is None or _save_native_view(panel, folder / f"now-playing-{name}.png")))

    pill.clear()
    if folder is not None:
        record("idle")
    media = Playback("smoke", "YouTube", "Field recordings · morning light", "Public playback sample",
                     True, 41, 176, (PAUSE,), seek=True)
    monitor._sessions.accept(media, time.monotonic())
    monitor._refresh()
    QTest.qWait(350)
    view = renderer._playback
    assert view is not None and renderer._label is not None and renderer._panel is not None
    results["media_compact"] = capture("compact") and view.track.stringValue() == "Playing · YouTube"
    if folder is not None:
        record("compact_media")
    view.buttons[EXPAND].performClick_(None)
    QTest.qWait(320)
    results["media_expanded"] = (
        capture("expanded") and view.track.stringValue() == media.title
        and view.time.stringValue().endswith(" / 2:56") and not view.seek.isHidden() and view.cover.image() is not None
    )
    monitor._sessions.accept(replace(media, title="A long media title " * 12), time.monotonic())
    monitor._refresh()
    results["media_long_title_stays_on_one_line"] = view.track.maximumNumberOfLines() == 1
    pill.begin("voice", Status.LISTENING)
    QTest.qWait(320)
    results["media_yields_to_task"] = (
        capture("task") and renderer._label.stringValue() == "Listening"
        and view.root.isHidden() and renderer._panel.ignoresMouseEvents()
    )
    pill.finish("voice", Status.READY)
    QTest.qWait(320)
    results["media_yields_to_result"] = renderer._label.stringValue() == "Answer ready"
    QTest.qWait(3000)
    results["media_returns_after_result"] = not view.root.isHidden()
    screens = QGuiApplication.screens()
    if len(screens) > 1:
        original = window.pos()
        checks = []
        try:
            for screen in screens:
                window.move(screen.availableGeometry().center() - window.rect().center())
                window._refresh_notch()
                QTest.qWait(360)
                native = renderer._panel.screen()
                checks.append(bool(native is not None and native.localizedName() == screen.name()
                                   and _onscreen_window(renderer._panel)))
        finally:
            window.move(original)
            window._refresh_notch()
        results["media_follows_orb_between_physical_displays"] = all(checks)
    awake_label = window._power_label()
    center._save_overlay_option(MEDIA, False)
    QTest.qWait(360)
    results["media_disable_releases_panel"] = (
        bool(renderer._label is not None and renderer._label.stringValue() == awake_label and view.root.isHidden())
        if awake_label else not _onscreen_window(renderer._panel)
    )
    center._save_overlay_option(MEDIA, True)
    pill.clear()
    if folder is not None:
        (folder / "now-playing-performance.json").write_text(json.dumps(measurements, indent=2) + "\n")
    return results


def _until(renderer, title: str, actions: tuple[str, ...], timeout: float = 15.0) -> bool:
    """Wait until the island shows this title and these buttons, and is on screen."""
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        label = renderer._label
        if label is not None and label.stringValue() == title and renderer._button_titles == actions:
            QTest.qWait(320)
            return bool(renderer._panel is not None and renderer._panel.isVisible())
        QTest.qWait(40)
    return False


def _press(renderer, title: str) -> bool:
    # A real NSButton click, routed through AppKit's target and action.
    button = next((button for button in renderer._buttons if str(button.title()) == title), None)
    if button is None:
        return False
    button.performClick_(None)
    return True


def _approval_round_trip(window: "LumaWindow", renderer) -> dict[str, bool]:
    """Organize a disposable Desktop through the island's own buttons: ask, approve, then undo."""
    from luma.gui import desktop_organizer

    home = Path(tempfile.mkdtemp(prefix="luma-island-smoke-")).resolve()
    desktop = home / "Desktop"
    desktop.mkdir()
    names = {"report.pdf": "Documents", "Screenshot 2026-11-27 at 18.06.35.png": "Screenshots"}
    past = time.time() - 600
    for name in names:
        (desktop / name).write_bytes(b"synthetic")
        os.utime(desktop / name, (past, past))
    results: dict[str, bool] = {}
    original = window._organizer
    try:
        window._organizer = None
        with patch.object(desktop_organizer, "DesktopOrganizer", partial(desktop_organizer.DesktopOrganizer, home=home)):
            window._organize_desktop()
        panel = renderer._panel
        asked = _until(renderer, "Organize your Desktop?", ("Approve", "Review", "Cancel"))
        results["island_asks_before_organizing"] = (
            asked and all((desktop / name).is_file() for name in names)
            and panel is not None and not panel.ignoresMouseEvents()
            and renderer._detail is not None and "Move 2 files into 2 folders" in str(renderer._detail.stringValue())
        )
        approved = _press(renderer, "Approve") and _until(renderer, "Desktop organized", ("Undo", "Done"))
        results["island_approve_moves_files"] = approved and all(
            (desktop / folder / name).is_file() and not (desktop / name).exists() for name, folder in names.items()
        )
        undone = _press(renderer, "Undo") and _until(renderer, "Undone", ())
        results["island_undo_restores_files"] = undone and all((desktop / name).is_file() for name in names)
        results["island_releases_clicks_after_question"] = panel is not None and panel.ignoresMouseEvents()
    finally:
        if window._organizer is not None:
            window._organizer.cancel()
        window._organizer = original
        shutil.rmtree(home, ignore_errors=True)
    return results


def _calendar_round_trip(window: "LumaWindow", renderer) -> dict[str, bool]:
    """Answer and add events through the real router and island, with a stand-in calendar.

    The stand-in keeps the user's own calendars untouched: nothing is read from or written to them.
    """
    from datetime import datetime, timedelta

    from luma.agenda import sources
    from luma.core import controller
    from luma.integrations.google_calendar import Event

    results: dict[str, bool] = {}
    try:
        kit = import_module("EventKit")
        status = kit.EKEventStore.authorizationStatusForEntityType_(kit.EKEntityTypeEvent)
        results["eventkit_bundled"] = int(status) in range(5)
    except (ImportError, AttributeError):
        results["eventkit_bundled"] = False

    today = datetime.now().astimezone().replace(hour=0, minute=0, second=0, microsecond=0)

    def events(start, end, stop):
        return (Event("1", "smoke", "Smoke standup", today + timedelta(hours=9), today + timedelta(hours=9, minutes=30),
                      "", False, False),)

    with patch.object(controller, "calendar_events", events):
        answer = controller.process_command("what's up today")
    results["calendar_answers_today"] = answer.splitlines()[0].startswith("Today, ") and (
        "09:00–09:30 Smoke standup" in answer)

    calls: list[tuple[str, ...]] = []

    def add(draft, stop, *, kind, target, request_id):
        calls.append(("add", draft.title, draft.start.isoformat(timespec="minutes") if draft.start else "", kind))
        return sources.Saved("mac", "Smoke calendar", "smoke-1")

    def undo(saved, title, stop):
        calls.append(("undo", saved.identifier, title))

    def propose(text: str) -> str:
        tools: list[str] = []
        with patch.object(controller, "calendar_target", lambda stop: sources.Target("mac", "Smoke calendar")):
            reply = controller.process_command(text, on_tool_opened=tools.append)
        for tool in tools:
            window._on_tool_requested(tool)
        return reply

    # The island asks. A dialog here would mean the island refused the question; decline it and report.
    dialogs: list[str] = []

    def decline_dialog() -> None:
        dialog = QApplication.activeModalWidget()
        if dialog is not None:
            dialogs.append(dialog.windowTitle())
            dialog.close()

    watcher = QTimer()
    watcher.timeout.connect(decline_dialog)
    watcher.start(100)
    original = window._agenda
    try:
        window._agenda = None
        writer = window._agenda_writer()
        writer._add, writer._undo = add, undo
        reply = propose("Luma, add dentist tomorrow at 3pm")
        panel = renderer._panel
        asked = _until(renderer, "Add to Calendar?", ("Add", "Cancel"))
        detail = str(renderer._detail.stringValue()) if renderer._detail is not None else ""
        results["island_asks_before_adding_event"] = (
            asked and not calls and reply.startswith("Add “Dentist” on ") and "Dentist" in detail
            and "15:00–16:00" in detail and panel is not None and not panel.ignoresMouseEvents()
        )
        added = _press(renderer, "Add") and _until(renderer, "Added to Calendar", ("Undo", "Done"))
        results["island_add_saves_event"] = added and calls == [("add", "Dentist", "15:00", "mac")]
        removed = _press(renderer, "Undo") and _until(renderer, "Removed", ())
        results["island_undo_removes_event"] = removed and calls[1:] == [("undo", "smoke-1", "Dentist")]
        propose("schedule a meeting with Anna on Friday at 10")
        cancelled = _until(renderer, "Add to Calendar?", ("Add", "Cancel")) and _press(renderer, "Cancel")
        QTest.qWait(400)
        results["island_cancel_adds_nothing"] = cancelled and len(calls) == 2 and writer.pending is None
        # A reply in words answers the same question through the router: “yes”, then “undo”, then “no”.
        propose("add dentist tomorrow at 4pm")
        asked = _until(renderer, "Add to Calendar?", ("Add", "Cancel"))
        said = propose("Yes.")
        added = asked and said == "Adding “Dentist” to your calendar." and _until(
            renderer, "Added to Calendar", ("Undo", "Done"))
        results["island_spoken_yes_adds_event"] = added and calls[2:] == [("add", "Dentist", "16:00", "mac")]
        said = propose("undo")
        removed = said == "Removing “Dentist” from your calendar." and _until(renderer, "Removed", ())
        results["island_spoken_undo_removes_event"] = removed and calls[3:] == [("undo", "smoke-1", "Dentist")]
        propose("add lunch with Max tomorrow at 12")
        asked = _until(renderer, "Add to Calendar?", ("Add", "Cancel"))
        said = propose("Nein danke")
        QTest.qWait(400)
        # The island keeps its last buttons while it fades, so ask the island whether a question is still open.
        pill = window._notch
        results["island_spoken_no_adds_nothing"] = (
            asked and said == "Okay, nichts eingetragen." and len(calls) == 4 and writer.pending is None
            and window._event_question == "" and pill is not None and "approval" not in pill._active)
        results["island_releases_clicks_after_event"] = panel is not None and panel.ignoresMouseEvents()
        results["calendar_asked_without_dialogs"] = not dialogs
    finally:
        watcher.stop()
        if window._agenda is not None:
            window._agenda.cancel()
        window._agenda = original
    return results
