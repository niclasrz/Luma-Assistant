"""Speak on demand through the desktop's installed offline voices."""

from __future__ import annotations

import sys
from typing import TYPE_CHECKING

from PySide6.QtCore import QLocale, QObject, Signal

if TYPE_CHECKING:
    from PySide6.QtTextToSpeech import QTextToSpeech


class SpeechPlayer(QObject):
    active_changed = Signal(bool)
    unavailable = Signal(str)

    def __init__(self, parent: QObject | None = None) -> None:
        super().__init__(parent)
        self._engine: QTextToSpeech | None = None
        self.active = False

    def play(self, text: str, language: str) -> None:
        if not text.strip():
            return
        try:
            from PySide6.QtTextToSpeech import QTextToSpeech
        except ImportError:
            self.unavailable.emit("Local speech is unavailable in this build.")
            return
        if self._engine is None:
            name = {"darwin": "darwin", "win32": "sapi"}.get(sys.platform)
            if name is None or name not in QTextToSpeech.availableEngines():
                self.unavailable.emit("Local speech is unavailable on this computer.")
                return
            self._engine = QTextToSpeech(name, self)
            self._engine.stateChanged.connect(self._state_changed)

        engine = self._engine
        default = QLocale.system()
        locale = QLocale(language) if language in {"en_US", "de_DE"} else (
            default if default.language() in {QLocale.Language.English, QLocale.Language.German} else QLocale("en_US")
        )
        locales = [item for item in engine.availableLocales() if item.language() == locale.language()]
        if not locales:
            self.unavailable.emit("Install a voice for the selected language in your system settings.")
            return
        engine.setLocale(locale if locale in locales else locales[0])
        self._set_active(True)
        engine.say(text)
        if engine.state() == QTextToSpeech.State.Error:
            self._state_changed(engine.state())

    def stop(self) -> None:
        if self._engine is not None and self.active:
            self._engine.stop()
            self._set_active(False)

    def _state_changed(self, state: QTextToSpeech.State) -> None:
        from PySide6.QtTextToSpeech import QTextToSpeech

        if state in (QTextToSpeech.State.Ready, QTextToSpeech.State.Error):
            self._set_active(False)
        if state == QTextToSpeech.State.Error:
            self.unavailable.emit("Luma could not use the selected system voice.")

    def _set_active(self, active: bool) -> None:
        if active != self.active:
            self.active = active
            self.active_changed.emit(active)
