"""Custom local model controls for the existing Model Setup dialog."""

from __future__ import annotations

import logging
import sys
from contextlib import closing
from dataclasses import replace
from pathlib import Path

from PySide6.QtCore import QSettings, Qt, QThread, Signal, Slot
from PySide6.QtWidgets import (
    QComboBox,
    QFileDialog,
    QFormLayout,
    QGroupBox,
    QHBoxLayout,
    QInputDialog,
    QLabel,
    QPushButton,
)

from luma.ai.custom_models import (
    ACTIVE_KEY,
    CONTEXTS,
    CustomModelError,
    CustomProfile,
    activate,
    active,
    read_profiles,
    write_profiles,
)
from luma.ai.local_session import local_models


class CustomModelWorker(QThread):
    completed = Signal(object, str, str)

    def __init__(
        self, parent: CustomModelSettings, *, path: Path | None = None, name: str = "",
        profile: CustomProfile | None = None,
    ) -> None:
        super().__init__(parent)
        self.path, self.name, self.profile = path, name, profile

    def run(self) -> None:
        try:
            if self.path is not None:
                self.completed.emit(CustomProfile.create(self.name, self.path), "Custom profile added.", "")
            elif self.profile is not None:
                with local_models.use(self.profile.config, self.isInterruptionRequested) as model, closing(
                    model.stream_chat(
                        [{"role": "user", "content": "Reply with one short sentence identifying yourself."}],
                        max_tokens=40, stop_requested=self.isInterruptionRequested,
                    ),
                ) as output:
                    answer = "".join(output).strip()
                if not answer:
                    raise CustomModelError("This model produced no text in the local test.")
                if not self.isInterruptionRequested():
                    self.completed.emit(self.profile, answer, "")
        except InterruptedError:
            pass
        except (CustomModelError, OSError) as error:
            self.completed.emit(None, "", str(error))
        except Exception:
            logging.getLogger(__name__).exception("Custom model load or inference failed")
            self.completed.emit(None, "", "This model could not run in the installed local backend.")


