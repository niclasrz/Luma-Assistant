"""Controls for conversation retention and explicitly saved memories."""

import sqlite3
from pathlib import Path

from PySide6.QtCore import QIODevice, QSaveFile, Qt, QThread, Signal
from PySide6.QtWidgets import (
    QCheckBox,
    QComboBox,
    QFileDialog,
    QFormLayout,
    QGroupBox,
    QHBoxLayout,
    QInputDialog,
    QLabel,
    QLineEdit,
    QListWidget,
    QListWidgetItem,
    QMessageBox,
    QPushButton,
    QVBoxLayout,
    QWidget,
)

from luma.gui.chat_panel import ChatPanel
from luma.gui.selected_text import APPROVALS_KEY
from luma.integrations.credentials import CredentialError, remove_secret, save_secret
from luma.markets.twelve_data import KEY_SLOT as TWELVE_DATA_KEY_SLOT
from luma.memory.conversations import RETENTION_DAYS, ConversationStore
from luma.memory.personal import PersonalMemory
from luma.paths import application_settings
from luma.web.configuration import (
    BRAVE,
    BRAVE_SLOT,
    BUILT_IN,
    PROVIDER_KEY,
    SEARXNG,
    SEARXNG_KEY,
    searxng_address,
)


class HistoryArchiveWorker(QThread):
    status = Signal(str)
    restored = Signal()

    def __init__(self, store: ConversationStore, path: Path, restore: bool, parent: QWidget) -> None:
        super().__init__(parent)
        self.store, self.path, self.restore = store, path, restore

    def run(self) -> None:
        try:
            if self.restore:
                added, skipped = self.store.restore_archive(self.path, self.isInterruptionRequested)
                self.status.emit(f"Restored {added} conversations. Skipped {skipped} already on this device.")
                self.restored.emit()
            else:
                count = self._backup()
                self.status.emit(f"Saved a backup of {count} conversations.")
        except InterruptedError:
            self.status.emit("Conversation archive cancelled.")
        except ValueError as error:
            self.status.emit(str(error) if not isinstance(error, UnicodeError) else "The backup contains invalid text.")
        except (OSError, sqlite3.Error):
            self.status.emit("Could not finish the archive. Check the file and available space, then try again.")

    def _backup(self) -> int:
        if self.path.is_symlink() or self.path.resolve() == self.store.path.resolve():
            raise ValueError("Choose a regular file for the backup.")
        destination = QSaveFile(str(self.path))
        if not destination.open(QIODevice.OpenModeFlag.WriteOnly):
            raise OSError("Cannot open backup.")

        try:
            count = self.store.write_archive(destination.write, self.isInterruptionRequested)
            if self.isInterruptionRequested():
                raise InterruptedError("Conversation archive cancelled.")
            if not destination.commit():
                raise OSError("Cannot save backup.")
            return count
        except Exception:
            destination.cancelWriting()
            raise


