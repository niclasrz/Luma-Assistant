"""Short original tones and opt-in trackpad feedback."""

from __future__ import annotations

import logging
import time
from enum import StrEnum
from importlib import import_module
from typing import TYPE_CHECKING

from PySide6.QtCore import QObject, QSettings, QTimer, QUrl, Signal
from PySide6.QtGui import QGuiApplication

from luma.paths import resource_path

if TYPE_CHECKING:
    from PySide6.QtMultimedia import QMediaDevices, QSoundEffect


class Cue(StrEnum):
    STARTUP = "startup"
    SHUTDOWN = "shutdown"
    WAKE = "wake"
    LISTENING = "listening"
    RESPONSE = "response"
    ERROR = "error"
    TASK = "task"
    ATTENTION = "attention"


    ACCEPTED = "accepted"
    APPROVED = "approved"
    CANCELLED = "cancelled"
    UPDATE = "update"
    AWAKE_START = "awake_start"
    AWAKE_END = "awake_end"


CUE_LABELS = {
    Cue.STARTUP: "Startup", Cue.SHUTDOWN: "Quit", Cue.WAKE: "Wake word",
    Cue.LISTENING: "Listening", Cue.ACCEPTED: "Request accepted", Cue.RESPONSE: "Answer ready",
    Cue.ATTENTION: "Clarification", Cue.TASK: "Task completed", Cue.APPROVED: "Action approved",
    Cue.CANCELLED: "Cancellation", Cue.ERROR: "Error", Cue.UPDATE: "Update available",
    Cue.AWAKE_START: "Keep Awake started", Cue.AWAKE_END: "Keep Awake ended",
}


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
    Cue.ACCEPTED: ((_LEVEL, 0), (_LEVEL, 55)),
    Cue.APPROVED: ((_ALIGNMENT, 0), (_LEVEL, 80)),
    Cue.CANCELLED: ((_LEVEL, 0), (_GENERIC, 85)),
    Cue.UPDATE: ((_LEVEL, 0), (_ALIGNMENT, 140), (_LEVEL, 240)),
    Cue.AWAKE_START: ((_ALIGNMENT, 0), (_LEVEL, 65)),
    Cue.AWAKE_END: ((_LEVEL, 0), (_ALIGNMENT, 115)),
}


