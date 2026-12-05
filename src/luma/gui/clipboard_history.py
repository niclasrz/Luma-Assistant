"""Visible, opt-in clipboard history and one-shot Converter imports."""

from __future__ import annotations

import sqlite3
import sys
from collections.abc import Callable
from pathlib import Path, PureWindowsPath
from typing import TYPE_CHECKING

from PySide6.QtCore import QSettings, QStandardPaths, Qt, QThread, QTimer, Signal, Slot
from PySide6.QtWidgets import (
    QComboBox,
    QFileDialog,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QListWidget,
    QListWidgetItem,
    QMessageBox,
    QPushButton,
    QVBoxLayout,
    QWidget,
)

from luma.clipboard import TTL_DAYS, ClipboardError, Item, read_current, verify_item
from luma.clipboard.store import ClipboardStore, local_store
from luma.converter.images import ClipboardImage
from luma.integrations.credentials import CredentialError

if TYPE_CHECKING:
    from luma.clipboard.windows import Listener

_ENABLED = "clipboard/history_enabled"
_RETENTION = "clipboard/retention_days"
_EXCLUDED = "clipboard/excluded_apps"
_RECORD = "clipboard/record_apps"


def _history_store() -> ClipboardStore:
    root = QStandardPaths.writableLocation(QStandardPaths.StandardLocation.AppLocalDataLocation)
    if not root:
        raise ClipboardError("A local clipboard history directory is unavailable.")
    return local_store(Path(root) / "Luma-Assistant" / "clipboard" / "history.sqlite3")


def _app_ids(value: str) -> frozenset[str]:
    return frozenset(
        str(PureWindowsPath(entry)).casefold() if "\\" in entry or "/" in entry else entry.casefold()
        for raw in value.split(";") if (entry := raw.strip())
    )


class ReadWorker(QThread):
    completed = Signal(object, str)

    def __init__(
        self, parent: QWidget, exclusions: frozenset[str], mode: str, explicit: bool, apps: frozenset[str],
    ) -> None:
        super().__init__(parent)
        self.mode = mode
        self.exclusions = exclusions
        self.explicit = explicit
        self.apps = apps

    def run(self) -> None:
        try:
            item = read_current(
                self.exclusions, image_only=self.mode == "converter", explicit=self.explicit,
                recording_apps=self.apps,
            )
            if not self.isInterruptionRequested():
                self.completed.emit(verify_item(item), "")
        except ClipboardError as error:
            if not self.isInterruptionRequested():
                self.completed.emit(None, str(error))
        except (ImportError, RuntimeError, OSError, TypeError, ValueError, AttributeError):
            if not self.isInterruptionRequested():
                self.completed.emit(None, "The clipboard could not be read safely.")


