"""Keep Awake controls hosted in the existing Settings panel."""

import sys

from PySide6.QtCore import QSettings, Signal
from PySide6.QtWidgets import (
    QCheckBox,
    QComboBox,
    QFormLayout,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QPushButton,
    QSpinBox,
    QWidget,
)

from luma.diagnostics import Request


class PowerSettings(QWidget):
    start_requested = Signal(object)
    stop_requested = Signal()

    def __init__(self, settings: QSettings) -> None:
        super().__init__()
        form = QFormLayout(self)
        self.status = QLabel("Keep Awake is inactive", wordWrap=True)
        form.addRow(self.status)
        self.mode = QComboBox()
        self.mode.setAccessibleName("Keep Awake session type")
        for label, mode in (
            ("15 minutes", 15), ("30 minutes", 30), ("1 hour", 60), ("2 hours", 120),
            ("4 hours", 240), ("8 hours", 480), ("Indefinitely", "indefinite"), ("Custom duration", "custom"),
            ("Until a time", "until"), ("While an app runs", "application"),
            ("While a Luma task runs", "task"), ("While a Luma update downloads", "download"),
        ):
            self.mode.addItem(label, mode)
        form.addRow("Run for", self.mode)
        self.minutes = QSpinBox(minimum=1, maximum=1440, value=60, suffix=" min")
        self.minutes.setAccessibleName("Custom duration")
        form.addRow(self.minutes)
        self.target = QLineEdit()
        form.addRow(self.target)

        def mode_changed() -> None:
            current = self.mode.currentData()
            form.setRowVisible(self.minutes, current == "custom")
            form.setRowVisible(self.target, current in {"until", "application"})
            self.target.setPlaceholderText("18:30 or tomorrow morning" if current == "until" else "Running app name")
            self.target.setAccessibleName("End time" if current == "until" else "Running app name")

        self.mode.currentIndexChanged.connect(mode_changed)
        mode_changed()

        buttons = QHBoxLayout()
        start = QPushButton("Start session")
        start.clicked.connect(self._start)
        buttons.addWidget(start)
        self.stop = QPushButton("End session")
        self.stop.setEnabled(False)
        self.stop.clicked.connect(self.stop_requested.emit)
        buttons.addWidget(self.stop)
        form.addRow(buttons)

        for name, label, default in (
            ("system", "Prevent automatic system sleep", True), ("display", "Prevent automatic display sleep", False),
            ("ac", "End the session when external power is disconnected", False),
        ):
            item = QCheckBox(label)
            item.setChecked(settings.value(f"awake/{name}", default, type=bool) is True)
            item.toggled.connect(lambda value, key=name: settings.setValue(f"awake/{key}", value))
            form.addRow(item)
        battery = QSpinBox(minimum=10, maximum=90, suffix="%")
        saved = settings.value("awake/battery", 20, type=int)
        battery.setValue(saved if isinstance(saved, int) else 20)
        battery.valueChanged.connect(lambda value: settings.setValue("awake/battery", value))
        form.addRow("Battery cutoff", battery)

        self.lid = QCheckBox("Use macOS clamshell mode for this session")
        form.addRow(self.lid)
        self.lid.setVisible(sys.platform == "darwin")
        limitations = (
            "Clamshell mode requires external power, a connected display, and external input. "
            "Keep the Mac ventilated. Never run it closed inside a bag or sleeve."
            if sys.platform == "darwin" else "Windows controls what happens when the lid closes."
        )
        form.addRow(QLabel("Screen locking stays available. " + limitations, wordWrap=True))

    def _start(self) -> None:
        mode = self.mode.currentData()
        lid = self.lid.isVisible() and self.lid.isChecked()
        if isinstance(mode, int) or mode == "custom":
            minutes = mode if isinstance(mode, int) else self.minutes.value()
            request = Request("keep", minutes * 60, closed_lid=lid)
        else:
            request = Request("keep", session=str(mode), target=self.target.text().strip(), closed_lid=lid)
        self.start_requested.emit(request)

    def show_session(self, label: str, conditions: str = "", *, active: bool = False) -> None:
        self.status.setText("\n".join(value for value in (label, conditions) if value) or "Keep Awake is inactive")
        self.stop.setEnabled(active)
