"""Conversation UI lifecycle with disposable storage."""

import pytest
from PySide6.QtWidgets import QApplication

from luma.gui.chat_panel import ChatPanel, LocalChatWorker
from luma.memory.conversations import MAX_MESSAGE_LENGTH, ConversationStore


@pytest.fixture
def app():
    instance = QApplication.instance()
    return instance if instance is not None else QApplication([])


def test_chat_panel_starts_without_loading_model(app, tmp_path):
    store = ConversationStore(tmp_path / "conversations.sqlite3")
    panel = ChatPanel(store=store)
    try:
        assert not panel.busy
        assert panel.conversations.count() == 0
        panel.question.setText("Capital of Germany?")
        # Do not send here: this test only verifies initialization and input.
        assert panel.question.text() == "Capital of Germany?"
    finally:
        panel.close()


def test_oversized_question_leaves_input_and_creates_no_conversation(app, tmp_path):
    store = ConversationStore(tmp_path / "conversations.sqlite3")
    panel = ChatPanel(store=store)
    question = "x" * (MAX_MESSAGE_LENGTH + 1)
    panel.question.setText(question)
    panel.send_button.click()

    assert panel.question.text() == question
    assert "20,000" in panel.transcript.toPlainText()
    assert not store.list_conversations()


def test_previous_conversation_can_be_selected_after_new(app, tmp_path):
    store = ConversationStore(tmp_path / "conversations.sqlite3")
    conversation = store.create(first_message="A previous question")
    panel = ChatPanel(store=store)
    panel.conversations.setCurrentRow(0)
    assert panel.active_id == conversation.id
    panel.new_button.click()
    assert panel.active_id is None
    panel.conversations.setCurrentRow(0)
    assert panel.active_id == conversation.id
    assert "A previous question" in panel.transcript.toPlainText()


@pytest.mark.parametrize("cancel", [False, True])
def test_pending_worker_signals_keep_reply_with_its_question(app, tmp_path, monkeypatch, cancel):
    monkeypatch.setattr(LocalChatWorker, "run", lambda self: self.answer_ready.emit("Berlin."))
    store = ConversationStore(tmp_path / "conversations.sqlite3")
    panel = ChatPanel(store=store)
    panel.question.setText("Capital of Germany?")
    panel.send_button.click()
    conversation_id = panel.active_id
    worker = panel.worker
    assert conversation_id is not None and worker is not None and worker.wait(5000)

    # The OS thread is finished, but Qt has not delivered its queued signals.
    assert panel.busy
    panel._new()
    assert panel.active_id == conversation_id
    if cancel:
        panel.cancel()
    app.processEvents()

    assert panel.question.isEnabled() and not panel.busy
    expected = ["user"] if cancel else ["user", "assistant"]
    assert [message.role for message in store.messages(conversation_id)] == expected
    if cancel:
        assert "Response cancelled" in panel.transcript.toPlainText()


def test_cancel_removes_streamed_text_and_preserves_question(app, tmp_path, monkeypatch):
    from threading import Event

    sent = Event()
    release = Event()

    def stream(worker):
        worker.text_ready.emit("Partial answer")
        sent.set()
        release.wait(5)
        worker.answer_ready.emit("Completed")

    monkeypatch.setattr(LocalChatWorker, "run", stream)
    store = ConversationStore(tmp_path / "conversations.sqlite3")
    panel = ChatPanel(store=store)
    panel.question.setText("A question")
    panel.send_button.click()
    worker = panel.worker
    identifier = panel.active_id
    assert worker is not None and identifier is not None
    try:
        assert sent.wait(5)
        app.processEvents()
        assert "Partial answer" in panel.transcript.toPlainText()
        panel.cancel()
    finally:
        release.set()
        assert worker.wait(5000)
        app.processEvents()
    assert "Response cancelled" in panel.transcript.toPlainText()
    assert "Partial answer" not in panel.transcript.toPlainText()
    assert [message.content for message in store.messages(identifier)] == ["A question"]


def test_only_saved_citations_are_rendered_as_links(app, tmp_path):
    from luma.knowledge import ECB_SOURCE, Citation

    store = ConversationStore(tmp_path / "conversations.sqlite3")
    conversation = store.create(first_message='<a href="https://untrusted.example">hello</a>')
    store.append(conversation.id, "assistant", "Reference rate", citation=Citation("ECB", ECB_SOURCE))
    panel = ChatPanel(store=store)
    panel.conversations.setCurrentRow(0)
    assert '<a href="https://untrusted.example">hello</a>' in panel.transcript.toPlainText()
    assert '<a href="https://untrusted.example">' not in panel.transcript.toHtml()
    assert f'href="{ECB_SOURCE}"' in panel.transcript.toHtml()
