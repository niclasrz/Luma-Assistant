"""Exercise granted macOS hardware paths using only Luma-owned fixtures."""

import os
import re
import subprocess
from collections.abc import Callable
from importlib import import_module
from pathlib import Path
from threading import Thread
from time import monotonic
from typing import TYPE_CHECKING

from PySide6.QtCore import QEventLoop, QTimer
from PySide6.QtGui import QFont, QTextCursor
from PySide6.QtWidgets import QLabel, QTextEdit

from luma.audio.macos_permissions import MacOSMicrophonePermission
from luma.audio.speech_to_text import TRANSCRIPTION_LANGUAGE_KEY
from luma.core.permissions import PermissionStatus

if TYPE_CHECKING:
    from luma.gui.window import LumaWindow


def _wait(condition: Callable[[], bool], timeout: float) -> bool:
    if condition():
        return True
    loop = QEventLoop()
    timer = QTimer()
    deadline = monotonic() + timeout
    timer.timeout.connect(lambda: loop.quit() if condition() or monotonic() >= deadline else None)
    timer.start(25)
    loop.exec()
    timer.stop()
    return condition()


def _acoustic(window: "LumaWindow", language: str, expected: int, *, wake: bool = False, storage: bool = False) -> str:
    import sounddevice

    if MacOSMicrophonePermission().status() is not PermissionStatus.GRANTED:
        return "blocked: microphone permission"
    input_device = sounddevice.query_devices(kind="input")
    output_device = sounddevice.query_devices(kind="output")
    if "MacBook" not in str(input_device["name"]) or "MacBook" not in str(output_device["name"]):
        return "blocked: select the built-in speakers and microphone for automated playback"
    phrases = {
        "en": ("Samantha", "What is seven times six?"),
        "de": ("Anna", "Was ist acht mal sieben?"),
    }
    voice, phrase = phrases[language]
    if storage:
        phrase = "Find old installers." if language == "en" else "Finde alte Installationsdateien."
    if wake:
        phrase = "Luma. Luma. What is nine plus eight?"
    settings = window.window_settings.settings
    settings.setValue(TRANSCRIPTION_LANGUAGE_KEY, language)
    manager = window.manager
    state = {"listening": False, "wake": False, "error": False, "result": False, "seen": False}

    def listen() -> None:
        state["listening"] = True

    def detected() -> None:
        state["wake"] = True

    def answer(text: str) -> None:
        state["seen"] = True
        if storage:
            center = window._command_center
            state["result"] = bool(
                center and center.is_selected(center.storage) and center.storage.filter.currentData() == "installers"
                and "Opened Storage" in text
            )
            return
        state["result"] = bool(re.search(rf"(?<!\d){expected}(?!\d)\s*\.?$", text))

    def failed(_text: str) -> None:
        state["error"] = True

    manager.listening_started.connect(listen)
    manager.wake_detected.connect(detected)
    manager.result_ready.connect(answer)
    manager.voice_error.connect(failed)
    playback = None
    try:
        if wake:
            manager.set_wake_word_enabled(True)
            if not _wait(lambda: manager.wake_word_worker is not None, 3):
                return "failed: wake worker did not start"
        else:
            manager.start_voice(push_to_talk=True)
            if not _wait(lambda: state["listening"], 3):
                return "failed: voice worker did not enter listening"
        _wait(lambda: state["error"], 1.1)
        playback = subprocess.Popen(
            ["/usr/bin/say", "-v", voice, "-r", "145", phrase],
            stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
        )
        if not _wait(lambda: playback.poll() is not None, 10) or playback.returncode != 0:
            return "blocked: system test phrase playback did not finish"
        if not wake:
            _wait(lambda: state["error"], 0.2)
            manager.release_voice()
        _wait(lambda: state["seen"] or state["error"], 14)
        if wake and not state["wake"]:
            return "failed: acoustic wake word not recognized"
        if state["result"]:
            return "verified"
        if state["seen"]:
            return "failed: recognized command did not produce the expected result"
        return "failed: audio or recognition did not produce a command"
    finally:
        if playback is not None and playback.poll() is None:
            playback.terminate()
            playback.wait(timeout=2)
        manager.set_wake_word_enabled(False)
        manager.cancel_voice()
        _wait(lambda: manager.voice_worker is None and manager.wake_word_worker is None, 6)
        manager.listening_started.disconnect(listen)
        manager.wake_detected.disconnect(detected)
        manager.result_ready.disconnect(answer)
        manager.voice_error.disconnect(failed)
        settings.remove(TRANSCRIPTION_LANGUAGE_KEY)


