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
    ATTENTION = "attention"


# Each cue is a few soft, bell-like notes: (pitch in Hz, start and length in seconds).
# Good news rises, finished tasks climb a major triad, errors fall gently.
_NOTES: dict[Cue, tuple[tuple[float, float, float], ...]] = {
    Cue.STARTUP: ((523.25, 0.0, 0.12), (783.99, 0.07, 0.16)),
    Cue.SHUTDOWN: ((783.99, 0.0, 0.12), (523.25, 0.07, 0.16)),
    Cue.WAKE: ((1318.51, 0.0, 0.07),),
    Cue.LISTENING: ((880.0, 0.0, 0.045),),
    Cue.RESPONSE: ((1046.5, 0.0, 0.11), (1318.51, 0.06, 0.15)),
    Cue.TASK: ((1046.5, 0.0, 0.09), (1318.51, 0.05, 0.09), (1567.98, 0.10, 0.14)),
    Cue.ERROR: ((440.0, 0.0, 0.12), (349.23, 0.08, 0.16)),
    Cue.ATTENTION: ((987.77, 0.0, 0.08), (987.77, 0.11, 0.10)),
}
_PEAK = 3_000
_ATTACK = 0.004
_RELEASE = 0.012

# Trackpad patterns as (AppKit pattern, delay in ms). Each event has its own rhythm, so it can
# be told apart by touch alone: one tap to listen, a light double for an answer, a rising
# triple when a task is done, two slow taps for an error.
_GENERIC, _ALIGNMENT, _LEVEL = "generic", "alignment", "level"
_HAPTICS: dict[Cue, tuple[tuple[str, int], ...]] = {
    Cue.STARTUP: ((_ALIGNMENT, 0), (_LEVEL, 110)),
    Cue.SHUTDOWN: ((_LEVEL, 0),),
    Cue.WAKE: ((_ALIGNMENT, 0),),
    Cue.LISTENING: ((_GENERIC, 0),),
    Cue.RESPONSE: ((_LEVEL, 0), (_ALIGNMENT, 90)),
    Cue.TASK: ((_LEVEL, 0), (_LEVEL, 80), (_ALIGNMENT, 170)),
    Cue.ERROR: ((_GENERIC, 0), (_GENERIC, 240)),
    Cue.ATTENTION: ((_ALIGNMENT, 0), (_ALIGNMENT, 140)),
}


def _note_envelope(position: float, length: float) -> float:
    """A quick attack, a bell-like decay and a short fade that ends exactly at silence."""
    if position <= 0 or position >= length:
        return 0.0
    attack = min(1.0, position / _ATTACK)
    release = min(1.0, (length - position) / _RELEASE)
    return attack * math.exp(-4.0 * position / length) * math.sin(math.pi / 2 * release)


def write_tone(path: Path, cue: Cue) -> None:
    notes = _NOTES[cue]
    sample_rate = 24_000
    count = round(max(start + length for _, start, length in notes) * sample_rate) + 1
    mixed = [0.0] * count
    for pitch, start, length in notes:
        first = round(start * sample_rate)
        for index in range(first, min(count, first + round(length * sample_rate) + 1)):
            position = (index - first) / sample_rate
            phase = math.tau * pitch * position
            mixed[index] += _note_envelope(position, length) * (
                math.sin(phase) + 0.22 * math.sin(2 * phase) + 0.06 * math.sin(3 * phase))
    loudest = max(abs(value) for value in mixed) or 1.0
    samples = array("h", (round(_PEAK * value / loudest) for value in mixed))
    samples[0] = samples[-1] = 0
    if sys.byteorder == "big":
        samples.byteswap()
    with wave.open(str(path), "wb") as output:
        output.setparams((1, 2, sample_rate, count, "NONE", "not compressed"))
        output.writeframes(samples.tobytes())


class InteractionFeedback(QObject):
    shutdown_finished = Signal()
    preferences_changed = Signal()

    def __init__(self, settings: QSettings, parent: QObject | None = None) -> None:
        super().__init__(parent)
        self.settings = settings
        self._sound: QSoundEffect | None = None
        self._files: QTemporaryDir | None = None
        self._pending: Cue | None = None
        self._pending_until = 0.0
        self._last_played = 0.0
        self._last_haptic = 0.0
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
            self.enabled("sounds", True) and not self.enabled("quiet") and self.volume > 0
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
        """Give the cue's haptic pattern and, where sounds are allowed, its tone."""
        self.haptic(cue)
        return self._play_sound(cue)

    def _play_sound(self, cue: Cue) -> bool:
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
        self.preferences_changed.emit()
        if self._sound is None:
            return
        self._sound.setVolume(self.volume / 100)
        if not self._allows_sound(self._pending or Cue.RESPONSE):
            self.stop()

    def capture_active(self, active: bool) -> None:
        self._capturing = active

    def stop(self) -> None:
        self._pending = None
        if self._sound is not None:
            self._sound.stop()

    def _allows_haptics(self) -> bool:
        # Haptics are silent, so Quiet mode keeps them, as a phone's silent switch does.
        return QGuiApplication.platformName() == "cocoa" and self.enabled("haptics", True)

    def haptic(self, cue: Cue) -> bool:
        if self.shutting_down and cue is not Cue.SHUTDOWN or not self._allows_haptics():
            return False
        now = time.monotonic()
        if now - self._last_haptic < 0.15:
            return False
        self._last_haptic = now
        for kind, delay in _HAPTICS[cue]:
            if delay:
                QTimer.singleShot(delay, self, lambda kind=kind: self._perform(kind))
            else:
                self._perform(kind)
        return True

    def haptic_click(self) -> None:
        """A single tap when the orb is pressed."""
        if self._allows_haptics():
            self._perform(_GENERIC)

    def _perform(self, kind: str) -> None:
        try:
            appkit = import_module("AppKit")
            pattern = {
                _GENERIC: appkit.NSHapticFeedbackPatternGeneric,
                _ALIGNMENT: appkit.NSHapticFeedbackPatternAlignment,
                _LEVEL: appkit.NSHapticFeedbackPatternLevelChange,
            }[kind]
            appkit.NSHapticFeedbackManager.defaultPerformer().performFeedbackPattern_performanceTime_(
                pattern, appkit.NSHapticFeedbackPerformanceTimeNow,
            )
        except (ImportError, AttributeError, RuntimeError, KeyError):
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