class CustomModelSettings(QGroupBox):
    busy_changed = Signal(bool)

    def __init__(self, settings: QSettings, parent) -> None:
        super().__init__("Custom local models", parent)
        self.settings = settings
        self.worker: CustomModelWorker | None = None
        self._operation = ""
        self._locked = False
        self.profiles = read_profiles(settings)
        form = QFormLayout(self)
        self.selection = QComboBox()
        self.context = QComboBox()
        self.info = QLabel()
        self.info.setTextFormat(Qt.TextFormat.PlainText)
        self.info.setWordWrap(True)
        self.status = QLabel()
        self.status.setTextFormat(Qt.TextFormat.PlainText)
        self.status.setWordWrap(True)
        self.status.hide()
        self.add = QPushButton("Add custom model…")
        self.test = QPushButton("Test")
        self.use = QPushButton("Make active")
        self.rename = QPushButton("Rename")
        self.remove = QPushButton("Remove profile")
        self.remove.setToolTip("Remove the saved profile and keep the model files at their original location.")
        form.addRow("Profile", self.selection)
        form.addRow("Context", self.context)
        form.addRow(self.info)
        first = QHBoxLayout()
        second = QHBoxLayout()
        for row, buttons in ((first, (self.add, self.test, self.use)), (second, (self.rename, self.remove))):
            for button in buttons:
                row.addWidget(button)
            form.addRow(row)
        form.addRow(self.status)
        self.selection.currentIndexChanged.connect(self._describe)
        self.context.currentIndexChanged.connect(self._buttons)
        self.add.clicked.connect(self._add)
        self.test.clicked.connect(lambda: self._run_test("test"))
        self.use.clicked.connect(lambda: self._run_test("activate"))
        self.rename.clicked.connect(self._rename)
        self.remove.clicked.connect(self._remove)
        self.refresh(str(self.settings.value(ACTIVE_KEY, "", type=str)))

    def _current(self) -> CustomProfile | None:
        return self.profiles.get(self.selection.currentData())

    def refresh(self, selected: str | None = None) -> None:
        selected = selected or self.selection.currentData()
        self.profiles = read_profiles(self.settings)
        self.selection.blockSignals(True)
        self.selection.clear()
        self.selection.addItem("Choose a custom profile", None)
        for profile in self.profiles.values():
            self.selection.addItem(profile.name, profile.id)
        self.selection.setCurrentIndex(max(0, self.selection.findData(selected)))
        self.selection.blockSignals(False)
        self._describe()

    def _describe(self) -> None:
        profile = self._current()
        self.context.clear()
        if profile is not None:
            for context in CONTEXTS:
                if context <= profile.max_context:
                    self.context.addItem(f"{context:,} tokens", context)
            if self.context.findData(profile.tokens) < 0:
                self.context.addItem(f"{profile.tokens:,} tokens", profile.tokens)
            self.context.setCurrentIndex(self.context.findData(profile.tokens))
            current = active(self.settings)
            format_name = "MLX" if profile.backend == "mlx" else "GGUF"
            state = "Active · " if current is not None and current.id == profile.id else ""
            self.info.setText(f"{state}{format_name} · {profile.architecture} · {profile.size / 1024**3:.2f} GB")
            self.info.setToolTip(profile.path)
        else:
            self.info.setText("Use local model files in place. Custom model conversations stay on this device.")
            self.info.setToolTip("")
        self._buttons()

    def _buttons(self) -> None:
        idle = self.worker is None and not self._locked
        selected = self._current() is not None
        self.add.setEnabled(idle and len(self.profiles) < 64)
        self.selection.setEnabled(idle and bool(self.profiles))
        self.context.setEnabled(idle and selected)
        for button in (self.test, self.use, self.rename, self.remove):
            button.setEnabled(idle and selected)

    def lock(self, locked: bool) -> None:
        self._locked = locked
        self._buttons()

    def _message(self, message: str) -> None:
        self.status.setText(message)
        self.status.setVisible(bool(message))

    def _add(self) -> None:
        default = "MLX directory" if sys.platform == "darwin" else "GGUF file"
        choices = [default, "GGUF file"] if sys.platform == "darwin" else [default]
        format_name, accepted = QInputDialog.getItem(self, "Add custom model", "Local model format", choices, editable=False)
        if not accepted:
            return
        if format_name == "MLX directory":
            source = QFileDialog.getExistingDirectory(self, "Select an MLX directory")
        else:
            source, _ = QFileDialog.getOpenFileName(self, "Select a GGUF model", filter="GGUF models (*.gguf)")
        if not source:
            return
        path = Path(source)
        name, accepted = QInputDialog.getText(self, "Add custom model", "Display name", text=path.stem)
        if accepted and name.strip():
            self._start(CustomModelWorker(self, path=path, name=name), "import", "Checking the local model files…")

    def _run_test(self, operation: str) -> None:
        profile = self._current()
        if profile is not None and self.worker is None:
            tokens = self.context.currentData()
            if isinstance(tokens, int):
                worker = CustomModelWorker(self, profile=replace(profile, tokens=tokens))
                self._start(worker, operation, "Testing local inference…")

    def _start(self, worker: CustomModelWorker, operation: str, status: str) -> None:
        self.worker = worker
        self._operation = operation
        self._message(status)
        self._buttons()
        self.busy_changed.emit(True)
        worker.completed.connect(self._completed)
        worker.finished.connect(self._finished)
        worker.start()

    @Slot(object, str, str)
    def _completed(self, profile: CustomProfile | None, message: str, error: str) -> None:
        if self.worker is None or self.worker.isInterruptionRequested():
            return
        if profile is None:
            self._message(error)
            return
        try:
            if self._operation in {"import", "activate"}:
                profiles = read_profiles(self.settings)
                profiles[profile.id] = profile
                write_profiles(self.settings, profiles)
                if self._operation == "activate":
                    activate(self.settings, profile)
                self.refresh(profile.id)
            if self._operation == "activate":
                self._message(f"{profile.name} is active. Local test response: {message}")
            else:
                self._message(message)
        except CustomModelError as failure:
            self._message(str(failure))

    @Slot()
    def _finished(self) -> None:
        worker, self.worker = self.worker, None
        if worker is not None:
            if worker.isInterruptionRequested():
                self._message("Custom model check cancelled.")
            worker.deleteLater()
        self._buttons()
        self.busy_changed.emit(False)

    def cancel(self) -> None:
        if self.worker is not None:
            self.worker.requestInterruption()

    def _rename(self) -> None:
        profile = self._current()
        if profile is None:
            return
        label, accepted = QInputDialog.getText(self, "Rename custom profile", "Display name", text=profile.name)
        if accepted and label.strip():
            try:
                profiles = read_profiles(self.settings)
                profiles[profile.id] = replace(profile, name=label.strip()[:80])
                write_profiles(self.settings, profiles)
                self.refresh(profile.id)
                self._message("Profile renamed.")
            except CustomModelError as error:
                self._message(str(error))

    def _remove(self) -> None:
        profile = self._current()
        if profile is None:
            return
        profiles = read_profiles(self.settings)
        profiles.pop(profile.id, None)
        try:
            selected = active(self.settings)
            if selected is not None and selected.id == profile.id:
                activate(self.settings, None)
            write_profiles(self.settings, profiles)
            self.refresh()
            self._message("Profile removed. The original model files are still in place.")
        except CustomModelError as error:
            self._message(str(error))
