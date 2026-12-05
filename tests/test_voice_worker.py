"""Regressionsprüfung: optionale Zweittranskription darf Original nicht verlieren."""

import sys

import numpy as np
import pytest

pytest.importorskip("PySide6")
import luma.gui.voice_worker as voice_module


def test_second_transcription_error_keeps_first_text(monkeypatch):
    calls = []

    def fake_transcribe(audio, language=None):
        calls.append(language)
        if language == "de":
            raise RuntimeError("second pass failed")
        return "Wie ist es draussen"

    monkeypatch.setattr(voice_module, "record_audio", lambda **kwargs: object())
    monkeypatch.setattr(voice_module, "transcribe_audio", fake_transcribe)
    monkeypatch.setattr(voice_module, "process_command", lambda text, source, **kwargs: f"ok: {text}")

    worker = voice_module.VoiceWorker()
    transcripts, results, errors = [], [], []
    worker.transcript_ready.connect(transcripts.append)
    worker.result_ready.connect(results.append)
    worker.error_occurred.connect(errors.append)
    worker.run()

    assert calls == [None, "de"]
    assert transcripts == ["Wie ist es draussen"]
    assert results == ["ok: Wie ist es draussen"]
    assert errors == []


@pytest.mark.parametrize("transcript", ["calculate 5 + 3", "berechne 5 plus 3", "Open Laser 02.pdf"])
def test_routed_commands_use_one_whisper_pass(monkeypatch, transcript):
    calls = []
    monkeypatch.setattr(voice_module, "record_audio", lambda **kwargs: object())
    def transcribe(audio, language=None):
        calls.append(language)
        return transcript
    monkeypatch.setattr(voice_module, "transcribe_audio", transcribe)
    monkeypatch.setattr(voice_module, "process_command", lambda text, **kwargs: text)
    result = []
    worker = voice_module.VoiceWorker()
    worker.result_ready.connect(result.append)
    worker.run()
    assert calls == [None]
    assert result == [transcript]


def test_wake_audio_transcribes_without_reopening_mic_and_strips_wake_prefix(monkeypatch):
    def unexpected(**kwargs):
        raise AssertionError("Captured wake audio should be reused")
    monkeypatch.setattr(voice_module, "record_audio", unexpected)
    monkeypatch.setattr(voice_module, "transcribe_audio", lambda audio: "Luma, Open Laser 02.pdf")
    monkeypatch.setattr(voice_module, "process_command", lambda text, **kwargs: text)
    worker = voice_module.VoiceWorker(audio=np.zeros(1, dtype=np.float32))
    result = []
    worker.result_ready.connect(result.append)
    worker.run()
    assert result == ["Open Laser 02.pdf"]


def test_selection_worker_returns_context_and_never_routes_general_commands(monkeypatch):
    context = object()
    monkeypatch.setattr(voice_module, "record_audio", lambda **kwargs: object())
    monkeypatch.setattr(voice_module, "transcribe_audio", lambda audio: "Open Laser.pdf")
    def unexpected(*args, **kwargs):
        raise AssertionError("General commands cannot run in a file selection context")
    monkeypatch.setattr(voice_module, "process_command", unexpected)
    worker = voice_module.VoiceWorker(selection_context=context)
    selected = []
    worker.selection_ready.connect(lambda token, text: selected.append((token, text)))
    worker.run()
    assert selected == [(context, "Open Laser.pdf")]


@pytest.mark.parametrize("language", ["en", "de"])
def test_explicit_transcription_language_uses_a_single_pass(monkeypatch, language):
    calls = []
    monkeypatch.setattr(voice_module, "record_audio", lambda **kwargs: object())

    def transcribe(audio, language=None):
        calls.append(language)
        return "Wie ist es draussen"

    monkeypatch.setattr(voice_module, "transcribe_audio", transcribe)
    monkeypatch.setattr(voice_module, "process_command", lambda text, **kwargs: text)
    worker = voice_module.VoiceWorker(language=language)
    result = []
    worker.result_ready.connect(result.append)
    worker.run()
    assert calls == [language]
    assert result == ["Wie ist es draussen"]


@pytest.mark.skipif(sys.platform == "win32", reason="MLX Whisper test")
def test_whisper_rejects_non_text_transcript(tmp_path, monkeypatch):
    import mlx_whisper  # pyright: ignore[reportMissingImports]

    from luma.audio import speech_to_text

    monkeypatch.setattr(speech_to_text, "installed_model", lambda repo: tmp_path)
    monkeypatch.setattr(mlx_whisper, "transcribe", lambda *args, **kwargs: {"text": None})
    with pytest.raises(ValueError, match="invalid transcript"):
        speech_to_text.transcribe_audio(np.zeros(1, dtype=np.float32))


def test_voice_uses_the_opt_in_public_lookup_before_model_interpretation(monkeypatch):
    from luma.gui import voice_worker
    from luma.knowledge import Citation, KnowledgeAnswer

    source = Citation("NASA", "https://www.nasa.gov/technology/example/")
    monkeypatch.setattr(voice_worker, "transcribe_audio", lambda *args, **kwargs: "Latest technology news")
    monkeypatch.setattr(voice_worker, "record_audio", lambda **kwargs: object())
    monkeypatch.setattr(voice_worker, "current_answer", lambda *args, **kwargs: KnowledgeAnswer("A sourced fact.", source))

    def unexpected(*args, **kwargs):
        raise AssertionError("A matched source should bypass command inference")

    monkeypatch.setattr(voice_worker, "process_command", unexpected)
    worker = voice_worker.VoiceWorker()
    replies = []
    worker.result_ready.connect(replies.append)
    worker.run()
    assert replies == ["A sourced fact."] and worker.citation == source


@pytest.mark.parametrize(("transcript", "answered"), [
    ("Explain how a heat pump works", True),
    ("Write a short poem about autumn", True),
    ("Thank you.", False),
    ("Thanks for watching!", False),
    ("Hmm", False),
])
def test_requests_without_a_command_get_an_answer_but_noise_does_not(monkeypatch, transcript, answered):
    monkeypatch.setattr(voice_module, "record_audio", lambda **kwargs: object())
    monkeypatch.setattr(voice_module, "transcribe_audio", lambda *args, **kwargs: transcript)
    monkeypatch.setattr(voice_module, "current_answer", lambda *args, **kwargs: None)

    def unknown(text, **kwargs):
        kwargs["on_outcome"](False)
        return "Unknown command."

    monkeypatch.setattr(voice_module, "process_command", unknown)
    monkeypatch.setattr(voice_module, "local_chat_reply", lambda *args, **kwargs: "A short answer.")
    worker = voice_module.VoiceWorker()
    results, errors = [], []
    worker.result_ready.connect(results.append)
    worker.error_occurred.connect(errors.append)
    worker.run()
    assert (results, errors) == ((["A short answer."], []) if answered else ([], ["Unknown command."]))
