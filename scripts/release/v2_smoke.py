"""Exercise V2 controls through the packaged desktop app and disposable providers."""

import json
import os
from datetime import datetime, timedelta
from pathlib import Path
from time import monotonic, sleep
from unittest.mock import patch


def v2_checks(window, center) -> dict[str, bool | None]:
    import numpy as np
    from PySide6.QtCore import Qt
    from PySide6.QtMultimedia import QMediaDevices
    from PySide6.QtTest import QTest
    from PySide6.QtWidgets import (
        QApplication,
        QComboBox,
        QDialogButtonBox,
        QPushButton,
        QSlider,
        QTimeEdit,
    )

    from luma.agenda import sources
    from luma.ai.custom_models import (
        CustomProfile,
        active,
        read_profiles,
        write_profiles,
    )
    from luma.core import controller
    from luma.diagnostics import Request
    from luma.gui import update_settings, voice_worker
    from luma.gui.feedback import CUE_LABELS, Cue
    from luma.gui.model_setup import ModelSetupDialog
    from luma.gui.status_pill import PILL_ENABLED
    from luma.integrations.luma_updates import Release
    from luma.paths import application_settings, data_directory, resource_path
    from luma.search.matcher import FileMatch, FileSearch
    from luma.version import RELEASE_VERSION

    def wait(condition, seconds: float = 4) -> bool:
        deadline = monotonic() + seconds
        while monotonic() < deadline:
            if condition():
                return True
            QApplication.processEvents()
            sleep(0.025)
        return bool(condition())

    def save(image, name):
        folder = os.environ.get("LUMA_SMOKE_SCREENSHOTS")
        if folder and not image.isNull():
            path = Path(folder)
            path.mkdir(parents=True, exist_ok=True)
            image.save(str(path / f"v2-{name}.png"))

    def send(text):
        center.select(center.chat)
        center.chat.question.setText(text)
        QTest.keyClick(center.chat.question, Qt.Key.Key_Return)
        return wait(lambda: not center.chat.busy)

    def click(label) -> bool:
        button = next((item for item in center.question_banner.findChildren(QPushButton)
                       if item.text() == label and item.isVisible()), None)
        if button is None:
            return False
        QTest.mouseClick(button, Qt.MouseButton.LeftButton)
        return wait(lambda: window._clarification_worker is None)

    changes = []

    def add(draft, stop, *, kind, target, request_id):
        changes.append(draft)
        return sources.Saved("google", "V2 smoke calendar", request_id)

    settings = application_settings()
    settings.setValue("updates/automatic", False)
    settings.setValue(PILL_ENABLED, False)
    window._configure_notch()
    target = sources.Target("google", "V2 smoke calendar")
    writer = window._agenda_writer()
    result = {}
    with patch.object(controller, "calendar_target", return_value=target), patch.object(writer, "_add", add):
        send("Add an appointment called Packaging Dentist tomorrow")
        ordinary = wait(center.question_banner.isVisible)
        save(center.grab(), "clarification-panel")
        clicked = click("All day")
        result["all_day_click_island_disabled"] = ordinary and clicked and wait(lambda: len(changes) == 1) and (
            changes[0].all_day and changes[0].title == "Packaging Dentist"
        )
        send("Add an appointment called Packaging Followup tomorrow")
        send("actually, next Friday")
        with patch.object(voice_worker, "record_audio", return_value=np.zeros(32, dtype=np.float32)), \
             patch.object(voice_worker, "transcribe_audio", return_value="At three in the afternoon"):
            window.manager._start(voice_worker.VoiceWorker())
            heard = wait(lambda: window.manager.voice_worker is None)
        duration = "How long" in center.question_prompt.text()
        send("45 minutes")
        result["calendar_voice_route_then_typed_duration"] = heard and duration and wait(lambda: len(changes) == 2) and (
            changes[1].title == "Packaging Followup" and not changes[1].all_day
            and changes[1].moments()[1] - changes[1].moments()[0] == timedelta(minutes=45)
        )
        send("Add an appointment called Packaging Cancel tomorrow")
        result["calendar_cancellation"] = click("Cancel") and not center.question_banner.isVisible() and len(changes) == 2
        send("Add Packaging Explicit tomorrow at 16:00")
        result["calendar_automatic_and_single_execution"] = wait(lambda: len(changes) == 3) and (
            changes[2].title == "Packaging Explicit"
        )

    send("Convert this file")
    result["conversion_format_click"] = click("PNG") and wait(
        lambda: center.is_selected(center.converter) and center.converter.format.currentText() == "PNG"
    )

    fixtures = tuple(data_directory() / name for name in ("Invoice Alpha.txt", "Invoice Beta.txt"))
    for path in fixtures:
        path.write_text("Packaged file-selection fixture.")
    files = FileSearch(tuple(FileMatch(path, datetime.now().astimezone(), 90, False) for path in fixtures),
                       label="invoice")
    opened = []
    with patch.object(controller, "search_files", return_value=files), \
         patch.object(controller, "can_open_indexed", return_value=True), \
         patch.object(controller, "open_file_error", side_effect=lambda path: opened.append(path)):
        send("Find my invoice")
        result["multiple_file_selection"] = click("2") and opened == [fixtures[1]]

    send("Add a time picker appointment tomorrow")
    if click("Choose time") and window._time_picker is not None:
        picker = window._time_picker
        clock = picker.findChild(QTimeEdit)
        assert clock is not None
        clock.setTime(clock.time().addSecs(15 * 60 * 60))
        controls = picker.findChild(QDialogButtonBox)
        assert controls is not None
        ok = controls.button(QDialogButtonBox.StandardButton.Ok)
        assert ok is not None
        QTest.mouseClick(ok, Qt.MouseButton.LeftButton)
        result["choose_time_editor"] = wait(lambda: "How long" in center.question_prompt.text())
    else:
        result["choose_time_editor"] = False
    send("Cancel")


    if os.environ.get("LUMA_SMOKE_V2_POWER") == "1":
        from datetime import UTC
        from subprocess import check_output

        settings.setValue("awake/battery", 10)
        center.select(center.settings_group)
        center.settings_group.navigation.setCurrentText("Keep Awake")
        assert wait(lambda: center.power_settings.isVisible())

        def snapshot(stage):
            assertions = check_output(("/usr/bin/pmset", "-g", "assertions"), text=True)
            return {
                "stage": stage, "utc": datetime.now(UTC).isoformat(),
                "requests": [line.strip() for line in assertions.splitlines() if "Luma Keep Awake" in line],
            }

        before = snapshot("before")
        window._start_power_session(Request("keep", 900))
        timed = snapshot("timed system request")
        save(center.grab(), "keep-awake")
        center.power_settings.stop.click()
        stopped = snapshot("after stop")
        settings.setValue("awake/system", False)
        settings.setValue("awake/display", True)
        window._start_power_session(Request("keep", session="indefinite"))
        display = snapshot("indefinite display request")
        display_stopped = window._power is not None and window._power.stop()
        restored = snapshot("after display release")
        folder = os.environ.get("LUMA_SMOKE_SCREENSHOTS")
        if folder:
            (Path(folder) / "v2-native-power.json").write_text(
                json.dumps([before, timed, stopped, display, restored], indent=2), encoding="utf-8",
            )
        result["native_power_timed_and_indefinite"] = (
            not before["requests"] and not stopped["requests"] and not restored["requests"] and display_stopped
            and any("PreventUserIdleSystemSleep" in line for line in timed["requests"])
            and not any("PreventUserIdleDisplaySleep" in line for line in timed["requests"])
            and any("PreventUserIdleDisplaySleep" in line for line in display["requests"])
        )

    center.select(center.settings_group)
    center.settings_group.navigation.setCurrentText("Updates")
    wait(lambda: center.settings_group.isVisible())
    fake = Release("1.0.0", "stable", "Controlled update metadata for the packaged smoke test.",
                   "LumaAssistant-1.0.0-macOS-arm64.zip", 100_000_000, "1" * 64, "macos")
    window.updates.enable("notify", False)
    with patch.object(update_settings, "lookup", return_value=fake):
        window.updates.check()
        result["update_detected_from_fixture"] = wait(lambda: window.updates.worker is None) and window.updates.available
    save(center.grab(), "updates")
    result["updates_settings_visible"] = any(
        button.text() == "Check for updates" and button.isVisible() for button in center.findChildren(QPushButton)
    ) and bool(RELEASE_VERSION)

    center.settings_group.navigation.setCurrentText("Sounds and haptics")
    events = next(combo for combo in center.findChildren(QComboBox) if combo.accessibleName() == "Sound event")
    slider = next(item for item in center.findChildren(QSlider) if item.accessibleName() == "Interaction sound volume")
    preview = next(button for button in center.findChildren(QPushButton) if button.text() == "Preview" and button.isVisible())
    feedback = window.feedback
    feedback.settings.setValue("feedback/sounds", True)
    audio_route = not QMediaDevices.defaultAudioOutput().isNull()
    # On CI the host can expose no audible route. A hardware run records player state for every actual preview.
    hardware = os.environ.get("LUMA_SMOKE_V2_AUDIO") == "1"
    result["sound_assets"] = all(resource_path("assets", "sounds", f"{cue.value}.wav").is_file() for cue in Cue)
    if hardware and audio_route:
        playback = []
        slider.setValue(36)
        for cue, label in CUE_LABELS.items():
            events.setCurrentText(label)
            QTest.mouseClick(preview, Qt.MouseButton.LeftButton)
            playback.append(wait(lambda: feedback._sound is not None and feedback._sound.isPlaying()))
            if cue is Cue.STARTUP:
                save(center.grab(), "sound-preview")
            feedback.stop()
        feedback.settings.setValue("feedback/quiet", True)
        QTest.mouseClick(preview, Qt.MouseButton.LeftButton)
        result["real_output_preview_events_and_mute"] = all(playback) and feedback._preview is None and feedback.volume == 36
        feedback.settings.setValue("feedback/quiet", False)
    else:
        result["real_output_preview_events_and_mute"] = None
    feedback.settings.setValue("feedback/sounds", False)

    if os.environ.get("LUMA_SMOKE_V2_ACOUSTIC") == "1":
        import wave

        import sounddevice


        microphone = next((i for i, device in enumerate(sounddevice.query_devices())
                           if "MacBook" in device["name"] and device["max_input_channels"]), None)
        acoustic = {}
        settings.setValue("feedback/sounds", True)
        settings.setValue("feedback/volume", 55)
        for cue in (Cue.STARTUP, Cue.LISTENING, Cue.ACCEPTED, Cue.ATTENTION, Cue.RESPONSE, Cue.ERROR):
            settings.setValue(f"feedback/events/{cue.value}", True)
            with wave.open(str(resource_path("assets", "sounds", f"{cue.value}.wav")), "rb") as audio:
                rate = audio.getframerate()
                reference = np.frombuffer(audio.readframes(audio.getnframes()), dtype="<i2")
            expected = reference.reshape(-1, 2).mean(axis=1) / 32768
            heard = []
            try:
                with sounddevice.InputStream(device=microphone, samplerate=rate, channels=1, callback=lambda data, *_, received=heard: received.append(data[:, 0].copy())):
                    QApplication.processEvents()
                    sleep(0.12)
                    feedback.play(cue)
                    wait(lambda received=heard, frames=rate: sum(map(len, received)) >= frames, 1.5)
                signal = np.concatenate(heard)
                size = 1 << (len(signal) + len(expected) - 1).bit_length()
                product = np.fft.rfft(signal, size) * np.fft.rfft(expected[::-1], size)
                correlation = np.fft.irfft(product, size)[len(expected) - 1:len(signal)]
                start = int(np.argmax(np.abs(correlation)))
                power = np.linalg.norm(expected) * np.linalg.norm(signal[start:start + len(expected)])
                match = float(abs(correlation[start]) / power) if power else 0.0
                acoustic[cue.value] = round(match, 3)
            except (sounddevice.PortAudioError, ValueError):
                acoustic[cue.value] = 0.0
            feedback.stop()
        folder = os.environ.get("LUMA_SMOKE_SCREENSHOTS")
        if folder:
            (Path(folder) / "v2-acoustic.json").write_text(json.dumps(acoustic, indent=2), encoding="utf-8")
        result["acoustic_keyword_events"] = all(match > .23 for match in acoustic.values())
        settings.setValue("feedback/sounds", False)

    settings.setValue(PILL_ENABLED, True)
    window._configure_notch()
    send("Add an appointment called Packaging Island tomorrow")
    native = window._notch is not None and window._notch._visible is not None and (
        window._notch._visible.actions == ("All day", "Choose time", "Cancel")
    )
    folder = os.environ.get("LUMA_SMOKE_SCREENSHOTS")
    if native and folder and window._notch is not None:
        from importlib import import_module

        renderer = window._notch.renderer
        if QApplication.platformName() == "cocoa":
            panel = getattr(renderer, "_panel", None)
            if panel is not None:
                QTest.qWait(320)
                Path(folder).mkdir(parents=True, exist_ok=True)
                import_module("notch_smoke")._save_native_view(panel, Path(folder) / "v2-island.png")
    result["native_island_clarification"] = native if os.environ.get("LUMA_SMOKE_V2_ISLAND") == "1" else None
    send("Cancel")

    models = ModelSetupDialog(center)
    models.show()
    model_path = os.environ.get("LUMA_SMOKE_CUSTOM_MODEL")
    if model_path:
        local = CustomProfile.create("Private test profile", Path(model_path))
        write_profiles(settings, {local.id: local})
        models.custom.refresh(local.id)
        QTest.mouseClick(models.custom.use, Qt.MouseButton.LeftButton)
        loaded = wait(lambda: models.custom.worker is None, 65) and active(settings) == local
        if not loaded and models.busy:
            models.cancel_download()
            wait(lambda: not models.busy, 6)
        save(models.grab(), "custom-model")
        reopened = ModelSetupDialog(center)
        persisted = read_profiles(reopened.settings) == {local.id: local}
        reopened.close()
        QTest.mouseClick(models.custom.remove, Qt.MouseButton.LeftButton)
        result["custom_model_local_inference_and_profile_removal"] = (
            loaded and persisted and active(settings) is None and Path(model_path).exists()
        )
    else:
        save(models.grab(), "custom-model")
        result["custom_model_local_inference_and_profile_removal"] = None
    models.close()

    from luma.gui import storage_panel
    from luma.storage.scan import Inventory

    root = (data_directory() / "Storage fixture").resolve()
    downloads = root / "Downloads"
    downloads.mkdir(parents=True)
    (downloads / "Example.txt").write_text("Disposable local file")
    panel = center.storage
    panel.drive.setItemData(0, str(root))
    with patch.object(storage_panel, "volumes", return_value=[root]), patch.object(
        storage_panel, "Inventory", side_effect=lambda path: Inventory(path, root),
    ):
        send("Why is my storage full?")
        result["storage_typed_scan"] = (
            center.is_selected(panel) and wait(lambda: not panel.busy, 20)
            and panel.scan is not None and panel.scan.summary.count == 1
            and panel.tree.topLevelItemCount() == 1
        )
        if result["storage_typed_scan"]:
            panel.drive.setItemText(0, "Storage fixture")
            save(center.grab(), "storage")
        panel.cancel()
    return result


