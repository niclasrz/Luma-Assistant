"""Configure optional cloud chat with credentials in the system vault."""

import re
from collections.abc import Callable

from PySide6.QtCore import Qt, QThread, Signal
from PySide6.QtWidgets import (
    QComboBox,
    QFormLayout,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QPushButton,
    QVBoxLayout,
    QWidget,
)

from luma.integrations.cloud_ai import (
    CloudConfig,
    CloudError,
    CloudProvider,
    check_model,
)
from luma.integrations.credentials import CredentialError, remove_secret, save_secret
from luma.integrations.http import NetworkError
from luma.paths import application_settings


def model_setting(provider: CloudProvider) -> str:
    return f"integrations/{provider.key_slot}/model"


class CloudSettingsWorker(QThread):
    result = Signal(str)
    succeeded = Signal()

    def __init__(self, job: Callable[[], str], parent: QWidget) -> None:
        super().__init__(parent)
        self.job = job

    def run(self) -> None:
        try:
            self.result.emit(self.job())
            self.succeeded.emit()
        except (CloudError, CredentialError, NetworkError, ValueError) as error:
            self.result.emit(str(error))


class CloudSettings(QWidget):
    job_finished = Signal()

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.settings = application_settings()
        self.worker: CloudSettingsWorker | None = None
        self._pending_model: CloudConfig | None = None
        layout = QVBoxLayout(self)
        disclosure = QLabel(
            "Optional cloud chat uses your provider account and can incur charges. "
            "Each request requires confirmation in Assistant. Only the current message is sent."
        )
        disclosure.setWordWrap(True)
        layout.addWidget(disclosure)
        form = QFormLayout()
        self.provider = QComboBox()
        for provider in CloudProvider:
            self.provider.addItem(provider.label, provider)
        form.addRow("&Provider", self.provider)
        self.model = QLineEdit()
        self.model.setMaxLength(200)
        self.model.setPlaceholderText("Model ID from your provider account")
        form.addRow("&Model ID", self.model)
        self.key = QLineEdit()
        self.key.setEchoMode(QLineEdit.EchoMode.Password)
        self.key.setMaxLength(512)
        self.key.setPlaceholderText("Leave blank to keep the saved key")
        form.addRow("API &key", self.key)
        layout.addLayout(form)
        self.pricing = QLabel()
        self.pricing.setOpenExternalLinks(True)
        layout.addWidget(self.pricing)
        actions = QHBoxLayout()
        self.save = QPushButton("Save configuration")
        self.test = QPushButton("Test saved configuration")
        self.remove = QPushButton("Remove saved key")
        for button, slot in ((self.save, self._save), (self.test, self._test), (self.remove, self._remove)):
            button.clicked.connect(slot)
            actions.addWidget(button)
        layout.addLayout(actions)
        self.status = QLabel()
        self.status.setTextFormat(Qt.TextFormat.PlainText)
        self.status.setWordWrap(True)
        layout.addWidget(self.status)
        layout.addStretch()
        self.provider.currentIndexChanged.connect(self._select)
        self._select()

    @property
    def busy(self) -> bool:
        return self.worker is not None

    def _provider(self) -> CloudProvider:
        return tuple(CloudProvider)[self.provider.currentIndex()]

    def _select(self) -> None:
        provider = self._provider()
        self.model.setText(str(self.settings.value(model_setting(provider), "")))
        self.key.clear()
        self.status.clear()
        self.pricing.setText(f'<a href="{provider.value[2]}">{provider.label} pricing</a>')

    def _save(self) -> None:
        try:
            config = CloudConfig(self._provider(), self.model.text().strip())
            secret = self.key.text().strip()
            if secret and not re.fullmatch(r"[!-~]{10,512}", secret):
                raise ValueError("Enter a valid API key.")
        except ValueError as error:
            self.status.setText(str(error))
            return
        if not secret:
            self._save_model(config)
            return
        self.key.clear()
        self._pending_model = config

        def save_key() -> str:
            save_secret(config.provider.key_slot, secret)
            return "API key saved in the system credential vault."

        self._start(save_key, "Saving to the system credential vault…")

    def _save_finished(self) -> None:
        if self._pending_model is not None:
            self._save_model(self._pending_model)

    def _save_model(self, config: CloudConfig) -> None:
        self.settings.setValue(model_setting(config.provider), config.model)
        self.status.setText("Configuration saved. Select the provider in Assistant when you want to use it.")

    def _test(self) -> None:
        provider = self._provider()
        try:
            config = CloudConfig(provider, str(self.settings.value(model_setting(provider), "")))
        except ValueError:
            self.status.setText("Save a model ID before testing the configuration.")
            return

        def verify() -> str:
            check_model(config)
            return "The provider confirmed access to this model."

        self._start(verify, "Testing model access…")

    def _remove(self) -> None:
        provider = self._provider()

        def remove_key() -> str:
            remove_secret(provider.key_slot)
            return "API key removed from this computer."

        self._start(remove_key, "Removing the saved API key…")

    def _start(self, job: Callable[[], str], status: str) -> None:
        if self.worker is not None:
            return
        self.status.setText(status)
        worker = CloudSettingsWorker(job, self)
        self.worker = worker
        self.setEnabled(False)
        worker.result.connect(self.status.setText)
        worker.succeeded.connect(self._save_finished)
        worker.finished.connect(self._finished)
        worker.finished.connect(worker.deleteLater)
        worker.start()

    def _finished(self) -> None:
        self._pending_model = None
        self.worker = None
        self.setEnabled(True)
        self.job_finished.emit()
