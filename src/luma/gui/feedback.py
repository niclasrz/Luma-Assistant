"""Short original tones and opt-in trackpad feedback."""

from __future__ import annotations

import math
import sys
import time
import wave
from array import array
from enum import StrEnum
from importlib import import_module
from pathlib import Path
from typing import TYPE_CHECKING

from PySide6.QtCore import QObject, QSettings, QTemporaryDir, QTimer, QUrl, Signal
from PySide6.QtGui import QGuiApplication

if TYPE_CHECKING:
    from PySide6.QtMultimedia import QSoundEffect


class Cue(StrEnum):
    STARTUP = "startup"
    SHUTDOWN = "shutdown"
    WAKE = "wake"
    LISTENING = "listening"
    RESPONSE = "response"
    ERROR = "error"
    TASK = "task"


# Durations in seconds and a start/end pitch in Hz. The window softens both edges.
_TONES = {
    Cue.STARTUP: (0.15, 392, 587),
    Cue.SHUTDOWN: (0.14, 523, 330),
    Cue.WAKE: (0.05, 523, 659),
    Cue.LISTENING: (0.045, 698, 698),
    Cue.RESPONSE: (0.10, 523, 784),
    Cue.ERROR: (0.11, 392, 294),
    Cue.TASK: (0.12, 440, 659),
}


def write_tone(path: Path, cue: Cue) -> None:
    duration, low, high = _TONES[cue]
    sample_rate = 24_000
    count = round(duration * sample_rate)
    samples = array("h")
    for index in range(count):
        position = index / (count - 1)
        phase = math.tau * (index / sample_rate) * (low + (high - low) * position / 2)
        envelope = math.sin(math.pi * position) ** 2
        samples.append(round(3_600 * envelope * (0.88 * math.sin(phase) + 0.12 * math.sin(2 * phase))))
    if sys.byteorder == "big":
        samples.byteswap()
    with wave.open(str(path), "wb") as output:
        output.setparams((1, 2, sample_rate, count, "NONE", "not compressed"))
        output.writeframes(samples.tobytes())


class InteractionFeedback(QObject):
    shutdown_finished = Signal()

    def __init__(self, settings: QSettings, parent: QObject | None = None) -> None:
        super().__init__(parent)
        self.settings = settings
        self._sound: QSoundEffect | None = None
        self._files: QTemporaryDir | None = None
        self._pending: Cue | None = None
        self._pending_until = 0.0
        self._last_played = 0.0
        self._speaking = False
        self._capturing = False
        self._shutdown = QTimer(self)
        self._shutdown.setSingleShot(True)
        self._shutdown.timeout.connect(self._release)

    def enabled(self, key: str, default: bool = False) -> bool:
        return self.settings.value(f"feedback/{key}", default, type=bool) is True

    @property
    def volume(self) -> int:
        value = self.settings.value("feedback/volume", 25, type=int)
        return max(0, min(100, value)) if isinstance(value, int) else 25

    @property
    def shutting_down(self) -> bool:
        return self._shutdown.isActive()

    def _allows_sound(self, cue: Cue) -> bool:
        mic_cue = cue in (Cue.WAKE, Cue.LISTENING)
        return (
            self.enabled("sounds", True) and not self.enabled("quiet") and not self._speaking and self.volume > 0
            and (mic_cue or not self._capturing) and (not mic_cue or self.enabled("mic_cues"))
        )

    def _create_player(self) -> QSoundEffect | None:
        if QGuiApplication.platformName() in {"offscreen", "minimal"}:
            return None
        try:
            from PySide6.QtMultimedia import QMediaDevices, QSoundEffect
        except ImportError:
            return None
        if QMediaDevices.defaultAudioOutput().isNull():
            return None
        sound = QSoundEffect(self)
        sound.statusChanged.connect(self._play_pending)
        return sound

    def play(self, cue: Cue) -> bool:
        if self.shutting_down or not self._allows_sound(cue):
            return False
        now = time.monotonic()
        if self._pending is not None and now > self._pending_until:
            self._pending = None
        if cue is not Cue.SHUTDOWN and (self._pending is not None or now - self._last_played < 0.16):
            return False
        if self._sound is None:
            self._sound = self._create_player()
        sound = self._sound
        if sound is None or sound.isPlaying():
            return False
        if self._files is None:
            self._files = QTemporaryDir()
            if not self._files.isValid():
                self._files = None
                return False
        path = Path(self._files.filePath(f"{cue.value}.wav"))
        try:
            if not path.exists():
                write_tone(path, cue)
        except OSError:
            return False
        self._pending = cue
        self._pending_until = now + 0.22
        sound.setVolume(self.volume / 100)
        url = QUrl.fromLocalFile(str(path))
        if sound.source() != url:
            sound.setSource(url)
        self._play_pending()
        return sound.status() in (sound.Status.Ready, sound.Status.Loading)

    def _play_pending(self) -> None:
        cue, sound = self._pending, self._sound
        if cue is None or sound is None:
            return
        if sound.status() == sound.Status.Loading:
            return
        self._pending = None
        if sound.status() == sound.Status.Ready and time.monotonic() <= self._pending_until and self._allows_sound(cue):
            self._last_played = time.monotonic()
            sound.play()

    def settings_changed(self) -> None:
        if self._sound is None:
            return
        self._sound.setVolume(self.volume / 100)
        if not self._allows_sound(self._pending or Cue.RESPONSE):
            self.stop()

    def speech_active(self, active: bool) -> None:
        self._speaking = active
        if active:
            self.stop()

    def capture_active(self, active: bool) -> None:
        self._capturing = active

    def stop(self) -> None:
        self._pending = None
        if self._sound is not None:
            self._sound.stop()

    def haptic_click(self) -> None:
        if QGuiApplication.platformName() != "cocoa" or not self.enabled("haptics") or self.enabled("quiet"):
            return
        try:
            appkit = import_module("AppKit")
            appkit.NSHapticFeedbackManager.defaultPerformer().performFeedbackPattern_performanceTime_(
                appkit.NSHapticFeedbackPatternGeneric, appkit.NSHapticFeedbackPerformanceTimeNow,
            )
        except (ImportError, AttributeError, RuntimeError):
            return

    def begin_shutdown(self) -> None:
        self.stop()
        self._capturing = False
        if self.play(Cue.SHUTDOWN):
            self._shutdown.start(240)
        else:
            self._release()

    def _release(self) -> None:
        self.stop()
        if self._sound is not None:
            self._sound.setSource(QUrl())
            self._sound.deleteLater()
            self._sound = None
        if self._files is not None:
            self._files.remove()
            self._files = None
        self.shutdown_finished.emit()