class ClipboardHistoryPanel(QWidget):
    back_requested = Signal()
    job_finished = Signal()
    image_requested = Signal(object)
    import_finished = Signal(object, str)
    pause_requested = Signal()

    def __init__(
        self, settings: QSettings, parent: QWidget, store_factory: Callable[[], ClipboardStore] = _history_store,
    ) -> None:
        super().__init__(parent)
        self.settings = settings
        self.store_factory = store_factory
        self.store: ClipboardStore | None = None
        self.enabled = settings.value(_ENABLED, False, type=bool) is True
        self.paused = True
        self.worker: ReadWorker | None = None
        self.listener: Listener | None = None
        self.pending: Item | None = None
        self._dirty = False
        self._stop = QTimer(self, singleShot=True, interval=15 * 60 * 1000)
        self._stop.timeout.connect(self.pause)
        self._retention = QTimer(self, interval=60 * 60 * 1000)
        self._retention.timeout.connect(self._expire)
        self.pause_requested.connect(self.pause, Qt.ConnectionType.QueuedConnection)

        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        bar = QHBoxLayout()
        self.enable = QPushButton("Enable clipboard history…")
        self.enable.clicked.connect(self._enable)
        bar.addWidget(self.enable)
        self.toggle = QPushButton()
        self.toggle.clicked.connect(self._toggle)
        bar.addWidget(self.toggle)
        self.configure = QPushButton("Options")
        self.configure.setCheckable(True)
        bar.addWidget(self.configure)
        bar.addStretch()
        back = QPushButton("Back to chat")
        back.clicked.connect(self.back_requested.emit)
        bar.addWidget(back)
        layout.addLayout(bar)

        options = QWidget()
        options_layout = QVBoxLayout(options)
        options_layout.setContentsMargins(0, 0, 0, 0)
        self.retention = QComboBox()
        self.retention.setAccessibleName("Clipboard retention")
        for period in TTL_DAYS:
            self.retention.addItem(f"Keep for {period} {'day' if period == 1 else 'days'}", period)
        period = settings.value(_RETENTION, 7, type=int)
        self.retention.setCurrentIndex(max(0, self.retention.findData(period)))
        self.retention.activated.connect(self._retention_changed)
        options_layout.addWidget(self.retention)
        self.excluded = QLineEdit(str(settings.value(_EXCLUDED, "")))
        self.excluded.setAccessibleName("Excluded clipboard applications")
        self.excluded.setPlaceholderText("Excluded bundle IDs or .exe names, separated by ;")
        self.excluded.editingFinished.connect(self._save_exclusions)
        options_layout.addWidget(self.excluded)
        self.record_apps = QPushButton("Choose Windows recording apps…")
        self.record_apps.clicked.connect(self._choose_apps)
        self.record_apps.setVisible(sys.platform == "win32")
        options_layout.addWidget(self.record_apps)
        options.hide()
        self.configure.toggled.connect(options.setVisible)
        layout.addWidget(options)

        self.status = QLabel(wordWrap=True)
        self.status.setTextFormat(Qt.TextFormat.PlainText)
        self.status.setAccessibleName("Clipboard history status")
        layout.addWidget(self.status)
        self.query = QLineEdit()
        self.query.setMaxLength(256)
        self.query.setAccessibleName("Search clipboard history")
        self.query.setPlaceholderText("Search recent clipboard items")
        self.query.textChanged.connect(self.refresh)
        layout.addWidget(self.query)
        self.items = QListWidget()
        self.items.setAccessibleName("Recent clipboard items")
        self.items.currentItemChanged.connect(lambda *_: self._controls())
        layout.addWidget(self.items, 1)

        buttons = QHBoxLayout()
        self.capture = QPushButton("Import clipboard")
        self.capture.clicked.connect(self._import)
        buttons.addWidget(self.capture)
        self.save = QPushButton("Save item")
        self.save.clicked.connect(self._save_pending)
        buttons.addWidget(self.save)
        self.convert = QPushButton("Use image")
        self.convert.clicked.connect(self._use_image)
        buttons.addWidget(self.convert)
        self.delete = QPushButton("Delete")
        self.delete.clicked.connect(self._delete)
        buttons.addWidget(self.delete)
        self.clear = QPushButton("Clear all…")
        self.clear.clicked.connect(self._clear)
        buttons.addWidget(self.clear)
        layout.addLayout(buttons)
        self._controls()
        self._status()

    @property
    def busy(self) -> bool:
        return self.worker is not None

    @property
    def days(self) -> int:
        return int(self.retention.currentData())

    def _open_store(self) -> ClipboardStore:
        if self.store is None:
            self.store = self.store_factory()
        if not self._retention.isActive():
            self._retention.start()
        return self.store

    def _controls(self) -> None:
        current = self.items.currentItem()
        self.enable.setVisible(not self.enabled)
        self.toggle.setVisible(self.enabled)
        self.toggle.setText("Resume" if self.paused else "Pause")
        self.capture.setEnabled(self.enabled and not self.paused and not self.busy)
        self.save.setVisible(self.pending is not None)
        self.save.setEnabled(self.pending is not None and not self.paused)
        self.convert.setEnabled(current is not None and current.data(Qt.ItemDataRole.UserRole + 1) == "image")
        self.delete.setEnabled(current is not None)
        self.clear.setEnabled(self.enabled)

    def _status(self) -> None:
        if not self.enabled:
            detail = "Clipboard history is off."
        elif self.listener is not None:
            detail = "Recording from approved Windows apps for up to 15 minutes. Pause to stop."
        elif self.paused:
            detail = "Clipboard history is paused."
        else:
            detail = "Manual import is ready. Luma saves only the items you approve."
        self.status.setText(detail)

    def _enable(self) -> None:
        decision = QMessageBox.question(
            self, "Enable local clipboard history?",
            "Copied text, links and images may contain secrets. Luma cannot identify all sensitive items. "
            "Saved items are encrypted locally and expire. On Windows you can choose apps for a visible "
            "recording session. On macOS, import is manual and the original app may be unknown.",
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No, QMessageBox.StandardButton.No,
        )
        if decision != QMessageBox.StandardButton.Yes:
            return
        try:
            self._open_store()
        except (ClipboardError, CredentialError, sqlite3.Error, OSError, ValueError, ImportError):
            self.status.setText("The encrypted clipboard store is unavailable. History stays off.")
            return
        self.enabled = True
        self.settings.setValue(_ENABLED, True)
        self._controls()
        self._status()

    def _toggle(self) -> None:
        if self.paused:
            self.resume()
        else:
            self.pause()

    @Slot()
    def pause(self) -> None:
        self.paused = True
        self.pending = None
        self._dirty = False
        self._stop.stop()
        if self.listener is not None:
            self.listener.close()
            self.listener = None
        if self.worker is not None and self.worker.mode != "converter":
            self.worker.requestInterruption()
        self._controls()
        self._status()

    def resume(self) -> None:
        if not self.enabled or not self.paused:
            return
        if not self.isVisible():
            return
        try:
            self._open_store()
        except (ClipboardError, CredentialError, sqlite3.Error, OSError, ValueError, ImportError):
            self.status.setText("Clipboard history could not resume. Review app permissions and try again.")
            return
        apps = _app_ids(str(self.settings.value(_RECORD, "")))
        recording_unavailable = False
        platform = sys.platform
        if platform == "win32" and apps:
            try:
                from luma.clipboard.windows import Listener

                self.listener = Listener(int(self.window().winId()), self._changed, self._suspend)
                self._stop.start()
            except (ClipboardError, OSError, ImportError):
                recording_unavailable = True
        self.paused = False
        self._controls()
        self._status()
        if recording_unavailable:
            self.status.setText("Windows recording is unavailable. Use Import clipboard to review and save an item.")

    def _changed(self) -> None:
        if self.paused or self.listener is None:
            return
        if self.busy:
            self._dirty = True
        else:
            self._read("record", explicit=False)

    def _suspend(self) -> None:
        self.paused = True
        if self.worker is not None:
            self.worker.requestInterruption()
        self.pause_requested.emit()

    def _choose_apps(self) -> None:
        picked, _ = QFileDialog.getOpenFileNames(self, "Choose apps allowed to publish clipboard items", "", "Applications (*.exe)")
        if picked:
            self.pause()
            self.settings.setValue(_RECORD, ";".join(picked))
            self.status.setText(f"{len(picked)} Windows apps approved. Resume to start recording.")

    def _save_exclusions(self) -> None:
        value = self.excluded.text().strip()
        if value != self.settings.value(_EXCLUDED, ""):
            self.pause()
            self.settings.setValue(_EXCLUDED, value)

    def _import(self) -> None:
        if not self.paused:
            self.pending = None
            self._controls()
            self._read("manual", explicit=True)

    def import_image(self, *, explicit: bool) -> bool:
        return self._read("converter", explicit=explicit)

    def cancel_image_import(self) -> None:
        if self.worker is not None and self.worker.mode == "converter":
            self.worker.requestInterruption()

    def _read(self, mode: str, *, explicit: bool) -> bool:
        if self.busy or (mode != "converter" and (not self.enabled or self.paused)):
            return False
        apps = _app_ids(str(self.settings.value(_RECORD, ""))) if mode == "record" else frozenset()
        if mode == "record" and not apps:
            return False
        worker = ReadWorker(self, _app_ids(str(self.settings.value(_EXCLUDED, ""))), mode, explicit, apps)
        self.worker = worker
        worker.completed.connect(self._read_complete)
        worker.finished.connect(self._read_finished)
        worker.finished.connect(worker.deleteLater)
        worker.start()
        self._controls()
        return True

    @Slot(object, str)
    def _read_complete(self, item: Item | None, error: str) -> None:
        worker = self.worker
        if worker is None or worker.isInterruptionRequested():
            return
        if worker.mode == "converter":
            self.import_finished.emit(ClipboardImage(item.data) if item is not None else None, error)
        elif not self.paused:
            if worker.mode == "record":
                if item is not None:
                    self._save(item)
            elif item is None:
                self.status.setText(error)
            else:
                self.pending = item
                sample = "Clipboard image" if item.kind == "image" else " ".join(item.data.decode("utf-8").split())[:100]
                self.status.setText(f"Review before saving · {sample}")
                self._controls()

    @Slot()
    def _read_finished(self) -> None:
        self.worker = None
        self._controls()
        if self._dirty:
            self._dirty = False
            self._changed()
        self.job_finished.emit()

    def _save(self, item: Item) -> None:
        try:
            self._open_store().save(item, self.days)
            self.refresh()
            if self.listener is None:
                self.status.setText("Item saved locally.")
        except (ClipboardError, CredentialError, sqlite3.Error, OSError, ValueError, ImportError):
            self.pause()
            self.status.setText("Could not save encrypted clipboard history. Capture paused.")

    def _save_pending(self) -> None:
        if self.pending is not None and not self.paused:
            item, self.pending = self.pending, None
            self._save(item)
        self._controls()

    def show_history(self, query: str) -> None:
        previous = self.query.blockSignals(True)
        self.query.setText(query)
        self.query.blockSignals(previous)
        self.refresh()
        self.query.setFocus()

    def refresh(self) -> None:
        self.items.clear()
        if self.enabled:
            try:
                for entry in self._open_store().search(self.query.text(), self.days):
                    row = QListWidgetItem(entry.preview)
                    row.setData(Qt.ItemDataRole.UserRole, entry.id)
                    row.setData(Qt.ItemDataRole.UserRole + 1, entry.kind)
                    self.items.addItem(row)
            except (ClipboardError, CredentialError, sqlite3.Error, OSError, ValueError, ImportError):
                self.status.setText("Encrypted clipboard history is unavailable.")
        self._controls()

    def _expire(self) -> None:
        if self.isVisible():
            self.refresh()
        elif self.store is not None:
            try:
                self.store.prune(self.days)
            except (sqlite3.Error, OSError):
                self.pause()

    def _retention_changed(self) -> None:
        self.settings.setValue(_RETENTION, self.days)
        self.refresh()

    def _delete(self) -> None:
        row = self.items.currentItem()
        if self.store is not None and row is not None:
            try:
                self.store.delete(row.data(Qt.ItemDataRole.UserRole))
                self.refresh()
            except (sqlite3.Error, OSError):
                self.status.setText("Could not delete the selected item.")

    def _clear(self) -> None:
        decision = QMessageBox.question(
            self, "Clear clipboard history?", "Permanently delete all items saved by Luma?",
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No, QMessageBox.StandardButton.No,
        )
        if decision != QMessageBox.StandardButton.Yes:
            return
        self.pause()
        if self.store is not None:
            try:
                self.store.clear()
                self.refresh()
                self.status.setText("Luma clipboard history cleared.")
            except (sqlite3.Error, OSError):
                self.status.setText("Could not clear clipboard history.")
        else:
            self.status.setText("Unlock the encrypted history store to clear it.")

    def _use_image(self) -> None:
        row = self.items.currentItem()
        if self.store is not None and row is not None:
            try:
                item = self.store.fetch(row.data(Qt.ItemDataRole.UserRole), self.days)
                if item is not None and item.kind == "image":
                    self.image_requested.emit(ClipboardImage(item.data))
                else:
                    self.refresh()
            except (ClipboardError, sqlite3.Error, OSError):
                self.status.setText("Could not read the saved image.")

    def dismiss(self) -> None:
        self.pause()
        self.items.clear()
        # Avoid search work while disposing of a private draft.
        previous = self.query.blockSignals(True)
        self.query.clear()
        self.query.blockSignals(previous)

    def shutdown(self) -> None:
        self.dismiss()
        self._retention.stop()
        if self.worker is not None:
            self.worker.requestInterruption()