def _global_shortcut() -> str:
    from luma.selection.shortcut import register

    quartz = import_module("Quartz")
    if not quartz.CGPreflightPostEventAccess():
        return "blocked: keyboard event posting permission"
    activated = []
    try:
        binding = register("L", lambda: activated.append(True), purpose="panel")
    except OSError:
        return "blocked: test shortcut already in use"
    try:
        # Command–Shift–L. Exclusive registration confines the chord to Luma.
        for pressed in (True, False):
            event = quartz.CGEventCreateKeyboardEvent(None, 37, pressed)
            quartz.CGEventSetFlags(event, quartz.kCGEventFlagMaskCommand | quartz.kCGEventFlagMaskShift)
            quartz.CGEventPost(quartz.kCGHIDEventTap, event)
        return "verified" if _wait(lambda: bool(activated), 3) else "failed: chord not delivered"
    finally:
        binding.close()


def _fixture_capture() -> str:
    from luma.screen.macos import MacCapture, recognize

    kit = import_module("ScreenCaptureKit")
    quartz = import_module("Quartz")
    if not quartz.CGPreflightScreenCaptureAccess():
        return "blocked: Screen Recording permission"
    fixture = QLabel("Luma capture fixture 7842")
    fixture.setWindowTitle("Luma Release Capture Fixture")
    fixture.setFont(QFont("Helvetica", 26))
    fixture.setStyleSheet("background: white; color: black; padding: 24px")
    fixture.resize(520, 120)
    fixture.show()
    window_id = import_module("objc").objc_object(c_void_p=int(fixture.winId())).window().windowNumber()
    content_ready = []
    image_ready = []
    capture = MacCapture.__new__(MacCapture)
    capture.kit = kit
    capture.quartz = quartz
    capture.foundation = import_module("Foundation")
    capture.started = False
    capture.callback = lambda image, _error: image_ready.append(image)
    try:
        kit.SCShareableContent.getCurrentProcessShareableContentWithCompletionHandler_(
            lambda content, _error: content_ready.append(content),
        )
        if not _wait(lambda: bool(content_ready), 4) or content_ready[0] is None:
            return "failed: could not list this process's capture sources"
        source = next((item for item in content_ready[0].windows() if item.windowID() == window_id), None)
        if source is None:
            return "failed: disposable capture window was unavailable"
        # Programmatically constructed filters can have a zero contentRect.
        # This fixture supplies the size of its own window. Production picker
        # captures continue to use the size the system supplies.
        config = kit.SCStreamConfiguration.alloc().init()
        config.setWidth_(round(fixture.width() * fixture.devicePixelRatioF()))
        config.setHeight_(round(fixture.height() * fixture.devicePixelRatioF()))
        config.setCapturesAudio_(False)
        config.setShowsCursor_(False)
        filter_ = kit.SCContentFilter.alloc().initWithDesktopIndependentWindow_(source)
        kit.SCScreenshotManager.captureImageWithFilter_configuration_completionHandler_(filter_, config, capture._snapshot_done)
        if not _wait(lambda: bool(image_ready), 6) or image_ready[0] is None:
            return "failed: screen capture did not return fixture pixels"
        with image_ready[0] as image:
            return "verified" if "capture fixture 7842" in recognize(image, "en").casefold() else "failed: fixture OCR mismatch"
    finally:
        capture.callback = None
        fixture.close()


