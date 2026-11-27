"""On-device conversation history and optional local-model chat."""

from __future__ import annotations

import logging
import sqlite3
import time
from collections.abc import Callable

from PySide6.QtCore import (
    QIODevice,
    QSaveFile,
    Qt,
    QThread,
    QTimer,
    QUrl,
    Signal,
)
from PySide6.QtGui import (
    QDesktopServices,
    QFont,
    QPalette,
    QTextCharFormat,
    QTextCursor,
)
from PySide6.QtWidgets import (
    QCheckBox,
    QComboBox,
    QFileDialog,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QListWidget,
    QListWidgetItem,
    QMessageBox,
    QPlainTextEdit,
    QPushButton,
    QSplitter,
    QStackedWidget,
    QTextBrowser,
    QVBoxLayout,
    QWidget,
)

from luma.ai.backend import LocalRuntimeUnavailableError
from luma.ai.chat import calculation_reply, local_chat_reply
from luma.ai.context import ContextLimitError
from luma.core.command import Intent
from luma.core.controller import process_command
from luma.gui.cloud_settings import model_setting
from luma.gui.model_setup import ModelSetupDialog
from luma.gui.orb_reply import display_number
from luma.gui.typography import RESULT_PT
from luma.integrations.cloud_ai import CloudConfig, CloudError, CloudProvider
from luma.integrations.cloud_ai import reply as cloud_reply
from luma.integrations.credentials import CredentialError
from luma.integrations.http import NetworkError
from luma.knowledge import Citation, trusted_source_url
from luma.memory.conversations import MAX_MESSAGE_LENGTH, ConversationStore, Message
from luma.memory.personal import PersonalMemory
from luma.nlu.router import route_command
from luma.paths import application_settings


class LocalChatWorker(QThread):
    answer_ready = Signal(str)
    text_ready = Signal(str)
    model_notice = Signal(str)
    failed = Signal(str)

    def __init__(
        self, question: str, history: tuple[Message, ...], parent: QWidget, *,
        online: bool = False, notes: tuple[str, ...] = (), cloud: CloudConfig | None = None,
    ) -> None:
        super().__init__(parent)
        self.question = question
        self.history = history
        self.online = online
        self.notes = notes
        self.cloud = cloud
        self.citation: Citation | None = None

    def _set_citation(self, citation: Citation) -> None:
        self.citation = citation

    def run(self) -> None:
        pending: list[str] = []
        next_update = 0.0

        def queue_text(text: str) -> None:
            nonlocal next_update
            pending.append(text)
            now = time.monotonic()
            if now >= next_update:
                self.text_ready.emit("".join(pending))
                pending.clear()
                next_update = now + 0.05

        try:
            if route_command(self.question).intent is Intent.OPEN_FILE:
                answer = process_command(self.question, source="text", stop_requested=self.isInterruptionRequested)
            elif self.cloud is None:
                answer = local_chat_reply(
                    self.question, self.history, on_text=queue_text,
                    on_model_notice=self.model_notice.emit,
                    on_citation=self._set_citation, online=self.online, notes=self.notes,
                    stop_requested=self.isInterruptionRequested,
                )
            else:
                reply = cloud_reply(self.cloud, self.question, stop_requested=self.isInterruptionRequested)
                status = f"{self.cloud.provider.label} · {self.cloud.model}"
                if reply.input_tokens is not None and reply.output_tokens is not None:
                    status += f" · {reply.input_tokens:,} input / {reply.output_tokens:,} output tokens"
                self.model_notice.emit(status)
                answer = reply.text
            if not self.isInterruptionRequested():
                self.answer_ready.emit(answer)
        except InterruptedError:
            return
        except (ContextLimitError, LocalRuntimeUnavailableError, CloudError, CredentialError, NetworkError) as error:
            self.failed.emit(str(error))
        except FileNotFoundError:
            self.failed.emit("Install a local chat model in Model Setup, then try again.")
        except Exception:
            logging.getLogger(__name__).error("Chat response failed", exc_info=self.cloud is None)
            if not self.isInterruptionRequested():
                self.failed.emit(
                    "Check your provider configuration in Integrations and try again." if self.cloud is not None else
                    "The local model could not answer. Check the installation in Model Setup and try again."
                )


