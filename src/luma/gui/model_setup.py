"""Display local model status and downloads initiated by the user."""

import logging
import sys
import threading

from PySide6.QtCore import QThread, Signal
from PySide6.QtWidgets import (
    QDialog,
    QLabel,
    QMessageBox,
    QPushButton,
    QVBoxLayout,
)

if sys.platform == "win32":
    from luma.windows_models import QWEN, WAKE_NAME, WHISPER, install_model, installed_model, wake_directory
else:
    from luma.models import QWEN, WAKE_NAME, WHISPER, install_model, installed_model, wake_directory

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

        layout = QVBoxLayout(self)

        explanation = QLabel(
            "Models run locally. Nothing downloads until you choose Install.\n"
            "Whisper: speech recognition (~460 MB, MIT).\n"
            "Wake word: optional (~33 MB).\n"
            "Qwen: optional AI fallback (~2 GB, Qwen Research license).\n"
            "Qwen use is restricted; review its license before installing."
        )
        layout.addWidget(explanation)

        links = QLabel(
            '<a href="https://github.com/openai/whisper/blob/main/LICENSE">'
            'Whisper license</a> | '
            '<a href="https://huggingface.co/Qwen/Qwen2.5-3B-Instruct/blob/main/LICENSE">'
            'Qwen license</a> | '
            '<a href="https://k2-fsa.github.io/sherpa/onnx/kws/pretrained_models/index.html">'
            'Wake model source</a>'
        )
        links.setOpenExternalLinks(True)
        layout.addWidget(links)

        self.status = QLabel()
        self.status.setWordWrap(True)
        layout.addWidget(self.status)

        for name in (WHISPER, WAKE_NAME, QWEN):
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

                button.setText(f"Installed: {name}")
                button.setToolTip(str(path))
                button.setEnabled(False)

            except FileNotFoundError:
                button.setText(f"Install / Retry: {name}")
                button.setToolTip("")
                button.setEnabled(self.worker is None)

    def install(self, name: str) -> None:
        if self.worker is not None:
            return

        answer = QMessageBox.question(
            self,
            "Install model",
            f"Download {name}?\n"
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
