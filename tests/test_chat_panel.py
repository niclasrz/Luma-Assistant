"""Conversation UI can start without installing the optional local model."""

import pytest
from PySide6.QtWidgets import QApplication

from luma.gui.chat_panel import ChatPanel
from luma.memory.conversations import ConversationStore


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