class ChatPanel(QWidget):
    """A deliberately small chat surface; no hidden cloud requests."""

    job_finished = Signal()
    response_started = Signal()
    response_completed = Signal(bool)
    recover_file = Signal()
    talk_pressed = Signal()
    talk_released = Signal()
    reading_changed = Signal()

    def __init__(
        self, parent: QWidget | None = None, store: ConversationStore | None = None, *,
        memory: PersonalMemory | None = None, open_tool: Callable[[str], None] | None = None,
    ) -> None:
        super().__init__(parent)
        self.store = store if store is not None else ConversationStore()
        self.memory = memory
        self.open_tool = open_tool
        self.active_id: str | None = None
        self.worker: LocalChatWorker | None = None
        self._cancel_requested = False
        self._stream_started = False
        self._model_notice = ""
        self.settings = application_settings()

        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(8)
        toolbar = QHBoxLayout()
        self.history_button = QPushButton("History")
        self.history_button.setCheckable(True)
        self.history_button.toggled.connect(self._show_history)
        toolbar.addWidget(self.history_button)
        self.options_button = QPushButton("Options")
        self.options_button.setCheckable(True)
        toolbar.addWidget(self.options_button)
        toolbar.addStretch()
        self.talk_button = QPushButton("Hold to talk")
        self.talk_button.setToolTip("Hold the button or focus it and hold Space. Release to run a local voice command.")
        self.talk_button.pressed.connect(self.talk_pressed)
        self.talk_button.released.connect(self.talk_released)
        toolbar.addWidget(self.talk_button)
        layout.addLayout(toolbar)

        reply_options = QWidget()
        reply_options.hide()
        self.options_button.toggled.connect(reply_options.setVisible)
        options = QHBoxLayout(reply_options)
        options.setContentsMargins(0, 0, 0, 0)
        self.online_lookup = QCheckBox("Online lookup")
        self.online_lookup.setToolTip(
            "Fetch public data from the World Bank, ECB, Python.org and the Swiss Federal Administration. "
            "Your messages and conversation history stay on this computer."
        )
        self.online_lookup.setAccessibleDescription(self.online_lookup.toolTip())
        self.online_lookup.setChecked(self.settings.value("online_knowledge_enabled", False, type=bool) is True)
        self.online_lookup.toggled.connect(lambda enabled: self.settings.setValue("online_knowledge_enabled", enabled))
        options.addWidget(self.online_lookup)
        self.reply_source = QComboBox()
        self.reply_source.setAccessibleName("Response provider")
        self.reply_source.addItem("On-device", None)
        for provider in CloudProvider:
            self.reply_source.addItem(f"{provider.label} API", provider)
        options.addWidget(self.reply_source)
        options.addStretch()
        model_button = QPushButton("Models…")
        model_button.setAccessibleName("Local model setup")
        model_button.clicked.connect(self._show_model_setup)
        options.addWidget(model_button)
        layout.addWidget(reply_options)

        self.splitter = QSplitter(Qt.Orientation.Vertical, self)
        self.splitter.setChildrenCollapsible(False)
        self.history = QWidget()
        self.history.hide()
        left_layout = QVBoxLayout(self.history)
        left_layout.setContentsMargins(0, 0, 0, 0)
        self.search = QLineEdit()
        self.search.setPlaceholderText("Search conversations")
        self.search.setAccessibleName("Search conversations")
        self.search.setClearButtonEnabled(True)
        self.search.setMaxLength(120)
        self._search_timer = QTimer(self)
        self._search_timer.setSingleShot(True)
        self._search_timer.setInterval(150)
        self._search_timer.timeout.connect(self._refresh)
        self.search.textChanged.connect(lambda _text: self._search_timer.start())
        left_layout.addWidget(self.search)
        self.conversations = QListWidget()
        self.conversations.setAccessibleName("Saved conversations")
        self.conversations.currentItemChanged.connect(self._select_conversation)
        left_layout.addWidget(self.conversations)
        history_controls = QHBoxLayout()
        self.new_button = QPushButton("New")
        self.new_button.setAccessibleName("New conversation")
        self.new_button.clicked.connect(self._new)
        history_controls.addWidget(self.new_button)
        self.export_button = QPushButton("Export…")
        self.export_button.setAccessibleName("Export conversation")
        self.export_button.clicked.connect(self._export)
        history_controls.addWidget(self.export_button)
        self.delete_button = QPushButton("Delete…")
        self.delete_button.setAccessibleName("Delete conversation")
        self.delete_button.clicked.connect(self._delete)
        history_controls.addWidget(self.delete_button)
        left_layout.addLayout(history_controls)
        self.splitter.addWidget(self.history)

        right = QWidget()
        right_layout = QVBoxLayout(right)
        right_layout.setContentsMargins(0, 0, 0, 0)
        self.reading = QStackedWidget()
        self.transcript = QTextBrowser()
        self.transcript.setOpenLinks(False)
        self.transcript.anchorClicked.connect(self._open_citation)
        self.transcript.setAccessibleName("Conversation transcript")
        self.reading.addWidget(self.transcript)
        self.result_card = QWidget()
        result_layout = QVBoxLayout(self.result_card)
        result_layout.setContentsMargins(0, 0, 0, 0)
        result_header = QHBoxLayout()
        self.result_heading = QLabel("Voice response")
        self.result_heading.setObjectName("sectionHeading")
        result_header.addWidget(self.result_heading)
        result_header.addStretch()
        back = QPushButton("Back to chat")
        back.clicked.connect(self.clear_orb_result)
        result_header.addWidget(back)
        result_layout.addLayout(result_header)
        self.orb_result = QPlainTextEdit()
        self.orb_result.setAccessibleName("Latest voice response")
        self.orb_result.setReadOnly(True)
        result_layout.addWidget(self.orb_result, 1)
        self.recover_button = QPushButton("Choose another file…")
        self.recover_button.clicked.connect(self.recover_file)
        result_layout.addWidget(self.recover_button, alignment=Qt.AlignmentFlag.AlignLeft)
        self.result_source = QPushButton("Source")
        self.result_source.clicked.connect(self._open_result_source)
        self._result_citation: Citation | None = None
        result_layout.addWidget(self.result_source, alignment=Qt.AlignmentFlag.AlignLeft)
        self.reading.addWidget(self.result_card)
        right_layout.addWidget(self.reading, 1)
        self.splitter.addWidget(right)
        layout.addWidget(self.splitter, 1)
        self.splitter.hide()

        self.status = QLabel()
        self.status.setWordWrap(True)
        self.status.setTextFormat(Qt.TextFormat.PlainText)
        layout.addWidget(self.status)

        input_row = QHBoxLayout()
        self.question = QLineEdit()
        self.question.setPlaceholderText("Ask Luma…")
        self.question.setAccessibleName("Chat message")
        self.question.setToolTip("Ask a question or type ‘show my scheduled tasks’ to manage local schedules.")
        self.question.returnPressed.connect(self._send)
        input_row.addWidget(self.question)
        self.send_button = QPushButton("Send")
        self.send_button.setProperty("primaryAction", True)
        self.send_button.clicked.connect(self._send)
        input_row.addWidget(self.send_button)
        self.cancel_button = QPushButton("Cancel")
        self.cancel_button.setEnabled(False)
        self.cancel_button.hide()
        self.cancel_button.clicked.connect(self.cancel)
        input_row.addWidget(self.cancel_button)
        layout.addLayout(input_row)
        self._prune_history()
        self._retention_timer = QTimer(self)
        self._retention_timer.setInterval(60 * 60 * 1000)
        self._retention_timer.timeout.connect(self._prune_history)
        self._retention_timer.start()

    @property
    def busy(self) -> bool:
        return self.worker is not None

    def show_history(self) -> None:
        self.history_button.setChecked(True)

    def _show_history(self, visible: bool) -> None:
        self.history.setVisible(visible)
        self._update_reading()
        if visible:
            self.splitter.setSizes([108, 130])

    @property
    def reading_open(self) -> bool:
        return not self.splitter.isHidden()

    def _update_reading(self) -> None:
        visible = (
            self.active_id is not None or self.history_button.isChecked()
            or self.reading.currentWidget() is self.result_card or not self.transcript.document().isEmpty()
        )
        if visible != self.reading_open:
            self.splitter.setVisible(visible)
            self.reading_changed.emit()

    def show_orb_result(
        self, message: str, *, recoverable: bool, citation: Citation | None = None, heading: str = "Voice response",
    ) -> None:
        number = display_number(message)
        font = QFont(self.transcript.font())
        if number is not None:
            font.setPointSize(RESULT_PT)
            font.setWeight(QFont.Weight.DemiBold)
            message = number
        self.result_heading.setText("Result" if number is not None else heading)
        self.orb_result.setFont(font)
        self.orb_result.setPlainText(message)
        self.recover_button.setVisible(recoverable)
        self._result_citation = citation if citation is not None and trusted_source_url(citation.url) else None
        self.result_source.setVisible(self._result_citation is not None)
        self.result_source.setToolTip(self._result_citation.title if self._result_citation is not None else "")
        self.reading.setCurrentWidget(self.result_card)
        self._update_reading()

    def _open_result_source(self) -> None:
        if self._result_citation is not None:
            self._open_citation(QUrl(self._result_citation.url))

    def clear_orb_result(self) -> None:
        self.reading.setCurrentWidget(self.transcript)
        self._update_reading()

    def _show_model_setup(self) -> None:
        ModelSetupDialog(self).exec()

    def _prune_history(self) -> None:
        if self.busy:
            return
        try:
            if self.store.prune_expired():
                self.reload_history()
            else:
                self._refresh()
        except sqlite3.Error:
            logging.getLogger(__name__).exception("Could not refresh conversation history")
            self.status.setText("Could not refresh conversation history. Try again later.")

    def reload_history(self) -> None:
        if self.active_id is not None and all(
            entry.id != self.active_id for entry in self.store.list_conversations()
        ):
            self.active_id = None
        self._show_messages()
        self._refresh()

    def _refresh(self) -> None:
        entries = self.store.list_conversations(self.search.text())
        self.conversations.blockSignals(True)
        self.conversations.clear()
        for conv in entries:
            item = QListWidgetItem(conv.title)
            item.setData(Qt.ItemDataRole.UserRole, conv.id)
            self.conversations.addItem(item)
            if conv.id == self.active_id:
                self.conversations.setCurrentItem(item)
        self.conversations.blockSignals(False)
        self.export_button.setEnabled(self.active_id is not None and not self.busy)

    def _select_conversation(self, current: QListWidgetItem | None, previous: QListWidgetItem | None) -> None:
        if current is None or self.busy:
            return
        identifier = current.data(Qt.ItemDataRole.UserRole)
        if not isinstance(identifier, str):
            return
        self.active_id = identifier
        self._show_messages()
        self.export_button.setEnabled(True)

    def _show_messages(self) -> None:
        self.transcript.clear()
        self.clear_orb_result()
        if self.active_id is None:
            return
        for message in self.store.messages(self.active_id, limit=100):
            name = "You" if message.role == "user" else "Luma"
            self._append_text(f"{name}: {message.content}")
            if message.citation is not None:
                self._append_text(f"Source · {message.citation.title}", citation=message.citation)
            self._append_text("")

    def _append_text(self, text: str, *, new_line: bool = True, citation: Citation | None = None) -> None:
        cursor = self.transcript.textCursor()
        cursor.movePosition(QTextCursor.MoveOperation.End)
        if new_line and not cursor.atStart():
            cursor.insertBlock()
        style = QTextCharFormat()
        if citation is not None and trusted_source_url(citation.url):
            style.setAnchor(True)
            style.setAnchorHref(citation.url)
            style.setForeground(self.transcript.palette().color(QPalette.ColorRole.Link))
            style.setFontUnderline(True)
        cursor.insertText(text, style)
        self.transcript.setTextCursor(cursor)
        self._update_reading()

    @staticmethod
    def _open_citation(url: QUrl) -> None:
        if trusted_source_url(url.toString()):
            QDesktopServices.openUrl(url)

    def _new(self) -> None:
        if self.busy:
            return
        self.active_id = None
        self.conversations.setCurrentRow(-1)
        self._show_messages()
        self.export_button.setEnabled(False)
        self.question.setFocus()

    def _export(self) -> None:
        if self.busy or self.active_id is None:
            return
        path, _filter = QFileDialog.getSaveFileName(
            self, "Export conversation", "Luma conversation.txt", "Text files (*.txt)",
        )
        if not path:
            return
        destination = QSaveFile(path)

        def write(text: str) -> None:
            data = text.encode("utf-8")
            if destination.write(data) != len(data):
                raise OSError("Transcript write failed.")

        try:
            if not destination.open(QIODevice.OpenModeFlag.WriteOnly):
                raise OSError("Transcript could not be opened.")
            self.store.write_transcript(self.active_id, write)
            if not destination.commit():
                raise OSError("Transcript could not be committed.")
        except (OSError, sqlite3.Error, ValueError):
            destination.cancelWriting()
            self._error("Could not export this conversation. Check the destination and try again.")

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
        self._show_messages()
        self._refresh()

    def _send(self) -> None:
        if self.busy:
            return
        text = self.question.text().strip()
        if not text:
            return
        if len(text) > MAX_MESSAGE_LENGTH:
            self._error(f"Use at most {MAX_MESSAGE_LENGTH:,} characters per message.")
            return
        intent = route_command(text).intent
        if intent is Intent.SCHEDULE:
            result = process_command(text, confirm_schedule=self._confirm_schedule)
            self.show_orb_result(result, recoverable=False, heading="Scheduled tasks")
            self.status.clear()
            self.question.clear()
            return
        if self.open_tool is not None and intent in (
            Intent.OPEN_CONVERTER, Intent.OPEN_CALENDAR, Intent.CLIPBOARD_HEIC,
            Intent.CLIPBOARD_SEARCH, Intent.CLIPBOARD_PAUSE, Intent.CLIPBOARD_RESUME, Intent.SCREEN, Intent.WINDOW,
            Intent.DIAGNOSTICS, Intent.MAINTENANCE, Intent.SELECTED_SUMMARY,
        ):
            self.status.setText(process_command(text, on_tool_opened=self.open_tool))
            self.question.clear()
            return
        cloud = None
        provider = self.reply_source.currentData()
        if intent is not Intent.OPEN_FILE and isinstance(provider, CloudProvider) and calculation_reply(text) is None:
            try:
                cloud = CloudConfig(provider, str(self.settings.value(model_setting(provider), "")))
            except ValueError:
                self.status.setText("Save the API key and model ID in Integrations first.")
                return
            approved = QMessageBox.question(
                self, f"Send to {provider.label}?",
                f"Send this message to {provider.label} using {cloud.model}? Your provider may charge for this request.",
                QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
                QMessageBox.StandardButton.No,
            )
            if approved != QMessageBox.StandardButton.Yes:
                return
        try:
            history = ()
            notes = self.memory.local_context() if cloud is None and self.memory is not None else ()
            if self.active_id is None:
                self.active_id = self.store.create(text[:80], first_message=text).id
            else:
                if cloud is None:
                    history = tuple(self.store.messages(self.active_id, limit=32))
                self.store.append(self.active_id, "user", text)
        except (OSError, sqlite3.Error):
            logging.getLogger(__name__).exception("Could not save the question")
            self._error("Could not save your message. Your text is still in the input field.")
            return
        self._show_messages()
        self.question.clear()
        self._refresh()
        worker = LocalChatWorker(
            text, history, self, online=self.online_lookup.isChecked(), notes=notes, cloud=cloud,
        )
        self.worker = worker
        self._stream_started = False
        self._model_notice = ""
        self.status.setText(f"Waiting for {cloud.provider.label}…" if cloud is not None else "Preparing response…")
        self.reply_source.setEnabled(False)
        self.send_button.setEnabled(False)
        self.send_button.hide()
        self.cancel_button.setEnabled(True)
        self.cancel_button.show()
        self.question.setEnabled(False)
        self.new_button.setEnabled(False)
        self.export_button.setEnabled(False)
        self.delete_button.setEnabled(False)
        self.search.setEnabled(False)
        self.conversations.setEnabled(False)
        worker.text_ready.connect(self._stream_text)
        worker.model_notice.connect(self._show_model_notice)
        worker.answer_ready.connect(self._answer)
        self.response_started.emit()
        worker.failed.connect(self._error)
        worker.finished.connect(self._finished)
        worker.finished.connect(worker.deleteLater)
        worker.start()

    def _confirm_schedule(self, summary: str) -> bool:
        dialog = QMessageBox(self)
        dialog.setWindowTitle("Confirm schedule change")
        dialog.setTextFormat(Qt.TextFormat.PlainText)
        dialog.setText(summary)
        dialog.setStandardButtons(QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No)
        dialog.setDefaultButton(QMessageBox.StandardButton.No)
        return dialog.exec() == QMessageBox.StandardButton.Yes

    def _show_model_notice(self, notice: str) -> None:
        if not self._cancel_requested:
            self._model_notice = notice
            self.status.setText(notice)

    def _stream_text(self, text: str) -> None:
        if self._cancel_requested:
            return
        if not self._stream_started:
            self._stream_started = True
            self.status.setText(self._model_notice or "Responding…")
            self._append_text("Luma: " + text)
            return
        self._append_text(text, new_line=False)

    def _answer(self, answer: str) -> None:
        if self._cancel_requested or self.active_id is None:
            return
        self.cancel_button.setEnabled(False)
        citation = self.worker.citation if self.worker is not None else None
        try:
            self.store.append(self.active_id, "assistant", answer, citation=citation)
        except (OSError, sqlite3.Error, ValueError):
            logging.getLogger(__name__).exception("Could not save the answer")
            self._show_messages()
            self._stream_started = False
            self._append_text(f"Luma: {answer}")
            if citation is not None:
                self._append_text(f"Source · {citation.title}", citation=citation)
            self._error("The answer could not be saved to the conversation.")
            return
        self._show_messages()
        self.response_completed.emit(True)

    def _error(self, message: str) -> None:
        if not self._cancel_requested:
            if self._stream_started:
                self._show_messages()
            self._append_text(f"Error: {message}")
            self.response_completed.emit(False)

    def cancel(self) -> None:
        if self.worker is not None and self.cancel_button.isEnabled() and not self._cancel_requested:
            self._cancel_requested = True
            self.worker.requestInterruption()
            self.cancel_button.setEnabled(False)
            self.status.setText("Stopping after the current model operation…")

    def _finished(self) -> None:
        self.worker = None
        if self._cancel_requested:
            self._show_messages()
            self._append_text("Response cancelled.")
        self._cancel_requested = False
        self._stream_started = False
        self.status.setText(self._model_notice)
        self.send_button.setEnabled(True)
        self.send_button.show()
        self.cancel_button.setEnabled(False)
        self.cancel_button.hide()
        self.question.setEnabled(True)
        self.reply_source.setEnabled(True)
        self.new_button.setEnabled(True)
        self.delete_button.setEnabled(True)
        self.search.setEnabled(True)
        self.conversations.setEnabled(True)
        self._refresh()
        self.job_finished.emit()
