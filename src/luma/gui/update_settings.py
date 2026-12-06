"""Update checks, download progress, and guided installation in Settings."""

from __future__ import annotations

import logging
import sys
from datetime import datetime
from time import monotonic

from PySide6.QtCore import QObject, QSettings, Qt, QThread, QTimer, QUrl, Signal, Slot
from PySide6.QtGui import QDesktopServices
from PySide6.QtWidgets import QCheckBox, QFormLayout, QLabel, QPushButton, QWidget

from luma.integrations.luma_updates import (
    Release,
    StagedUpdate,
    UpdateError,
    lookup,
    stage,
    version_key,
)
from luma.paths import data_directory
from luma.version import CHANNEL, RELEASE_VERSION


class UpdateWorker(QThread):
    outcome = Signal(object, str)
    progress = Signal(int)

    def __init__(self, parent: QObject, release: Release | None) -> None:
        super().__init__(parent)
        self.release = release

    def run(self) -> None:
        last_progress = 0.0

        def notify(size: int) -> None:
            nonlocal last_progress
            if monotonic() - last_progress >= 0.1 or self.release is not None and size == self.release.size:
                last_progress = monotonic()
                self.progress.emit(size)

        try:
            result = lookup(self.isInterruptionRequested) if self.release is None else stage(
                self.release, data_directory() / "updates", self.isInterruptionRequested, notify,
            )
            self.outcome.emit(result, "")
        except InterruptedError:
            self.outcome.emit(None, "Download cancelled.")
        except (UpdateError, OSError) as error:
            logging.getLogger(__name__).info("Application update failed: %s", error)
            self.outcome.emit(None, str(error))
        except Exception:
            logging.getLogger(__name__).exception("Unexpected application update failure")
            self.outcome.emit(None, "The update operation could not finish.")


