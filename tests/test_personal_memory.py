from collections.abc import Generator
from contextlib import closing
from datetime import UTC, datetime, timedelta

import pytest
from PySide6.QtWidgets import QMessageBox

from luma.ai.backend import ChatMessage
from luma.ai.chat import local_chat_reply
from luma.gui.command_center import CommandCenter
from luma.gui.privacy_settings import PrivacySettings
from luma.knowledge import Citation
from luma.memory.conversations import ConversationStore
from luma.memory.personal import PersonalMemory


def test_opt_in_memory_is_durable_and_independent_of_history(tmp_path):
    memory = PersonalMemory(tmp_path / "memory.db")
    history = ConversationStore(tmp_path / "history.db")
    history.create(first_message="A conversational fact")
    memory.save("Use Celsius.")
    assert not memory.is_enabled()
    assert not memory.local_context()
    note, = memory.notes()
    memory.save("Use Celsius and metric units.", note.id)
    memory.set_enabled(True)

    reopened = PersonalMemory(memory.path)
    assert reopened.is_enabled()
    assert reopened.local_context() == ("Use Celsius and metric units.",)
    history.clear_all()
    assert reopened.local_context() == ("Use Celsius and metric units.",)
    reopened.set_enabled(False)
    assert not reopened.local_context()
    assert reopened.notes()
    reopened.delete(note.id)
    assert not memory.notes()
    with pytest.raises(ValueError, match="deleted"):
        reopened.save("Do not recreate.", note.id)


def test_only_recent_explicit_notes_reach_local_model(tmp_path):
    memory = PersonalMemory(tmp_path / "memory.db")
    for count in range(7):
        memory.save(f"Note {count}")
    memory.set_enabled(True)
    requests: list[list[ChatMessage]] = []

    class Backend:
        def stream_chat(self, messages, **kwargs) -> Generator[str, None, None]:
            requests.append(messages)
            yield "OK"

    assert local_chat_reply("What should you remember?", (), Backend(), notes=memory.local_context()) == "OK"
    context = requests[0][0]["content"]
    assert '"Note 6"' in context and '"Note 2"' in context
    assert '"Note 1"' not in context
    assert requests[0][-1]["content"] == "What should you remember?"
    memory.set_enabled(False)
    local_chat_reply("What should you remember?", (), Backend(), notes=memory.local_context())
    assert "Note 6" not in requests[-1][0]["content"]


def test_retention_prunes_entire_expired_conversations_and_citations(tmp_path):
    store = ConversationStore(tmp_path / "history.db")
    expired = store.create(first_message="old")
    current = store.create(first_message="active")
    citation = Citation("Python", "https://www.python.org/downloads/release/python-3140/")
    store.append(expired.id, "assistant", "A cited answer", citation=citation)
    old = (datetime.now(UTC) - timedelta(days=31)).isoformat()
    with closing(store._connect()) as conn, conn:
        conn.execute("UPDATE conversations SET updated_at=? WHERE id=?", (old, expired.id))
    assert store.prune_expired() == 0
    assert store.set_retention(30) == 1
    assert [item.id for item in store.list_conversations()] == [current.id]
    assert not store.messages(expired.id)
    with closing(store._connect()) as conn:
        assert conn.execute("SELECT COUNT(*) FROM message_citations").fetchone() == (0,)
    assert ConversationStore(store.path).retention_days() == 30


def test_clear_history_requires_confirmation_in_settings(app, monkeypatch):
    center = CommandCenter()
    panel = center.findChild(PrivacySettings)
    assert panel is not None
    center.chat.active_id = center.chat.store.create(first_message="Keep until confirmed").id
    monkeypatch.setattr(QMessageBox, "question", lambda *args: QMessageBox.StandardButton.No)
    panel._clear_history()
    assert len(center.chat.store.list_conversations()) == 1
    monkeypatch.setattr(QMessageBox, "question", lambda *args: QMessageBox.StandardButton.Yes)
    panel._clear_history()
    assert not center.chat.store.list_conversations()
    assert center.chat.active_id is None
    center.close()
