"""Persistente GUI-Einstellungen und sichere Fensterpositionierung."""

from __future__ import annotations

from dataclasses import dataclass
from typing import cast

from PySide6.QtCore import QPoint, QRect, QSettings
from PySide6.QtWidgets import QApplication, QWidget

from luma.paths import application_settings

RESPONSE_DURATIONS = (4, 8, 15, 30, 0)
# Preferences left by the removed OpenAI and Anthropic integrations. Saved API keys
# stay in the system credential vault; no code reads them.
RETIRED_KEYS = (
    "integrations/cloud-openai/model", "integrations/cloud-anthropic/model",
    "screen/cloud_provider", "screen/cloud_model",
)


@dataclass(frozen=True)
class WindowPreferences:
    always_on_top: bool
    wake_word_enabled: bool
    microphone_name: str | None
    response_seconds: int = 8


class WindowSettings:
    def __init__(self, settings: QSettings | None = None) -> None:
        self.settings = settings if settings is not None else application_settings()

    def load(self) -> WindowPreferences:
        for key in RETIRED_KEYS:
            self.settings.remove(key)
        saved_name = cast(str, self.settings.value("microphone_name", "", type=str))
        duration = self.settings.value("response_seconds", 8, type=int)
        return WindowPreferences(
            always_on_top=cast(bool, self.settings.value("always_on_top", False, type=bool)),
            wake_word_enabled=cast(bool, self.settings.value("wake_word_enabled", False, type=bool)),
            microphone_name=saved_name or None,
            response_seconds=duration if duration in RESPONSE_DURATIONS else 8,
        )

    def save_always_on_top(self, enabled: bool) -> None:
        self.settings.setValue("always_on_top", enabled)

    def save_wake_word(self, enabled: bool) -> None:
        self.settings.setValue("wake_word_enabled", enabled)

    def save_microphone(self, name: str | None) -> None:
        self.settings.setValue("microphone_name", name or "")

    def save_response_seconds(self, seconds: int) -> None:
        if seconds not in RESPONSE_DURATIONS:
            raise ValueError("Unsupported response duration")
        self.settings.setValue("response_seconds", seconds)

    def save_position(self, position: QPoint) -> None:
        self.settings.setValue("window_position", position)

    def restore_position(self, window: QWidget) -> None:
        position = self.settings.value("window_position")
        screens = QApplication.screens()
        if isinstance(position, QPoint):
            rectangle = QRect(position, window.size())
            if any(screen.availableGeometry().contains(rectangle) for screen in screens):
                window.move(position)
                return

        screen = QApplication.primaryScreen()
        if screen is None:
            return
        available = screen.availableGeometry()
        window.move(
            available.x() + (available.width() - window.width()) // 2,
            available.y() + (available.height() - window.height()) // 2,
        )