class Updates(QObject):
    changed = Signal()
    ready = Signal()
    finished = Signal()

    def __init__(self, settings: QSettings, parent: QObject) -> None:
        super().__init__(parent)
        self.settings = settings
        self.worker: UpdateWorker | None = None
        self.latest: Release | None = None
        self.staged: StagedUpdate | None = None
        self.status = "Check for a compatible release."
        self.last_check = str(settings.value("updates/last_check", "", type=str))
        self._closing = False
        self._candidate = ""
        self._download_percent = -1
        self._automatic = QTimer(self)
        self._automatic.setInterval(6 * 60 * 60 * 1000)
        self._automatic.timeout.connect(self._auto_check)

    @property
    def available(self) -> bool:
        latest = version_key(self.latest.version) if self.latest else None
        installed = version_key(RELEASE_VERSION)
        return latest is not None and installed is not None and latest > installed

    def setting(self, key: str) -> bool:
        return self.settings.value(f"updates/{key}", True, type=bool) is True

    def enable(self, key: str, enabled: bool) -> None:
        self.settings.setValue(f"updates/{key}", enabled)
        if key == "automatic":
            self.start()
        if key == "notify" and enabled:
            self._consider_notification()

    def start(self) -> None:
        self._automatic.stop()
        if self.setting("automatic") and not self._closing:
            self._automatic.start()
            QTimer.singleShot(3500, self, self._auto_check)

    @Slot()
    def _auto_check(self) -> None:
        if not self.setting("automatic") or self.worker is not None or self._closing:
            return
        if self.last_check:
            try:
                elapsed = datetime.now().astimezone() - datetime.fromisoformat(self.last_check)
                if 0 <= elapsed.total_seconds() < 6 * 60 * 60 - 60:
                    return
            except (TypeError, ValueError):
                pass
        self.check()

    def check(self) -> None:
        self._launch(None)

    def download(self) -> None:
        if self.available and self.latest is not None:
            self._launch(self.latest)

    def _launch(self, release: Release | None) -> None:
        if self.worker is not None or self._closing:
            return
        self.status = "Downloading update…" if release else "Checking for updates…"
        self._download_percent = -1
        worker = UpdateWorker(self, release)
        self.worker = worker
        worker.outcome.connect(self._result)
        worker.progress.connect(self._progress)
        worker.finished.connect(self._finished)
        self.changed.emit()
        worker.start()

    @Slot(int)
    def _progress(self, size: int) -> None:
        release = self.worker.release if self.worker is not None else None
        if release is None or self._closing:
            return
        percent = min(100, 100 * size // release.size)
        if percent == self._download_percent:
            return
        self._download_percent = percent
        self.status = "Verifying update…" if percent == 100 else f"Downloading update… {percent}%"
        self.changed.emit()

    @Slot(object, str)
    def _result(self, result: object, error: str) -> None:
        if self._closing or self.worker is None:
            return
        if self.worker.release is None:
            self.last_check = datetime.now().astimezone().isoformat(timespec="minutes")
            self.settings.setValue("updates/last_check", self.last_check)
        if error:
            self.status = error
        elif self.worker.release is None:
            latest = result if isinstance(result, Release) else None
            if latest != self.latest:
                self.staged = None
            self.latest = latest
            self.status = f"Version {latest.version} is available." if self.available and latest else (
                "You’re up to date." if latest else "No newer compatible release found."
            )
            self._consider_notification()
        elif isinstance(result, StagedUpdate):
            self.staged = result
            self.status = result.verification
        self.changed.emit()

    def _notified(self) -> list[str]:
        raw = str(self.settings.value("updates/notified_versions", "", type=str))
        return [version for version in raw.split(",") if version_key(version) is not None][-48:]

    def _consider_notification(self) -> None:
        if not self.setting("notify") or not self.available or self.latest is None:
            return
        if self.latest.version not in self._notified():
            self._candidate = self.latest.version
            self.ready.emit()

    def take_notice(self) -> str:
        candidate = self._candidate
        if not self.setting("notify") or not candidate or not self.available or self.latest is None:
            return ""
        if candidate != self.latest.version:
            return ""
        self._candidate = ""
        notified = self._notified()
        if candidate in notified:
            return ""
        self.settings.setValue("updates/notified_versions", ",".join([*notified[-47:], candidate]))
        return candidate

    def cancel(self) -> None:
        if self.worker is not None:
            self.worker.requestInterruption()

    def shutdown(self) -> None:
        self._closing = True
        self._automatic.stop()
        self.cancel()

    @Slot()
    def _finished(self) -> None:
        worker, self.worker = self.worker, None
        if worker is not None:
            worker.deleteLater()
        self.changed.emit()
        self.finished.emit()


def add_update_settings(form: QFormLayout, updates: Updates, parent: QWidget) -> None:
    heading = QLabel("Updates", parent)
    heading.setObjectName("appTitle")
    form.addRow(heading)
    form.addRow("Installed version", QLabel(RELEASE_VERSION, parent))
    form.addRow("Release channel", QLabel(CHANNEL.capitalize(), parent))
    latest, checked, size, status, notes = (QLabel(parent) for _ in range(5))
    for label in (status, notes):
        label.setWordWrap(True)
        label.setTextFormat(Qt.TextFormat.PlainText)
    notes.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
    form.addRow("Latest compatible", latest)
    form.addRow("Last checked", checked)
    form.addRow("Download size", size)
    form.addRow("Release notes", notes)
    form.addRow(status)
    for key, name in (("automatic", "Automatically check for updates"), ("notify", "Notify when an update is available")):
        option = QCheckBox(name, parent)
        option.setChecked(updates.setting(key))
        option.toggled.connect(lambda checked, key=key: updates.enable(key, checked))
        form.addRow(option)

    check = QPushButton("Check for updates", parent)
    download = QPushButton("Download update", parent)
    cancel = QPushButton("Cancel download", parent)
    release_notes = QPushButton("View release notes", parent)
    install = QPushButton("Show installation files", parent)
    for button in (check, download, cancel, release_notes, install):
        form.addRow(button)
    guide = QLabel(parent)
    guide.setWordWrap(True)
    guide.setText(
        "Quit Luma. Move the current app to a backup folder, then move the verified LumaAssistant.app into Applications. "
        "If the new app won’t open, move your previous copy back. Keep Luma’s Application Support folder."
        if sys.platform == "darwin" else
        "Quit Luma and extract the ZIP to a new folder. Keep your previous portable folder until the new copy opens. "
        "Use the previous executable to recover. Keep Luma’s application data folder."
    )
    form.addRow(guide)
    check.clicked.connect(updates.check)
    download.clicked.connect(updates.download)
    cancel.clicked.connect(updates.cancel)
    release_notes.clicked.connect(
        lambda: QDesktopServices.openUrl(QUrl(updates.latest.page)) if updates.latest else None,
    )
    install.clicked.connect(
        lambda: QDesktopServices.openUrl(QUrl.fromLocalFile(str(updates.staged.directory))) if updates.staged else None,
    )

    def refresh() -> None:
        item = updates.latest
        latest.setText(item.version if item else "—")
        size.setText(f"{item.size / 1_000_000:,.1f} MB" if item else "—")
        checked.setText(updates.last_check.replace("T", " ") if updates.last_check else "Never")
        status.setText(updates.status)
        notes.setText(item.notes[:380].strip() if item and item.notes else "—")
        idle = updates.worker is None
        check.setEnabled(idle)
        download.setEnabled(idle and updates.available)
        cancel.setVisible(not idle and updates.worker is not None and updates.worker.release is not None)
        release_notes.setEnabled(item is not None)
        install.setVisible(updates.staged is not None)
        guide.setVisible(updates.staged is not None)

    updates.changed.connect(refresh)
    refresh()
