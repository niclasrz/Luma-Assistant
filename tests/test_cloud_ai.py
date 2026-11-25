from collections.abc import Callable
from dataclasses import dataclass

import httpx
import pytest
from PySide6.QtCore import QEventLoop, QTimer
from PySide6.QtWidgets import QMessageBox

from luma.gui import chat_panel
from luma.gui.cloud_settings import CloudSettings, model_setting
from luma.integrations import cloud_ai, http
from luma.integrations.cloud_ai import CloudConfig, CloudProvider, CloudReply
from luma.paths import application_settings


@pytest.mark.parametrize(
    "provider,host,endpoint,body",
    [
        (CloudProvider.OPENAI, "api.openai.com", "/v1/responses", {
            "output": [{"type": "message", "content": [{"type": "output_text", "text": "Berlin"}]}],
            "usage": {"input_tokens": 12, "output_tokens": 3},
        }),
        (CloudProvider.ANTHROPIC, "api.anthropic.com", "/v1/messages", {
            "content": [{"type": "text", "text": "Berlin"}], "usage": {"input_tokens": 12, "output_tokens": 3},
        }),
    ],
)
def test_cloud_request_contains_only_the_confirmed_message(monkeypatch, provider, host, endpoint, body):
    import json

    requests: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        return httpx.Response(200, json=body)

    client = httpx.Client
    monkeypatch.setattr(http.httpx, "Client", lambda **kwargs: client(transport=httpx.MockTransport(handler), **kwargs))
    monkeypatch.setattr(cloud_ai, "read_secret", lambda slot: "fixture_only_key")
    config = CloudConfig(provider, "fixture-chat")
    assert cloud_ai.reply(config, "Capital of Germany?") == CloudReply("Berlin", 12, 3)

    request, = requests
    assert request.url.host == host
    assert request.url.path == endpoint
    payload = json.loads(request.content)
    assert "tools" not in payload
    assert "fixture_only_key" not in request.content.decode()
    if provider is CloudProvider.OPENAI:
        assert payload["input"] == "Capital of Germany?"
        assert payload["store"] is False
    else:
        assert payload["messages"] == [{"role": "user", "content": "Capital of Germany?"}]


def test_provider_redirect_is_rejected_before_reusing_authorization(monkeypatch):
    visited = []

    def handler(request):
        visited.append(request.url.host)
        return httpx.Response(302, headers={"Location": "https://example.invalid/model"})

    client = httpx.Client
    monkeypatch.setattr(http.httpx, "Client", lambda **kwargs: client(transport=httpx.MockTransport(handler), **kwargs))
    with pytest.raises(http.HttpError) as error:
        http.request_object("GET", "https://provider.invalid/test", headers={"Authorization": "Bearer test"})
    assert error.value.status == 302
    assert visited == ["provider.invalid"]


def _await_job(signal, start: Callable[[], None]) -> None:
    loop = QEventLoop()
    signal.connect(loop.quit)
    QTimer.singleShot(5000, loop.quit)
    start()
    loop.exec()
    signal.disconnect(loop.quit)


def test_ui_requires_per_message_confirmation_and_preserves_the_draft(app, monkeypatch):
    requests = []

    def respond(config, message, **kwargs):
        requests.append((config, message))
        return CloudReply("Berlin", 12, 3)

    monkeypatch.setattr(chat_panel, "cloud_reply", respond)
    application_settings().setValue(model_setting(CloudProvider.OPENAI), "fixture-chat")
    panel = chat_panel.ChatPanel()
    assert panel.reply_source.currentText() == "On-device"
    panel.reply_source.setCurrentIndex(1)
    panel.question.setText("Capital of Germany?")
    monkeypatch.setattr(QMessageBox, "question", lambda *args: QMessageBox.StandardButton.No)
    panel._send()
    assert panel.question.text() == "Capital of Germany?"
    assert not panel.store.list_conversations()
    assert not requests
    monkeypatch.setattr(QMessageBox, "question", lambda *args: QMessageBox.StandardButton.Yes)
    _await_job(panel.job_finished, panel._send)
    assert not panel.busy
    assert requests == [(CloudConfig(CloudProvider.OPENAI, "fixture-chat"), "Capital of Germany?")]
    assert "12 input / 3 output tokens" in panel.status.text()
    assert "Berlin" in panel.transcript.toPlainText()
    panel.close()


def test_saved_model_preferences_exclude_the_key(app, monkeypatch):
    from luma.gui import cloud_settings

    @dataclass
    class Stored:
        slot: str = ""
        secret: str = ""

    stored = Stored()

    def save(slot: str, secret: str) -> None:
        stored.slot = slot
        stored.secret = secret

    monkeypatch.setattr(cloud_settings, "save_secret", save)
    panel = CloudSettings()
    panel.model.setText("fixture-chat")
    panel.key.setText("fixture_only_key")
    _await_job(panel.job_finished, panel.save.click)
    assert not panel.busy
    assert not panel.key.text()
    assert stored == Stored(CloudProvider.OPENAI.key_slot, "fixture_only_key")
    settings = application_settings()
    assert settings.value(model_setting(CloudProvider.OPENAI)) == "fixture-chat"
    assert all("fixture_only_key" not in str(settings.value(key)) for key in settings.allKeys())