class PrivacySettings(QWidget):
    job_finished = Signal()
    clipboard_requested = Signal()

    def __init__(self, chat: ChatPanel, memory: PersonalMemory) -> None:
        super().__init__()
        self.chat = chat
        self.memory = memory
        self.worker: HistoryArchiveWorker | None = None
        layout = QVBoxLayout(self)
        clipboard = QPushButton("Clipboard history…")
        clipboard.clicked.connect(self.clipboard_requested.emit)
        layout.addWidget(clipboard)
        clear_selection = QPushButton("Clear selected-content app approvals")
        clear_selection.clicked.connect(lambda: application_settings().remove(APPROVALS_KEY))
        layout.addWidget(clear_selection)

        history = QGroupBox("Conversation history")
        history_form = QFormLayout(history)
        self.retention = QComboBox()
        self.retention.setAccessibleName("Conversation retention")
        for days in RETENTION_DAYS:
            self.retention.addItem(f"{days} days since last activity" if days else "Keep until deleted", days)
        self.retention.setCurrentIndex(RETENTION_DAYS.index(chat.store.retention_days()))
        self.retention.activated.connect(self._retention_changed)
        history_form.addRow("&Retention", self.retention)
        archive_buttons = QHBoxLayout()
        self.backup = QPushButton("Back up history…")
        self.backup.clicked.connect(lambda: self._choose_archive(restore=False))
        archive_buttons.addWidget(self.backup)
        self.restore = QPushButton("Restore…")
        self.restore.setAccessibleName("Restore conversation backup")
        self.restore.clicked.connect(lambda: self._choose_archive(restore=True))
        archive_buttons.addWidget(self.restore)
        history_form.addRow(archive_buttons)
        self.clear_history = QPushButton("Clear conversation history…")
        self.clear_history.clicked.connect(self._clear_history)
        history_form.addRow(self.clear_history)
        layout.addWidget(history)

        layout.addWidget(self._web_search())
        layout.addWidget(self._market_data())

        saved = QGroupBox("Long-term memory")
        memory_layout = QVBoxLayout(saved)
        self.enabled = QCheckBox("Use saved notes in local chat")
        self.enabled.setChecked(memory.is_enabled())
        self.enabled.toggled.connect(self._toggle_memory)
        memory_layout.addWidget(self.enabled)
        description = QLabel(
            "Add facts or preferences you want Luma to remember. Local chat can use the five most "
            "recently added notes. Luma only saves the notes you enter here."
        )
        description.setWordWrap(True)
        memory_layout.addWidget(description)
        self.notes = QListWidget()
        self.notes.setAccessibleName("Saved memory notes")
        memory_layout.addWidget(self.notes)
        buttons = QHBoxLayout()
        for name, slot in (
            ("Add…", self._add), ("Edit…", self._edit), ("Delete…", self._delete), ("Clear notes…", self._clear_notes),
        ):
            button = QPushButton(name)
            button.clicked.connect(slot)
            buttons.addWidget(button)
        memory_layout.addLayout(buttons)
        layout.addWidget(saved, 1)
        self.status = QLabel()
        self.status.setTextFormat(Qt.TextFormat.PlainText)
        self.status.setWordWrap(True)
        layout.addWidget(self.status)
        self._refresh()

    def _web_search(self) -> QGroupBox:
        group = QGroupBox("Web search")
        form = QFormLayout(group)
        description = QLabel(
            "Online lookup uses Wikipedia, news, package and developer sources that need no account. "
            "For general web results, add your own Brave Search API key or a SearXNG instance. "
            "Only the short search query is sent."
        )
        description.setWordWrap(True)
        form.addRow(description)
        self.search_provider = QComboBox()
        self.search_provider.setAccessibleName("General web search provider")
        for label, value in (("Built-in sources", BUILT_IN), ("Brave Search API", BRAVE), ("SearXNG instance", SEARXNG)):
            self.search_provider.addItem(label, value)
        settings = application_settings()
        self.search_provider.setCurrentIndex(max(0, self.search_provider.findData(settings.value(PROVIDER_KEY, BUILT_IN))))
        self.search_provider.currentIndexChanged.connect(self._show_search_field)
        form.addRow("&Provider", self.search_provider)
        self.search_detail = QLineEdit()
        self.search_detail.setMaxLength(300)
        form.addRow(self.search_detail)
        self.search_save = QPushButton("Save web search")
        self.search_save.clicked.connect(self._save_web_search)
        form.addRow(self.search_save)
        self._show_search_field()
        return group

    def _show_search_field(self) -> None:
        choice = self.search_provider.currentData()
        self.search_detail.clear()
        self.search_detail.setVisible(choice != BUILT_IN)
        brave = choice == BRAVE
        self.search_detail.setEchoMode(QLineEdit.EchoMode.Password if brave else QLineEdit.EchoMode.Normal)
        self.search_detail.setAccessibleName("Brave Search API key" if brave else "SearXNG address")
        self.search_detail.setPlaceholderText(
            "API key · leave blank to keep the saved key" if brave else "https://search.example.org"
        )
        if choice == SEARXNG:
            self.search_detail.setText(str(application_settings().value(SEARXNG_KEY, "")))

    def _save_web_search(self) -> None:
        settings = application_settings()
        choice = self.search_provider.currentData()
        detail = self.search_detail.text().strip()
        try:
            if choice == SEARXNG:
                settings.setValue(SEARXNG_KEY, searxng_address(detail))
            elif choice == BRAVE and detail:
                if not detail.isascii() or not detail.isprintable() or not 16 <= len(detail) <= 200:
                    raise ValueError("Enter the API key from your Brave Search API dashboard.")
                save_secret(BRAVE_SLOT, detail)
            elif choice == BUILT_IN:
                remove_secret(BRAVE_SLOT)
        except (ValueError, CredentialError) as error:
            self.status.setText(str(error))
            return
        settings.setValue(PROVIDER_KEY, choice)
        if choice == BRAVE:
            self.search_detail.clear()
        self.status.setText({
            BUILT_IN: "Web search uses built-in sources. Any saved Brave key was removed.",
            BRAVE: "Brave Search is used for general web results. The key is stored in the system credential vault.",
            SEARXNG: "Your SearXNG instance is used for general web results.",
        }[choice])

    def _market_data(self) -> QGroupBox:
        group = QGroupBox("Market data")
        form = QFormLayout(group)
        description = QLabel(
            "Stock and index quotes come from Twelve Data with your own free API key (twelvedata.com). The free "
            "Basic plan is for personal use, allows 8 requests a minute and 800 a day, and covers regular-session "
            "prices. Quotes are fetched only when you ask and only while Online lookup is on."
        )
        description.setWordWrap(True)
        form.addRow(description)
        self.market_key = QLineEdit()
        self.market_key.setEchoMode(QLineEdit.EchoMode.Password)
        self.market_key.setMaxLength(200)
        self.market_key.setAccessibleName("Twelve Data API key")
        self.market_key.setPlaceholderText("API key · leave blank to keep the saved key")
        form.addRow("&API key", self.market_key)
        buttons = QHBoxLayout()
        save = QPushButton("Save key")
        save.clicked.connect(self._save_market_key)
        remove = QPushButton("Remove key")
        remove.clicked.connect(self._remove_market_key)
        buttons.addWidget(save)
        buttons.addWidget(remove)
        buttons.addStretch()
        form.addRow(buttons)
        return group

    def _save_market_key(self) -> None:
        detail = self.market_key.text().strip()
        try:
            if not detail:
                raise ValueError("Paste the API key from your Twelve Data dashboard.")
            if not detail.isascii() or not detail.isprintable() or " " in detail or not 16 <= len(detail) <= 200:
                raise ValueError("Enter the API key exactly as shown in your Twelve Data dashboard.")
            save_secret(TWELVE_DATA_KEY_SLOT, detail)
        except (ValueError, CredentialError) as error:
            self.status.setText(str(error))
            return
        self.market_key.clear()
        self.status.setText("The Twelve Data key is stored in the system credential vault.")

    def _remove_market_key(self) -> None:
        try:
            remove_secret(TWELVE_DATA_KEY_SLOT)
        except CredentialError as error:
            self.status.setText(str(error))
            return
        self.market_key.clear()
        self.status.setText("The Twelve Data key was removed. Stock quotes are off until you add a key.")

    @property
    def busy(self) -> bool:
        return self.worker is not None

    def cancel(self) -> None:
        if self.worker is not None:
            self.status.setText("Cancelling the conversation archive…")
            self.worker.requestInterruption()

    def _choose_archive(self, *, restore: bool) -> None:
        if self.busy or self.chat.busy:
            self.status.setText("Wait for the current conversation task to finish.")
            return
        if restore:
            path, _ = QFileDialog.getOpenFileName(self, "Restore conversation history", "", "Luma history (*.jsonl)")
        else:
            path, _ = QFileDialog.getSaveFileName(
                self, "Save a readable local backup", "Luma-History.jsonl", "Luma history (*.jsonl)",
            )
        if not path:
            return
        archive = Path(path)
        if archive.suffix.casefold() != ".jsonl":
            self.status.setText("Choose a conversation backup filename ending in .jsonl.")
            return
        self.worker = HistoryArchiveWorker(self.chat.store, archive, restore, self)
        self.worker.status.connect(self.status.setText)
        self.worker.restored.connect(self._reload_restored_history)
        self.worker.finished.connect(self._archive_finished)
        self.worker.finished.connect(self.worker.deleteLater)
        for control in (self.backup, self.restore, self.clear_history, self.retention):
            control.setEnabled(False)
        self.status.setText("Restoring history…" if restore else "Backing up history…")
        self.worker.start()

    def _reload_restored_history(self) -> None:
        if not self.chat.busy:
            self.chat.reload_history()

    def _archive_finished(self) -> None:
        self.worker = None
        for control in (self.backup, self.restore, self.clear_history, self.retention):
            control.setEnabled(True)
        self.job_finished.emit()

    def _confirm(self, title: str, detail: str) -> bool:
        return QMessageBox.question(
            self, title, detail,
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
            QMessageBox.StandardButton.No,
        ) == QMessageBox.StandardButton.Yes

    def _retention_changed(self, index: int) -> None:
        days = RETENTION_DAYS[index]
        saved = self.chat.store.retention_days()
        if days == saved:
            return
        if self.chat.busy:
            self.status.setText("Wait for the current response before changing retention.")
        elif not days or self._confirm(
            "Change conversation retention",
            f"Delete conversations inactive for more than {days} days and apply this rule going forward?",
        ):
            try:
                deleted = self.chat.store.set_retention(days)
                self.chat.reload_history()
                self.status.setText(f"Retention saved. Removed {deleted} expired conversations.")
                return
            except sqlite3.Error:
                self.status.setText("Could not change retention. Try again.")
        self.retention.setCurrentIndex(RETENTION_DAYS.index(saved))

    def _clear_history(self) -> None:
        if self.chat.busy:
            self.status.setText("Wait for the current response before clearing history.")
            return
        if self._confirm("Clear conversation history", "Permanently delete all conversations from this computer?"):
            try:
                self.chat.store.clear_all()
                self.chat.reload_history()
                self.status.setText("Conversation history cleared.")
            except sqlite3.Error:
                self.status.setText("Could not clear conversation history. Try again.")

    def _toggle_memory(self, enabled: bool) -> None:
        try:
            self.memory.set_enabled(enabled)
        except sqlite3.Error:
            self.enabled.blockSignals(True)
            self.enabled.setChecked(not enabled)
            self.enabled.blockSignals(False)
            self.status.setText("Could not change memory settings. Try again.")

    def _refresh(self) -> None:
        self.notes.clear()
        for note in self.memory.notes():
            item = QListWidgetItem(note.text)
            item.setData(Qt.ItemDataRole.UserRole, note.id)
            self.notes.addItem(item)

    def _add(self) -> None:
        self._edit_note(None, "")

    def _edit(self) -> None:
        item = self.notes.currentItem()
        if item is not None:
            self._edit_note(int(item.data(Qt.ItemDataRole.UserRole)), item.text())

    def _edit_note(self, note_id: int | None, old_text: str) -> None:
        text, saved = QInputDialog.getText(
            self, "Memory note", "Fact or preference", QLineEdit.EchoMode.Normal, old_text,
        )
        if saved:
            try:
                self.memory.save(text, note_id)
                self._refresh()
                self.status.setText("Note saved on this computer.")
            except ValueError as error:
                self.status.setText(str(error))
            except sqlite3.Error:
                self.status.setText("Could not save this note. Try again.")

    def _delete(self) -> None:
        item = self.notes.currentItem()
        if item is not None and self._confirm("Delete note", "Permanently delete this memory note?"):
            self._remove_notes(int(item.data(Qt.ItemDataRole.UserRole)))

    def _clear_notes(self) -> None:
        if self._confirm("Clear memory", "Permanently delete all saved memory notes?"):
            self._remove_notes(None)

    def _remove_notes(self, note_id: int | None) -> None:
        try:
            self.memory.delete(note_id)
            self._refresh()
            self.status.setText("Saved notes updated.")
        except sqlite3.Error:
            self.status.setText("Could not delete the selected notes. Try again.")
