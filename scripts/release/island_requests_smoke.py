"""Drive the installed Assistant with real keyboard requests and inspect its WindowServer panels."""

from __future__ import annotations

import json
import os
import subprocess
import wave
from contextlib import contextmanager
from importlib import import_module
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Event
from time import monotonic, sleep
from typing import TYPE_CHECKING
from unittest.mock import patch

import numpy as np
from notch_smoke import _onscreen_window, _save_native_view
from PIL import Image
from PySide6.QtCore import Qt, QTimer
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication

from luma.audio.speech_to_text import TRANSCRIPTION_LANGUAGE_KEY
from luma.gui.macos_notch import MacNotch
from luma.location.provider import LocationError
from luma.paths import database_path
from luma.search.catalog import save_folders, synchronize_report
from luma.weather.locate import DEFAULT_PLACE_KEY

if TYPE_CHECKING:
    from luma.gui.command_center import CommandCenter
    from luma.gui.window import LumaWindow


def _speech(text: str, path: Path) -> np.ndarray:
    subprocess.run(["/usr/bin/say", "-v", "Samantha", "-r", "148", "--file-format=WAVE",
                    "--data-format=LEI16@16000", "-o", str(path), text], check=True, timeout=20)
    with wave.open(str(path)) as source:
        return np.frombuffer(source.readframes(source.getnframes()), dtype="<i2").astype(np.float32) / 32768


def island_only(output: str, window: LumaWindow, center: CommandCenter) -> None:
    from luma.audio.macos_permissions import MacOSMicrophonePermission

    app = QApplication.instance()
    assert isinstance(app, QApplication)
    QTest.qWait(100)
    folder = Path(os.environ["LUMA_SMOKE_SCREENSHOTS"])
    folder.mkdir(parents=True, exist_ok=True)
    checks = exercise_requests(window, center, folder)
    QTimer.singleShot(0, window._quit_luma)
    QTimer.singleShot(10_000, lambda: app.exit(2))
    checks["shutdown"] = app.exec() == 0 and not center.busy
    Path(output).write_text(json.dumps({**checks, "microphone_permission": MacOSMicrophonePermission().status().name},
                                       indent=2), encoding="utf-8")
    if not all(checks.values()):
        raise SystemExit(1)


def exercise_requests(window: LumaWindow, center: CommandCenter, folder: Path | None) -> dict[str, bool]:
    if folder is None:
        raise ValueError("Set LUMA_SMOKE_SCREENSHOTS to a disposable folder within the checkout")
    folder = folder.resolve()
    fixture_root = Path(os.environ.get("LUMA_SMOKE_INDEX_FIXTURES", str(Path.home()))).resolve()
    with TemporaryDirectory(prefix="luma-island-fixtures-", dir=fixture_root) as fixture:
        return _exercise_requests(window, center, folder, Path(fixture))