def _fixture_selection() -> str:
    from luma.selection import CaptureError, Source
    from luma.selection.macos import MacSelection

    if not import_module("ApplicationServices").AXIsProcessTrusted():
        return "blocked: Accessibility permission"
    phrase = "Disposable Luma selection 9274"
    fixture = QTextEdit()
    fixture.setWindowTitle("Luma Release Selection Fixture")
    fixture.setPlainText(phrase)
    fixture.resize(410, 100)
    fixture.show()
    fixture.activateWindow()
    fixture.setFocus()
    cursor = fixture.textCursor()
    cursor.select(QTextCursor.SelectionType.Document)
    fixture.setTextCursor(cursor)
    outcome: list[str] = []

    def read() -> None:
        try:
            text = MacSelection().selected_text(Source("luma-test-fixture", "Luma", os.getpid()))
            outcome.append("verified" if text == phrase else "failed: selected fixture text differed")
        except CaptureError as error:
            outcome.append(f"blocked: native extraction from the Qt fixture ({error.status.name})")
        except (AttributeError, OSError, RuntimeError, TypeError, ValueError) as error:
            outcome.append(f"failed: {type(error).__name__}")

    try:
        if not _wait(fixture.hasFocus, 2):
            return "blocked: desktop did not focus the disposable selection"
        worker = Thread(target=read, daemon=True)
        worker.start()
        return outcome[0] if _wait(lambda: bool(outcome), 4) else "failed: native selection timed out"
    finally:
        fixture.close()


def _live_web(window: "LumaWindow") -> str:
    center = window._command_center
    if center is None:
        return "failed: Assistant panel unavailable"
    chat = center.chat
    original = chat.online_lookup.isChecked()
    chat.online_lookup.setChecked(True)
    try:
        chat.question.setText("What is the latest version of numpy?")
        chat.send_button.click()
        if not _wait(lambda: not chat.busy, 35):
            chat.cancel()
            return "failed: live web answer timed out"
        messages = chat.store.messages(chat.active_id) if chat.active_id is not None else []
        if messages and messages[-1].role == "assistant" and any(source.read for source in messages[-1].sources):
            return "verified"
        return "failed: the live query did not publish a read source"
    finally:
        chat.online_lookup.setChecked(original)


def exercise(window: "LumaWindow", data: Path, existing_models: Path) -> dict[str, str]:
    if not existing_models.is_dir():
        return {"acoustic": "blocked: production model cache unavailable"}
    models = data / "Luma-Assistant" / "models"
    models.symlink_to(existing_models, target_is_directory=True)
    os.environ["HF_HUB_OFFLINE"] = "1"
    results = {}
    if os.environ.get("LUMA_SMOKE_HARDWARE_AUDIO") == "storage":
        center = window._command_center
        if center is None:
            return {"storage": "blocked: Assistant panel unavailable"}
        # Acoustic acceptance tests routing, without scanning the user's disk.
        center.storage.started = True
        for language in ("en", "de"):
            center.select(center.chat)
            center.storage.request("all")
            results[language] = _acoustic(window, language, 0, storage=True)
        return results
    checks = [
        ("global_shortcut", _global_shortcut),
        ("screen_capture_and_ocr", _fixture_capture),
        ("selected_text_native_fixture", _fixture_selection),
        ("live_web", lambda: _live_web(window)),
    ]
    if os.environ.get("LUMA_SMOKE_HARDWARE_AUDIO") != "0":
        checks[:0] = [
            ("english_microphone", lambda: _acoustic(window, "en", 42)),
            ("german_microphone", lambda: _acoustic(window, "de", 56)),
            ("wake_word", lambda: _acoustic(window, "en", 17, wake=True)),
        ]
    for name, run in checks:
        try:
            results[name] = run()
        except (AttributeError, OSError, RuntimeError, TypeError, ValueError) as error:
            results[name] = f"failed: {type(error).__name__}"
    return results