def v2_smoke(output: str) -> None:
    import sys
    from tempfile import TemporaryDirectory

    from PySide6.QtCore import QSettings, QTimer
    from PySide6.QtWidgets import QApplication

    from luma import paths
    from luma.gui.typography import install_typography
    from luma.gui.window import LumaWindow
    from luma.search.catalog import save_folders

    with TemporaryDirectory(prefix="luma-v2-smoke-") as temporary:
        root = Path(temporary)
        paths.QStandardPaths.writableLocation = lambda _location: str(root)
        QSettings.setDefaultFormat(QSettings.Format.IniFormat)
        QSettings.setPath(QSettings.Format.IniFormat, QSettings.Scope.UserScope, str(root))
        QSettings.setPath(QSettings.Format.IniFormat, QSettings.Scope.SystemScope, str(root / "system"))
        settings = paths.application_settings()
        settings.setValue("updates/automatic", False)
        settings.setValue("feedback/sounds", False)
        save_folders(paths.database_path(), [], mode="off")
        app = QApplication([])
        install_typography(app)
        window = LumaWindow(exit_process=app.exit)
        window.show()
        window._show_command_center()
        center = window._command_center
        assert center is not None
        report = v2_checks(window, center)
        QTimer.singleShot(0, window._quit_luma)
        QTimer.singleShot(9000, lambda: app.exit(2))
        report["clean_shutdown"] = app.exec() == 0 and not window.shutdown_pending()
        Path(output).write_text(json.dumps(report, indent=2), encoding="utf-8")
    sys.exit(int(any(value is False for value in report.values())))