class InteractionFeedback(QObject):
    shutdown_finished = Signal()
    preferences_changed = Signal()
    preview_changed = Signal(object)
    preview_message = Signal(str)

    def __init__(self, settings: QSettings, parent: QObject | None = None) -> None:
        super().__init__(parent)
        self.settings = settings
        self._sound: QSoundEffect | None = None
        self._devices: QMediaDevices | None = None
        self._preview: Cue | None = None
        self._current: Cue | None = None
        self._load_timeout = QTimer(self)
        self._load_timeout.setSingleShot(True)
        self._load_timeout.timeout.connect(self._load_failed)
        self._pending: Cue | None = None
        self._pending_until = 0.0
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

    def cue_enabled(self, cue: Cue) -> bool:
        default = self.enabled("mic_cues") if cue in (Cue.WAKE, Cue.LISTENING) else True
        return self.enabled(f"events/{cue.value}", default)

    def _mute_reason(self) -> str:
        if not self.enabled("sounds", True):
            return "Turn on Interaction sounds to hear previews."
        if self.enabled("quiet"):
            return "Quiet mode is on. Turn it off to hear previews."
        if self.volume == 0:
            return "Raise Sound volume to hear previews."
        return ""

    def _allows_sound(self, cue: Cue, *, preview: bool = False) -> bool:
        return not self._capturing and (not self._mute_reason() if preview else self.sound_enabled(cue))

    def _create_player(self) -> QSoundEffect | None:
        if QGuiApplication.platformName() in {"offscreen", "minimal"}:
            return None
        try:
            from PySide6.QtMultimedia import QMediaDevices, QSoundEffect
        except ImportError:
            logging.getLogger(__name__).warning("Qt audio is unavailable", exc_info=True)
            return None
        if self._devices is None:
            self._devices = QMediaDevices(self)
            self._devices.audioOutputsChanged.connect(self._output_changed)
        device = QMediaDevices.defaultAudioOutput()
        if device.isNull():
            return None
        sound = QSoundEffect(device, self)
        sound.statusChanged.connect(self._play_pending)
        sound.playingChanged.connect(self._playing_changed)
        return sound

    def play(self, cue: Cue, *, load_timeout: int = 1800) -> bool:
        self.haptic(cue)
        return False if self._preview is not None else self._play_sound(cue, load_timeout=load_timeout)

    def preview(self, cue: Cue) -> None:
        if self._preview is cue:
            self.stop()
            return
        self.stop()
        blocked = self._mute_reason()
        if not blocked and self._capturing:
            blocked = "Luma is recording. Try the preview when recording ends."
        if blocked:
            self.preview_message.emit(blocked)
            return
        self._preview = cue
        if self._play_sound(cue, preview=True):
            if self._preview is cue:
                self.preview_changed.emit(cue)
        else:
            self._end_preview()
            self.preview_message.emit("The sound could not play on the current output.")

    def _play_sound(self, cue: Cue, *, preview: bool = False, load_timeout: int = 1800) -> bool:
        if self.shutting_down or not self._allows_sound(cue, preview=preview):
            return False
        if self._sound is None:
            self._sound = self._create_player()
        sound = self._sound
        if sound is None:
            return False
        if (self._pending is not None or sound.isPlaying()) and cue in (Cue.LISTENING, Cue.RESPONSE):
            return False
        path = resource_path("assets", "sounds", f"{cue.value}.wav")
        if not path.is_file():
            logging.getLogger(__name__).warning("Packaged interaction sound missing: %s", cue.value)
            return False
        sound.stop()
        self._current = self._pending = cue
        sound.setVolume(self.volume / 100)
        url = QUrl.fromLocalFile(str(path))
        self._pending_until = time.monotonic() + load_timeout / 1000
        self._load_timeout.start(load_timeout)
        if sound.source() != url:
            sound.setSource(url)
        self._play_pending()
        return sound.status() in (sound.Status.Ready, sound.Status.Loading)

    def _play_pending(self) -> None:
        cue, sound = self._pending, self._sound
        if cue is None or sound is None or sound.status() in (sound.Status.Null, sound.Status.Loading):
            return
        if sound.status() == sound.Status.Error or time.monotonic() > self._pending_until:
            self._load_failed()
            return
        self._load_timeout.stop()
        self._pending = None
        if self._allows_sound(cue, preview=self._preview is cue) or (
            cue is Cue.WAKE and self._capturing and self.sound_enabled(cue)
        ):
            sound.play()

    def _load_failed(self) -> None:
        if self._pending is None:
            return
        logging.getLogger(__name__).warning("Interaction sound failed to load: %s", self._pending.value)
        if self._preview is not None:
            self.preview_message.emit("The sound could not load on the current output.")
        self.stop()

    def _playing_changed(self) -> None:
        if self._sound is not None and not self._sound.isPlaying() and self._pending is None:
            self._current = None
            self._end_preview()

    def _end_preview(self) -> None:
        if self._preview is not None:
            self._preview = None
            self.preview_changed.emit(None)

    def settings_changed(self) -> None:
        self.preferences_changed.emit()
        if self._sound is not None:
            self._sound.setVolume(self.volume / 100)
            if self._current is not None and not self._allows_sound(self._current, preview=self._preview is not None):
                self.stop()

    def restore_sound_defaults(self) -> None:
        for key in ("sounds", "quiet", "mic_cues", "volume", "events"):
            self.settings.remove(f"feedback/{key}")
        self.settings_changed()

    def capture_active(self, active: bool, *, keep_wake: bool = False) -> None:
        self._capturing = active
        if active and (not keep_wake or self._current is not Cue.WAKE):
            self.stop()

    def sound_enabled(self, cue: Cue) -> bool:
        return not self._mute_reason() and self.cue_enabled(cue)

    def stop(self) -> None:
        self._load_timeout.stop()
        self._pending = self._current = None
        if self._sound is not None:
            self._sound.stop()
        self._end_preview()

    def _output_changed(self) -> None:
        self._discard_player()

    def _discard_player(self) -> None:
        self.stop()
        if self._sound is not None:
            self._sound.deleteLater()
            self._sound = None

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
            self._shutdown.start(400)
        else:
            self._release()

    def _release(self) -> None:
        self._discard_player()
        self.shutdown_finished.emit()
