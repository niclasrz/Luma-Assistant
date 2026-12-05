"""Right-click menu for preferences and actions; no worker management."""

from __future__ import annotations

import logging
from collections.abc import Callable

from PySide6.QtCore import QObject, QPoint, Signal
from PySide6.QtGui import QAction, QActionGroup
from PySide6.QtWidgets import QMenu, QWidget

from luma.audio.microphone import get_input_devices


class LumaContextMenu(QObject):
    always_on_top_changed = Signal(bool)
    wake_word_changed = Signal(bool)
    microphone_changed = Signal(object)  # str | None
    quit_requested = Signal()
    show_result_requested = Signal()

    def __init__(
        self,
        parent: QWidget,
        *,
        always_on_top: bool,
        wake_word_enabled: bool,
        microphone_name: str | None,
        device_provider: Callable[[], list[str]] = get_input_devices,
    ) -> None:
        super().__init__(parent)
        self.microphone_name = microphone_name
        self._device_provider = device_provider
        self.menu = QMenu(parent)
        self._microphone_group: QActionGroup | None = None

        top = self.menu.addAction("Always on Top")
        top.setCheckable(True)
        top.setChecked(always_on_top)
        top.toggled.connect(self.always_on_top_changed.emit)

        wake = self.menu.addAction("Wake Word")
        wake.setCheckable(True)
        wake.setChecked(wake_word_enabled)
        wake.toggled.connect(self.wake_word_changed.emit)

        self.microphone_menu = self.menu.addMenu("Microphone")
        self.menu.addSeparator()
        self.show_result_action = self.menu.addAction("Show Last Result")
        self.show_result_action.setEnabled(False)
        self.show_result_action.triggered.connect(lambda: self.show_result_requested.emit())
        quit_action = self.menu.addAction("Quit Luma")
        quit_action.triggered.connect(lambda: self.quit_requested.emit())
        if microphone_name is not None:
            self.refresh_microphones()

    def set_result_available(self, available: bool) -> None:
        self.show_result_action.setEnabled(available)

    def show_at(self, widget: QWidget, position: QPoint) -> None:
        self.refresh_microphones()
        self.menu.exec(widget.mapToGlobal(position))

    def refresh_microphones(self) -> None:
        self.microphone_menu.clear()
        if self._microphone_group is not None:
            self._microphone_group.deleteLater()
        group = QActionGroup(self.microphone_menu)
        group.setExclusive(True)
        self._microphone_group = group

        default = self._add_microphone_action(group, "System Default", None)

        try:
            devices = self._device_provider()
        except Exception:
            logging.getLogger(__name__).debug("Microphone enumeration failed", exc_info=True)
            # A temporary device-list failure must not erase the saved selection.
            if self.microphone_name is not None:
                self._add_microphone_action(
                    group, f"{self.microphone_name} (not verified)",
                    self.microphone_name, enabled=False,
                )
            unavailable = self.microphone_menu.addAction("Microphone list unavailable")
            unavailable.setEnabled(False)
            return

        if self.microphone_name is not None and self.microphone_name not in devices:
            self.microphone_name = None
            self.microphone_changed.emit(None)
            default.setChecked(True)

        for device in devices:
            self._add_microphone_action(group, device, device)

    def _add_microphone_action(
        self,
        group: QActionGroup,
        label: str,
        name: str | None,
        *,
        enabled: bool = True,
    ) -> QAction:
        action = QAction(label, self.microphone_menu)
        action.setCheckable(True)
        action.setEnabled(enabled)
        action.setData(name)
        action.setChecked(name == self.microphone_name)
        group.addAction(action)
        self.microphone_menu.addAction(action)
        action.triggered.connect(lambda checked=False, selected=name: self._choose_microphone(selected))
        return action

    def _choose_microphone(self, name: str | None) -> None:
        if name == self.microphone_name:
            return
        self.microphone_name = name
        self.microphone_changed.emit(name)
