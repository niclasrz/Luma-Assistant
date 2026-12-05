"""Local conversation persistence and conservative offline chat."""

import sqlite3
from threading import Event, Thread

import pytest

from luma.ai.backend import ChatMessage
from luma.ai.chat import local_chat_reply
from luma.ai.config import AIConfig
from luma.ai.context import ContextLimitError, fit_context
from luma.ai.local_session import LocalModelSession
from luma.ai.model_catalog import BALANCED, LIGHT, PROFILES
from luma.ai.profile_settings import PROFILE_KEY, resolve_profile, selected_model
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
    def stream_chat(self, messages, **_kwargs):
        self.messages = messages
        yield "Ber"
        yield "lin."


def test_chat_uses_local_backend_for_stable_question():
    chunks = []
    assert local_chat_reply("Capital of Germany?", [], FakeBackend(), on_text=chunks.append) == "Berlin."
    assert chunks == ["Ber", "lin."]


def test_chat_uses_completed_turns_and_leaves_cancelled_questions_out(tmp_path):
    store = ConversationStore(tmp_path / "history.sqlite3")
    conversation = store.create(first_message="What is the capital of Germany?")
    store.append(conversation.id, "assistant", "Berlin.")
    store.append(conversation.id, "user", "This was cancelled")
    fake = FakeBackend()
    local_chat_reply("What country is it in?", store.messages(conversation.id), fake)
    assert fake.messages[0]["role"] == "system"
    assert fake.messages[1:] == [
        {"role": "user", "content": "What is the capital of Germany?"},
        {"role": "assistant", "content": "Berlin."},
        {"role": "user", "content": "What country is it in?"},
    ]


def test_context_drops_whole_earliest_exchanges():
    turns: list[ChatMessage] = [
        {"role": "system", "content": "Rules"},
        {"role": "user", "content": "First"},
        {"role": "assistant", "content": "Reply"},
        {"role": "user", "content": "Follow-up"},
    ]
    assert fit_context(turns, len, 2) == turns[:1] + turns[-1:]
    with pytest.raises(ContextLimitError):
        fit_context(turns, len, 1)


def test_stream_closes_immediately_after_cancellation():
    cancelled = Event()
    closed = Event()

    class StreamingBackend:
        def stream_chat(self, *_args, **_kwargs):
            try:
                yield "first"
                yield "second"
            finally:
                closed.set()

    with pytest.raises(InterruptedError):
        local_chat_reply(
            "Question?", [], StreamingBackend(), on_text=lambda _text: cancelled.set(),
            stop_requested=cancelled.is_set,
        )
    assert closed.is_set()


def test_arithmetic_uses_local_calculator_without_model():
    assert local_chat_reply("Calculate 2.5 times 8", []) == "20.0"
    assert local_chat_reply("Was ist 4 * 18?", []) == "72"


def test_local_session_reuses_model_and_releases_it_on_switch_and_idle(monkeypatch):
    from luma.ai import local_session

    created = []

    class Backend:
        def __init__(self, config):
            self.config = config
            self.closed = Event()
            created.append(self)

        def close(self):
            self.closed.set()

    monkeypatch.setattr(local_session, "create_backend", Backend)
    session = LocalModelSession(idle_seconds=0.25)
    first = AIConfig("mlx", "a")
    second = AIConfig("mlx", "b")
    with session.use(first) as backend:
        assert backend is created[0]
    with session.use(first) as backend:
        assert backend is created[0]
        assert not created[0].closed.is_set()
    with session.use(second) as backend:
        assert backend is created[1]
        assert created[0].closed.is_set()
    assert created[1].closed.wait(5)


def test_local_session_can_cancel_while_another_request_owns_model(monkeypatch):
    from luma.ai import local_session

    class Backend:
        def close(self):
            pass

    monkeypatch.setattr(local_session, "create_backend", lambda _config: Backend())
    session = LocalModelSession(idle_seconds=0.01)
    config = AIConfig("mlx", "a")
    waiting, cancelled, interrupted = Event(), Event(), Event()

    def queued_request():
        waiting.set()
        try:
            with session.use(config, cancelled.is_set):
                pass
        except InterruptedError:
            interrupted.set()

    with session.use(config):
        thread = Thread(target=queued_request)
        thread.start()
        assert waiting.wait(5)
        cancelled.set()
        assert interrupted.wait(5)
    thread.join(5)


def test_first_use_falls_back_to_an_installed_profile():
    assert PROFILES == (LIGHT, BALANCED)

    def installed(profile):
        return profile == LIGHT

    result = resolve_profile(BALANCED, 3072, installed, first_use=True)
    assert result.config == LIGHT.config(2048)
    assert "installed Light" in result.notice
    explicit = resolve_profile(BALANCED, 3072, installed, first_use=False)
    assert explicit.config == BALANCED.config(3072)


def test_retired_quality_preference_uses_balanced_without_rewriting_preferences(tmp_path, monkeypatch):
    from PySide6.QtCore import QSettings

    from luma import models, windows_models

    settings = QSettings(str(tmp_path / "profiles.ini"), QSettings.Format.IniFormat)
    settings.setValue(PROFILE_KEY, "Quality")
    monkeypatch.setattr("luma.ai.profile_settings.application_settings", lambda: settings)
    for module in (models, windows_models):
        monkeypatch.setattr(module, "installed_model", lambda _name: tmp_path)
    assert selected_model().config == BALANCED.config(3072)
    assert settings.value(PROFILE_KEY) == "Quality"


def test_chat_does_not_invent_live_facts():
    class UnexpectedBackend:
        def stream_chat(self, *_args, **_kwargs):
            raise AssertionError("Offline model should not answer live data")

    assert "cannot verify" in local_chat_reply("What is the current population?", [], UnexpectedBackend())


def test_live_question_does_not_initialize_the_model(monkeypatch):
    from luma.ai import local_session

    def unexpected(_config):
        pytest.fail("A model is unnecessary for the offline notice.")

    monkeypatch.setattr(local_session, "create_backend", unexpected)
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