def _exercise_requests(window: LumaWindow, center: CommandCenter, folder: Path, fixtures: Path) -> dict[str, bool]:
    image = fixtures / "test.png"
    Image.new("RGB", (640, 480), "#385780").save(image)
    (fixtures / "a test document.txt").write_text("Disposable Dynamic Island acceptance fixture.\n", encoding="utf-8")
    db = database_path()
    save_folders(db, [fixtures], mode="custom")
    synchronize_report(db)
    settings = window.window_settings.settings
    settings.setValue("feedback/sounds", False)
    settings.setValue("feedback/quiet", True)
    settings.setValue(DEFAULT_PLACE_KEY, "Zürich, Switzerland")
    window.feedback.settings_changed()
    pill = window._notch
    assert pill is not None and isinstance(pill.renderer, MacNotch)
    renderer = pill.renderer
    quartz = import_module("Quartz")
    chat = center.chat
    initial_position = window.pos()
    checks: dict[str, bool] = {}
    reports: dict[str, object] = {}
    file_results = ("1 file found", "2 files found")
    files_only = os.environ.get("LUMA_SMOKE_ISLAND_REQUESTS") == "files"

    def wait(test, timeout: float) -> bool:
        deadline = monotonic() + timeout
        while monotonic() < deadline:
            QApplication.processEvents()
            if test():
                return True
            sleep(0.025)
        return bool(test())

    def keyboard(question: str, *, online: bool) -> None:
        if not wait(lambda: not chat.busy, 180):
            raise RuntimeError("The previous Assistant request is still busy")
        center.select(chat)
        center.present()
        chat.online_lookup.setChecked(online)
        chat.new_button.click()
        chat.question.setFocus()
        QTest.keyClicks(chat.question, question)
        QTest.keyClick(chat.question, Qt.Key.Key_Return)

    def spoken(question: str, *, online: bool) -> None:
        center.hide()
        settings.setValue("online_knowledge_enabled", online)
        samples = _speech(question, fixtures / "speech.wav")
        entered = Event()

        def record(**_options):
            entered.set()
            sleep(0.4)  # Let the native Listening state finish its entrance animation.
            return samples

        with patch.object(window.manager, "_can_record", return_value=True), patch("luma.gui.voice_worker.record_audio", record):
            window.manager.start_voice(push_to_talk=True)
            if not wait(entered.is_set, 4):
                raise RuntimeError("Luma did not accept the speech fixture")

    def review(key: str, expected: tuple[str, ...], *, detail: str = "", timeout: float = 50) -> bool:
        panel = renderer._panel
        observed: list[str] = []

        def result() -> bool:
            nonlocal panel
            panel = renderer._panel
            label = str(renderer._label.stringValue()) if renderer._label is not None else ""
            if label and label not in observed:
                observed.append(label)
                if _onscreen_window(panel) and any(stage in label for stage in ("Searching", "Reading", "Listening", "Loading")):
                    _save_native_view(panel, folder / f"{key}-progress.png")
            return any(label.startswith(title) for title in expected)

        got_result = wait(result, timeout)
        QTest.qWait(290)
        native = _onscreen_window(panel)
        screen = renderer._screen()
        row_text = str(renderer._detail.stringValue()) if renderer._detail is not None else ""
        bounds = dict(native[quartz.kCGWindowBounds]) if native else {}
        display = screen.deviceDescription().get("NSScreenNumber") if screen is not None else None
        frame = quartz.CGDisplayBounds(display) if display is not None else None
        contained = bool(frame is not None and bounds and quartz.CGRectContainsRect(
            frame, quartz.CGRectMake(bounds["X"], bounds["Y"], bounds["Width"], bounds["Height"]),
        ))
        screenshot = bool(got_result and native and _save_native_view(panel, folder / f"{key}.png"))
        disappeared = wait(lambda: panel is not None and not panel.isVisible(), 14)
        reports[key] = {"observed": observed, "result": row_text, "bounds": bounds,
                        "display": str(screen.localizedName()) if screen is not None else None,
                        "visible": bool(native), "on_target_display": contained, "disappeared": disappeared}
        (folder / "request-matrix.json").write_text(json.dumps(reports, indent=2), encoding="utf-8")
        checks[key] = got_result and bool(native) and contained and screenshot and disappeared and detail in row_text
        return checks[key]

    def find_document(prefix: str) -> None:
        keyboard("Find a test document.", online=False)
        review(f"{prefix}-05-files", file_results)
        checks[f"{prefix}-indexed-document"] = any(
            "a test document.txt" in center.files.results.item(row).text()
            for row in range(center.files.results.count())
        )

    def convert_image(prefix: str) -> None:
        output = folder / f"{prefix}-export"
        output.mkdir(exist_ok=True)
        center.converter.folder.setText(str(output))
        center.converter.add_files([image])
        QTest.keyClick(center.converter.convert_button, Qt.Key.Key_Space)
        review(f"{prefix}-06-convert-complete", ("Conversion complete",), detail="HEIC")
        checks[f"{prefix}-heic-output"] = any(output.glob("*.heic"))

    def spoken_conversion() -> None:
        spoken("Convert a test image to H E I C format", online=False)
        review("voice-06-convert-prepare", ("Ready to convert",))
        convert_image("voice")

    def check_wake_word() -> None:
        samples = np.pad(_speech("Luma. Luma. What is twenty plus twenty?", fixtures / "wake.wav"), (3200, 32000))
        offset = 0

        class Recording:
            def read(self, size: int):
                nonlocal offset
                sleep(0.04)
                if offset >= len(samples):
                    # A rearmed microphone hears silence after the command finishes.
                    return np.zeros(size, dtype=np.float32), False
                start, offset = offset, offset + size
                return samples[start:offset], False

        @contextmanager
        def blocks(*_args):
            yield Recording()

        center.hide()
        detected = Event()
        window.manager.wake_detected.connect(detected.set)
        try:
            with patch.object(window.manager, "_can_record", return_value=True), patch("luma.audio.wake_word.input_blocks", blocks):
                window.manager.set_wake_word_enabled(True)
                try:
                    wait(detected.is_set, 10)
                    review("voice-wake-word", ("Calculator",), detail="40", timeout=20)
                finally:
                    window.manager.set_wake_word_enabled(False)
                    wait(lambda: window.manager.wake_word_worker is None, 5)
        finally:
            window.manager.wake_detected.disconnect(detected.set)
        checks["voice-wake-word-detected"] = detected.is_set()

    try:
        for index, target in enumerate(QApplication.screens(), start=1):
            prefix = f"request-display-{index}"
            window.move(target.availableGeometry().center() - window.rect().center())
            QTest.qWait(300)
            if files_only:
                find_document(prefix)
                continue
            keyboard("What is 20 + 20?", online=False)
            review(f"{prefix}-01-calculator", ("Calculator",), detail="40")

            # Keep this probe independent of the owner's physical location and authorization.
            with patch("luma.core.controller.weather_device_location") as location:
                location.return_value.side_effect = LocationError("fixture", "unavailable")
                keyboard("What is the weather tomorrow?", online=False)
                review(f"{prefix}-02-weather", ("Weather ·",), detail="Open-Meteo")

            keyboard("What is Tesla's stock price?", online=True)
            review(f"{prefix}-03-stock", ("TSLA", "Tesla", "Check Luma"))

            keyboard("Search the internet for the latest news about Switzerland.", online=True)
            review(f"{prefix}-04-web", ("Answer ready", "Unable to connect", "Check Luma"), timeout=155)

            find_document(prefix)

            keyboard("Convert a test image to HEIC.", online=False)
            review(f"{prefix}-06-convert-prepare", ("Ready to convert",))
            convert_image(prefix)

            keyboard("Write one short sentence about a blue kite.", online=False)
            review(f"{prefix}-07-local-ai", ("Answer ready",), timeout=90)
            checks[f"{prefix}-local-reply"] = "kite" in chat.transcript.toPlainText().rsplit("Luma:", 1)[-1].casefold()

        if files_only:
            if os.environ.get("LUMA_SMOKE_ISLAND_SPEECH") == "1":
                settings.setValue(TRANSCRIPTION_LANGUAGE_KEY, "en")
                spoken("Find a test document", online=False)
                review("voice-05-files", file_results)
                spoken_conversion()
                check_wake_word()
            return checks

        keyboard("What is 20 + 20?", online=False)
        first = wait(lambda: renderer._detail is not None and "40" in renderer._detail.stringValue(), 5)
        QTest.qWait(3500)
        keyboard("What is 19 + 23?", online=False)
        QTest.qWait(2300)
        second = bool(_onscreen_window(renderer._panel) and renderer._detail is not None
                      and "42" in renderer._detail.stringValue())
        checks["consecutive-requests-survive-the-older-timer"] = first and second
        wait(lambda: _onscreen_window(renderer._panel) is None, 8)

        if os.environ.get("LUMA_SMOKE_ISLAND_ACOUSTIC") == "1":
            from hardware_smoke import _acoustic

            center.hide()
            for name, wake_word, expected in (("push-to-talk", False, 42), ("wake-word", True, 17)):
                reports[name] = _acoustic(window, "en", expected, wake=wake_word)

        if os.environ.get("LUMA_SMOKE_ISLAND_SPEECH") == "1":
            settings.setValue(TRANSCRIPTION_LANGUAGE_KEY, "en")
            spoken("What is twenty plus twenty?", online=False)
            review("voice-01-calculator", ("Calculator",), detail="40")

            with patch("luma.core.controller.weather_device_location") as location:
                location.return_value.side_effect = LocationError("fixture", "unavailable")
                spoken("What is the weather tomorrow?", online=False)
                review("voice-02-weather", ("Weather ·",), detail="Open-Meteo")

            spoken("What is Tesla's stock price?", online=True)
            review("voice-03-stock", ("TSLA", "Tesla", "Check Luma"))
            spoken("Search the internet for the latest news about Switzerland", online=True)
            review("voice-04-web", ("Answer ready", "Unable to connect", "Check Luma"), timeout=155)
            spoken("Find a test document", online=False)
            review("voice-05-files", file_results)
            spoken_conversion()
            spoken("Write one short sentence about a blue kite", online=False)
            review("voice-07-local-ai", ("Answer ready",), timeout=90)
            checks["voice-local-reply"] = "kite" in (window._last_response or "").casefold()

            check_wake_word()
    finally:
        window.move(initial_position)
        (folder / "request-matrix.json").write_text(json.dumps(reports, indent=2), encoding="utf-8")
    return checks
