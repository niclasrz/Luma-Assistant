"""On-device conversation history and optional local-model chat."""

from __future__ import annotations

from PySide6.QtCore import Qt, QThread, Signal
from PySide6.QtWidgets import (
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QListWidget,
    QListWidgetItem,
    QMessageBox,
    QPlainTextEdit,
    QPushButton,
    QSplitter,
    QVBoxLayout,
    QWidget,
)

from luma.ai.chat import local_chat_reply
from luma.memory.conversations import ConversationStore, Message


class LocalChatWorker(QThread):
    answer_ready = Signal(str)
    failed = Signal(str)

    def __init__(self, question: str, history: tuple[Message, ...], parent: QWidget) -> None:
        super().__init__(parent)
        self.question = question
        self.history = history

    def run(self) -> None:
        try:
            # Load the optional model only when chat is explicitly requested.
            from luma.ai.factory import create_backend

            answer = local_chat_reply(self.question, self.history, create_backend())
            if not self.isInterruptionRequested():
                self.answer_ready.emit(answer)
        except Exception as error:
            if not self.isInterruptionRequested():
                self.failed.emit(
                    f"Local model unavailable or failed: {type(error).__name__}: {error}. "
                    "Open Model Setup in the orb menu to install a compatible local model."
                )


class ChatPanel(QWidget):
    """A deliberately small chat surface; no hidden cloud requests."""

    def __init__(self, parent: QWidget | None = None, store: ConversationStore | None = None) -> None:
        super().__init__(parent)
        self.store = store if store is not None else ConversationStore()
        self.active_id: str | None = None
        self.worker: LocalChatWorker | None = None

        layout = QVBoxLayout(self)
        heading = QLabel("Local Assistant")
        heading.setObjectName("sectionHeading")
        layout.addWidget(heading)
        description = QLabel(
            "Conversations are saved on this computer. The local model is optional; "
            "current facts require a future source-backed web integration."
        )
        description.setWordWrap(True)
        layout.addWidget(description)

        splitter = QSplitter(Qt.Orientation.Horizontal, self)
        left = QWidget()
        left_layout = QVBoxLayout(left)
        left_layout.addWidget(QLabel("Conversations"))
        self.conversations = QListWidget()
        self.conversations.currentItemChanged.connect(self._select_conversation)
        left_layout.addWidget(self.conversations)
        self.new_button = QPushButton("New conversation")
        self.new_button.clicked.connect(self._new)
        left_layout.addWidget(self.new_button)
        self.delete_button = QPushButton("Delete conversation")
        self.delete_button.clicked.connect(self._delete)
        left_layout.addWidget(self.delete_button)
        splitter.addWidget(left)

        right = QWidget()
        right_layout = QVBoxLayout(right)
        self.transcript = QPlainTextEdit()
        self.transcript.setReadOnly(True)
        self.transcript.setPlaceholderText("Ask a general question using a local model.")
        right_layout.addWidget(self.transcript)
        input_row = QHBoxLayout()
        self.question = QLineEdit()
        self.question.setPlaceholderText("Ask Luma…")
        self.question.setAccessibleName("Chat message")
        self.question.returnPressed.connect(self._send)
        input_row.addWidget(self.question)
        self.send_button = QPushButton("Send")
        self.send_button.clicked.connect(self._send)
        input_row.addWidget(self.send_button)
        right_layout.addLayout(input_row)
        splitter.addWidget(right)
        splitter.setSizes([230, 700])
        layout.addWidget(splitter)
        self._refresh()

    @property
    def busy(self) -> bool:
        return self.worker is not None and self.worker.isRunning()

    def _refresh(self) -> None:
        self.conversations.blockSignals(True)
        self.conversations.clear()
        for conv in self.store.list_conversations():
            item = QListWidgetItem(conv.title)
            item.setData(Qt.ItemDataRole.UserRole, conv.id)
            self.conversations.addItem(item)
            if conv.id == self.active_id:
                self.conversations.setCurrentItem(item)
        self.conversations.blockSignals(False)

    def _select_conversation(self, current: QListWidgetItem | None, previous: QListWidgetItem | None) -> None:
        if current is None or self.busy:
            return
        identifier = current.data(Qt.ItemDataRole.UserRole)
        if not isinstance(identifier, str):
            return
        self.active_id = identifier
        self._show_messages()

    def _show_messages(self) -> None:
        self.transcript.clear()
        if self.active_id is None:
            return
        for message in self.store.messages(self.active_id, limit=100):
            name = "You" if message.role == "user" else "Luma"
            self.transcript.appendPlainText(f"{name}: {message.content}\n")

    def _new(self) -> None:
        if self.busy:
            return
        self.active_id = None
        self.conversations.clearSelection()
        self.transcript.clear()
        self.question.setFocus()

    def _delete(self) -> None:
        if self.busy or self.active_id is None:
            return
        decision = QMessageBox.question(
            self, "Delete conversation", "Permanently delete this conversation?",
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
            QMessageBox.StandardButton.No,
        )
        if decision != QMessageBox.StandardButton.Yes:
            return
        self.store.delete(self.active_id)
        self.active_id = None
        self.transcript.clear()
        self._refresh()

    def _send(self) -> None:
        if self.busy:
            return
        text = self.question.text().strip()
        if not text:
            return
        if self.active_id is None:
            self.active_id = self.store.create(text[:80]).id
        history = tuple(self.store.messages(self.active_id, limit=8))
        self.store.append(self.active_id, "user", text)
        self._show_messages()
        self.question.clear()
        self._refresh()
        worker = LocalChatWorker(text, history, self)
        self.worker = worker
        self.send_button.setEnabled(False)
        self.question.setEnabled(False)
        self.new_button.setEnabled(False)
        self.delete_button.setEnabled(False)
        worker.answer_ready.connect(self._answer)
        worker.failed.connect(self._error)
        worker.finished.connect(self._finished)
        worker.finished.connect(worker.deleteLater)
        worker.start()

    def _answer(self, answer: str) -> None:
        if self.active_id is not None:
            self.store.append(self.active_id, "assistant", answer)
        self._show_messages()

    def _error(self, message: str) -> None:
        self.transcript.appendPlainText(f"Error: {message}\n")

    def _finished(self) -> None:
        self.worker = None
        self.send_button.setEnabled(True)
        self.question.setEnabled(True)
        self.new_button.setEnabled(True)
        self.delete_button.setEnabled(True)
        self._refresh()
