"""Controls for conversation retention and explicitly saved memories."""

import sqlite3

from PySide6.QtCore import Qt
from PySide6.QtWidgets import (
    QCheckBox,
    QComboBox,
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
from luma.memory.conversations import RETENTION_DAYS
from luma.memory.personal import PersonalMemory


class PrivacySettings(QWidget):
    def __init__(self, chat: ChatPanel, memory: PersonalMemory) -> None:
        super().__init__()
        self.chat = chat
        self.memory = memory
        layout = QVBoxLayout(self)

        history = QGroupBox("Conversation history")
        history_form = QFormLayout(history)
        self.retention = QComboBox()
        self.retention.setAccessibleName("Conversation retention")
        for days in RETENTION_DAYS:
            self.retention.addItem(f"{days} days since last activity" if days else "Keep until deleted", days)
        self.retention.setCurrentIndex(RETENTION_DAYS.index(chat.store.retention_days()))
        self.retention.activated.connect(self._retention_changed)
        history_form.addRow("&Retention", self.retention)
        clear_history = QPushButton("Clear conversation history…")
        clear_history.clicked.connect(self._clear_history)
        history_form.addRow(clear_history)
        layout.addWidget(history)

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
        self.status.setWordWrap(True)
        layout.addWidget(self.status)
        self._refresh()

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
