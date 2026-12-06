"""Display local model status and downloads initiated by the user."""

import logging
import sys
import threading
from collections.abc import Callable
from pathlib import Path
from typing import TYPE_CHECKING

from PySide6.QtCore import Qt, QThread, Signal
from PySide6.QtGui import QHideEvent, QShowEvent
from PySide6.QtWidgets import (
    QApplication,
    QComboBox,
    QDialog,
    QFileDialog,
    QFormLayout,
    QHBoxLayout,
    QInputDialog,
    QLabel,
    QMessageBox,
    QPushButton,
    QVBoxLayout,
)

from luma.ai.custom_models import CustomModelError, activate
from luma.ai.model_catalog import BALANCED, PROFILES
from luma.ai.model_storage import change_chat_storage, remove_chat_download
from luma.ai.profile_settings import CONTEXT_KEY, CONTEXT_OPTIONS, PROFILE_KEY
from luma.gui.custom_model_settings import CustomModelSettings
from luma.gui.display_options import system_display_options, watch_display_options
from luma.gui.orb_reply import is_dark
from luma.gui.panel_style import PANEL_CORNER_RADIUS, PanelColors
from luma.models import WAKE_NAME, wake_directory
from luma.paths import application_settings, model_cache_directory

if TYPE_CHECKING:
    from luma.gui.macos_glass import MacGlass

if sys.platform == "win32":
    from luma.windows_models import WHISPER, install_model, installed_model
else:
    from luma.models import WHISPER, install_model, installed_model

_INSTALL_LOCK = threading.Lock()


class ModelInstaller(QThread):
    progress = Signal(str)
    failed = Signal(str)
    completed = Signal()

    def __init__(self, name: str, parent=None, *, remove: bool = False):
        super().__init__(parent)
        self.name = name
        self.remove = remove

    def report(self, message):
        if self.isInterruptionRequested():
            raise InterruptedError("Model installation cancelled. You can retry later.")
        self.progress.emit(message)

    def run(self) -> None:
        if not _INSTALL_LOCK.acquire(blocking=False):
            self.failed.emit("Another model operation is already running.")
            return
        try:
            if self.remove:
                remove_chat_download(self.name)
            else:
                install_model(self.name, self.report)
            self.completed.emit()
        except Exception as error:
            logging.getLogger(__name__).debug("Model operation failed", exc_info=True)
            self.failed.emit(str(error))
        finally:
            _INSTALL_LOCK.release()


