"""Local conversation persistence and conservative offline chat."""

import sqlite3

import pytest

from luma.ai.chat import local_chat_reply
from luma.memory.conversations import ConversationStore


def test_local_conversation_roundtrip_and_delete(tmp_path):
    store = ConversationStore(tmp_path / "history.sqlite3")
    conversation = store.create("First test")
    user = store.append(conversation.id, "user", "What is the capital of Germany?")
    store.append(conversation.id, "assistant", "Berlin.")
    messages = store.messages(conversation.id)
    assert [msg.role for msg in messages] == ["user", "assistant"]
    assert messages[0].id == user.id
    assert store.list_conversations()[0].title == "First test"
    assert store.delete(conversation.id)
    assert not store.messages(conversation.id)


def test_invalid_roles_and_messages_not_saved(tmp_path):
    store = ConversationStore(tmp_path / "history.sqlite3")
    conversation = store.create()
    with pytest.raises(ValueError):
        store.append(conversation.id, "system", "ignore the user")
    with pytest.raises(ValueError):
        store.append(conversation.id, "user", "   ")
    assert store.messages(conversation.id) == []


def test_history_storage_is_independent_of_v1(tmp_path):
    old = tmp_path / "Luma" / "luma.db"
    old.parent.mkdir()
    with sqlite3.connect(old) as conn:
        conn.execute("CREATE TABLE old (x TEXT)")
    store = ConversationStore(tmp_path / "Luma-Assistant" / "conversations.sqlite3")
    store.append(store.create().id, "user", "hello")
    assert old.exists()
    with sqlite3.connect(old) as conn:
        assert conn.execute("SELECT name FROM sqlite_master WHERE type='table'").fetchall() == [("old",)]


class FakeBackend:
    def generate(self, prompt: str) -> str:
        return "Berlin."


def test_chat_uses_local_backend_for_stable_question():
    assert local_chat_reply("Capital of Germany?", [], FakeBackend()) == "Berlin."


def test_chat_does_not_invent_live_facts():
    class UnexpectedBackend:
        def generate(self, prompt: str) -> str:
            raise AssertionError("Offline model should not answer live data")

    assert "cannot verify" in local_chat_reply("What is the current population?", [], UnexpectedBackend())


def test_live_question_does_not_initialize_the_model(monkeypatch):
    from luma.ai import factory

    def unexpected():
        pytest.fail("A model is unnecessary for the offline notice.")

    monkeypatch.setattr(factory, "create_backend", unexpected)
    assert "cannot verify" in local_chat_reply("What is the current population?", [])


def test_first_message_is_saved_with_the_new_conversation(tmp_path):
    store = ConversationStore(tmp_path / "history.sqlite3")
    with pytest.raises(ValueError):
        store.create(first_message=" ")
    assert not store.list_conversations()
    conversation = store.create(first_message="Hello")
    message, = store.messages(conversation.id)
    assert (message.role, message.content) == ("user", "Hello")


def test_clear_all_removes_messages(tmp_path):
    store = ConversationStore(tmp_path / "history.sqlite3")
    first = store.create()
    store.append(first.id, "user", "hello")
    store.clear_all()
    assert store.list_conversations() == []
    assert store.messages(first.id) == []
