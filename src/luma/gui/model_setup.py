"""Display local model status and downloads initiated by the user."""

import logging
import sys
import threading

from PySide6.QtCore import Qt, QThread, Signal
from PySide6.QtWidgets import (
    QComboBox,
    QDialog,
    QFormLayout,
    QLabel,
    QMessageBox,
    QPushButton,
    QVBoxLayout,
)

from luma.ai.model_catalog import BALANCED, PROFILES, QUALITY, QUALITY_MIN_RAM
from luma.ai.profile_settings import (
    CONTEXT_KEY,
    CONTEXT_OPTIONS,
    PROFILE_KEY,
    system_memory_bytes,
)
from luma.models import WAKE_NAME, wake_directory
from luma.paths import application_settings, model_cache_directory

if sys.platform == "win32":
    from luma.windows_models import WHISPER, install_model, installed_model
else:
    from luma.models import WHISPER, install_model, installed_model

_INSTALL_LOCK = threading.Lock()


class ModelInstaller(QThread):
    progress = Signal(str)
    failed = Signal(str)
    completed = Signal()

    def __init__(self, name: str, parent=None):
        super().__init__(parent)
        self.name = name

    def report(self, message):
        if self.isInterruptionRequested():
            raise InterruptedError("Model installation cancelled. You can retry later.")
        self.progress.emit(message)

    def run(self) -> None:
        if not _INSTALL_LOCK.acquire(blocking=False):
            self.failed.emit("Another model installation is already running.")
            return
        try:
            install_model(self.name, self.report)
            self.completed.emit()
        except Exception as error:
            logging.getLogger(__name__).debug("Model installation failed", exc_info=True)
            self.failed.emit(str(error))
        finally:
            _INSTALL_LOCK.release()