class ModelSetupDialog(QDialog):
    def __init__(self, parent=None):
        super().__init__(parent)

        self.setWindowTitle("Luma Model Setup")
        self.setMinimumWidth(480)
        self.setObjectName("modelSetup")
        self._cocoa = QApplication.platformName() == "cocoa"
        if self._cocoa:
            self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground)
        self._backdrop: MacGlass | None = None
        self._stop_display_observer: Callable[[], None] | None = None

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
        saved_profile = str(self.settings.value(PROFILE_KEY, BALANCED.name))
        index = self.profile.findText(saved_profile)
        self.profile.setCurrentIndex(index if index >= 0 else self.profile.findText(BALANCED.name))
        self.context = QComboBox()
        preferences.addRow("Chat profile", self.profile)
        preferences.addRow("Context window", self.context)
        layout.addLayout(preferences)
        self.profile_note = QLabel()
        self.profile_note.setWordWrap(True)
        layout.addWidget(self.profile_note)
        self._refresh_context(reset=False)
        self.profile.textActivated.connect(self._change_profile)
        self.context.currentIndexChanged.connect(self._change_context)

        links = QLabel(
            '<a href="https://github.com/openai/whisper/blob/main/LICENSE">'
            'Whisper license</a> | '
            '<a href="https://huggingface.co/Qwen/Qwen2.5-1.5B-Instruct/blob/main/LICENSE">'
            'Light and Balanced license</a> | '
            '<a href="https://k2-fsa.github.io/sherpa/onnx/kws/pretrained_models/index.html">'
            'Wake model source</a>'
        )
        links.setOpenExternalLinks(True)
        layout.addWidget(links)
        self.storage = QLabel()
        self.storage.setTextFormat(Qt.TextFormat.PlainText)
        self.storage.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        self.storage.setAccessibleName("Local chat model storage path")
        self.storage.setWordWrap(True)
        layout.addWidget(self.storage)
        storage_row = QHBoxLayout()
        self.storage_button = QPushButton("Change chat storage…")
        self.storage_button.clicked.connect(self._choose_storage)
        storage_row.addWidget(self.storage_button)
        self.default_storage = QPushButton("Use default")
        self.default_storage.clicked.connect(lambda: self._set_storage(None))
        storage_row.addWidget(self.default_storage)
        self.remove_button = QPushButton("Remove chat model…")
        self.remove_button.clicked.connect(self._remove_model)
        storage_row.addWidget(self.remove_button)
        layout.addLayout(storage_row)

        self.custom = CustomModelSettings(self.settings, self)
        self.custom.busy_changed.connect(self._custom_busy)
        layout.addWidget(self.custom)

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

    def _apply_material(self) -> None:
        options = system_display_options()
        dark = is_dark(str(self.settings.value("command_center_theme", "System")))
        PanelColors.for_theme(dark, options.high_contrast).apply(self)
        if options.reduce_transparency or options.high_contrast:
            self._release_backdrop()
        elif self._cocoa and self._backdrop is None:
            from luma.gui.macos_glass import MacGlass

            self._backdrop = MacGlass.attach(self, PANEL_CORNER_RADIUS, dark=dark)
        if self._backdrop is not None:
            self._backdrop.set_dark(dark)
            self.setStyleSheet(self.styleSheet() + "\nQDialog#modelSetup { background: transparent; }")

    @property
    def material_backend(self) -> str:
        return self._backdrop.backend if self._backdrop is not None else "Qt opaque"

    def showEvent(self, event: QShowEvent) -> None:
        super().showEvent(event)
        self._stop_display_observer = watch_display_options(self._apply_material)
        self._apply_material()

    def _release_backdrop(self) -> None:
        if self._backdrop is not None:
            self._backdrop.detach()
            self._backdrop = None

    def hideEvent(self, event: QHideEvent) -> None:
        if self._stop_display_observer is not None:
            self._stop_display_observer()
            self._stop_display_observer = None
        self._release_backdrop()
        super().hideEvent(event)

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
        self.profile_note.setText("Larger context windows use more memory.")

    def _change_profile(self, profile: str) -> None:
        try:
            activate(self.settings, None)
        except CustomModelError as error:
            self.status.setText(str(error))
            return
        self.custom.refresh()
        self.settings.setValue(PROFILE_KEY, profile)
        self._refresh_context(reset=True)
        self._change_context(self.context.currentIndex())

    def _change_context(self, _index: int) -> None:
        self.settings.setValue(CONTEXT_KEY, self.context.currentData())

    @property
    def busy(self) -> bool:
        return self.worker is not None or self.custom.worker is not None

    def _custom_busy(self, busy: bool) -> None:
        self.profile.setEnabled(not busy)
        self.context.setEnabled(not busy)
        self.cancel_button.setEnabled(busy)
        self.refresh()

    def cancel_download(self):
        self.custom.cancel()
        if self.worker is not None:
            self.worker.requestInterruption()
            self.status.setText("Cancelling after the current network operation…")

    def refresh(self) -> None:
        cache = model_cache_directory(chat=True)
        self.storage.setText(f"Chat model storage\n{cache}")
        self.storage_button.setEnabled(not self.busy)
        self.default_storage.setEnabled(not self.busy and cache != model_cache_directory())
        self.remove_button.setEnabled(not self.busy)
        self.custom.lock(self.worker is not None)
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
                button.setEnabled(not self.busy)

    def _choose_storage(self) -> None:
        folder = QFileDialog.getExistingDirectory(self, "Choose a parent folder for Luma's chat models")
        if folder:
            self._set_storage(Path(folder))

    def _set_storage(self, parent: Path | None) -> None:
        if self.worker is not None or not _INSTALL_LOCK.acquire(blocking=False):
            self.status.setText("Wait for the active model operation before changing storage.")
            return
        try:
            change_chat_storage(parent)
            self.refresh()
            self.status.setText("Chat storage changed. Existing downloads stay in their previous location.")
        except (OSError, RuntimeError, ValueError) as error:
            self.status.setText(str(error))
        finally:
            _INSTALL_LOCK.release()

    def _remove_model(self) -> None:
        if self.worker is not None:
            return
        cache = model_cache_directory(chat=True)
        available = [
            profile for profile in PROFILES
            if (cache / ("models--" + profile.variant.repo.replace("/", "--"))).is_dir()
        ]
        if not available:
            self.status.setText("There are no chat downloads in the selected cache.")
            return
        name, chosen = QInputDialog.getItem(
            self, "Remove chat model", "Profile", [item.name for item in available], editable=False,
        )
        if not chosen:
            return
        profile = next(item for item in available if item.name == name)
        answer = QMessageBox.question(
            self, "Remove chat model", f"Remove the {name} download from Luma's selected chat cache?",
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No, QMessageBox.StandardButton.No,
        )
        if answer == QMessageBox.StandardButton.Yes:
            self.status.setText("Removing model files…")
            self._start(ModelInstaller(profile.variant.repo, self, remove=True))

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

        self._start(ModelInstaller(name, self))

    def _start(self, worker: ModelInstaller) -> None:
        self.worker = worker

        worker.progress.connect(self.status.setText)
        worker.failed.connect(self.status.setText)
        worker.completed.connect(
            lambda: self.status.setText("Model removed." if worker.remove else "Installation complete.")
        )
        worker.finished.connect(self.finished_install)

        self.refresh()
        self.cancel_button.setEnabled(not worker.remove)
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
        if not self.busy:
            super().reject()

    def closeEvent(self, event) -> None:
        if self.busy:
            event.ignore()
        else:
            super().closeEvent(event)