class ModelSetupDialog(QDialog):
    def __init__(self, parent=None):
        super().__init__(parent)

        self.setStyleSheet("QDialog { background: palette(window); }")
        self.setWindowTitle("Luma Model Setup")
        self.setMinimumWidth(480)

        self.worker: ModelInstaller | None = None
        self.buttons: list[tuple[str, QPushButton]] = []
        self.settings = application_settings()

        layout = QVBoxLayout(self)

        explanation = QLabel(
            "Choose a local model for chat and command interpretation. Install models to use them offline."
        )
        explanation.setWordWrap(True)
        layout.addWidget(explanation)

        preferences = QFormLayout()
        self.profile = QComboBox()
        self.profile.addItems([profile.name for profile in PROFILES])
        self.profile.setCurrentText(str(self.settings.value(PROFILE_KEY, BALANCED.name)))
        self.context = QComboBox()
        preferences.addRow("Chat profile", self.profile)
        preferences.addRow("Context window", self.context)
        layout.addLayout(preferences)
        self.profile_note = QLabel()
        self.profile_note.setWordWrap(True)
        layout.addWidget(self.profile_note)
        self._refresh_context(reset=False)
        self.profile.currentTextChanged.connect(self._change_profile)
        self.context.currentIndexChanged.connect(self._change_context)

        links = QLabel(
            '<a href="https://github.com/openai/whisper/blob/main/LICENSE">'
            'Whisper license</a> | '
            '<a href="https://huggingface.co/Qwen/Qwen2.5-1.5B-Instruct/blob/main/LICENSE">'
            'Light and Balanced license</a> | '
            '<a href="https://huggingface.co/Qwen/Qwen2.5-3B-Instruct/blob/main/LICENSE">'
            'Quality license</a> | '
            '<a href="https://k2-fsa.github.io/sherpa/onnx/kws/pretrained_models/index.html">'
            'Wake model source</a>'
        )
        links.setOpenExternalLinks(True)
        layout.addWidget(links)
        storage = QLabel(str(model_cache_directory()))
        storage.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        storage.setAccessibleName("Local model storage path")
        storage.setWordWrap(True)
        layout.addWidget(storage)

        self.status = QLabel()
        self.status.setWordWrap(True)
        layout.addWidget(self.status)

        self.model_labels = {
            WHISPER: "Speech recognition · Whisper (~460 MB, MIT)",
            WAKE_NAME: "Wake word (~33 MB)",
            **{
                profile.variant.repo: (
                    f"{profile.name} (weights {profile.variant.size / 1_000_000:,.0f} MB, {profile.license})"
                )
                for profile in PROFILES
            },
        }
        for name in self.model_labels:
            button = QPushButton()
            button.clicked.connect(
                lambda checked=False, model=name: self.install(model)
            )
            self.buttons.append((name, button))
            layout.addWidget(button)

        self.cancel_button = QPushButton("Cancel Download")
        self.cancel_button.setEnabled(False)
        self.cancel_button.clicked.connect(self.cancel_download)
        layout.addWidget(self.cancel_button)
        self.refresh()

    def _refresh_context(self, *, reset: bool) -> None:
        profile = next((item for item in PROFILES if item.name == self.profile.currentText()), BALANCED)
        previous = self.context.blockSignals(True)
        self.context.clear()
        for tokens in CONTEXT_OPTIONS:
            if tokens <= profile.max_context:
                self.context.addItem(f"{tokens:,} tokens", tokens)
        stored = profile.default_context if reset else self.settings.value(CONTEXT_KEY, profile.default_context)
        index = self.context.findText(f"{profile.default_context:,} tokens")
        for item in range(self.context.count()):
            if str(self.context.itemData(item)) == str(stored):
                index = item
                break
        self.context.setCurrentIndex(index)
        self.context.blockSignals(previous)
        note = "Larger context windows use more memory."
        if profile == QUALITY:
            note = "Quality is subject to the Qwen Research license and recommends 12 GiB RAM or more."
            if system_memory_bytes() < QUALITY_MIN_RAM:
                note += " On this computer, Luma uses an installed Balanced or Light model instead."
        self.profile_note.setText(note)

    def _change_profile(self, profile: str) -> None:
        self.settings.setValue(PROFILE_KEY, profile)
        self._refresh_context(reset=True)
        self._change_context(self.context.currentIndex())

    def _change_context(self, _index: int) -> None:
        self.settings.setValue(CONTEXT_KEY, self.context.currentData())

    def cancel_download(self):
        if self.worker is not None:
            self.worker.requestInterruption()
            self.status.setText("Cancelling after the current network operation…")

    def refresh(self) -> None:
        for name, button in self.buttons:
            try:
                path = (
                    wake_directory()
                    if name == WAKE_NAME
                    else installed_model(name)
                )

                button.setText(f"Installed · {self.model_labels[name]}")
                button.setToolTip(str(path))
                button.setEnabled(False)

            except FileNotFoundError:
                button.setText(f"Install · {self.model_labels[name]}")
                button.setToolTip("")
                button.setEnabled(self.worker is None)

    def install(self, name: str) -> None:
        if self.worker is not None:
            return

        answer = QMessageBox.question(
            self,
            "Install model",
            f"Download {self.model_labels[name]}?\n"
            "Review the linked license before proceeding.",
        )

        if answer != QMessageBox.StandardButton.Yes:
            return

        self.status.setText("Preparing download…")

        worker = ModelInstaller(name, self)
        self.worker = worker

        worker.progress.connect(self.status.setText)
        worker.failed.connect(self.status.setText)
        worker.completed.connect(
            lambda: self.status.setText("Installation complete.")
        )
        worker.finished.connect(self.finished_install)

        self.refresh()
        self.cancel_button.setEnabled(True)
        worker.start()

    def finished_install(self) -> None:
        worker = self.worker

        if worker is None:
            return

        worker.deleteLater()
        self.worker = None
        self.cancel_button.setEnabled(False)
        self.refresh()

    def reject(self) -> None:
        if self.worker is None:
            super().reject()

    def closeEvent(self, event) -> None:
        if self.worker is not None:
            event.ignore()
        else:
            super().closeEvent(event)
