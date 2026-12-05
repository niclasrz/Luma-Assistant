"""Packaged local inference probes."""

import json
import logging
from pathlib import Path


def windows_inference(output: str) -> None:
    import re
    import traceback
    import wave
    from tempfile import TemporaryDirectory

    import numpy as np
    from PySide6.QtCore import QSettings

    from luma import paths
    from luma.ai.gguf_backend import GGUFBackend
    from luma.ai.model_catalog import LIGHT
    from luma.audio.windows_stt import transcribe_windows_audio
    from luma.windows_models import WHISPER, install_model

    report = Path(output)
    results = {}
    try:
        import sounddevice

        host_apis = [str(api["name"]) for api in sounddevice.query_hostapis()]
        results["portaudio_hosts"] = host_apis
        results["standard_portaudio"] = bool(host_apis) and not any("asio" in name.casefold() for name in host_apis)
        with TemporaryDirectory(prefix="luma-windows-inference-") as temporary:
            paths.QStandardPaths.writableLocation = lambda _location: temporary
            QSettings.setDefaultFormat(QSettings.Format.IniFormat)
            QSettings.setPath(QSettings.Format.IniFormat, QSettings.Scope.UserScope, temporary)
            install_model(LIGHT.windows.repo, lambda _message: None)
            backend = GGUFBackend(LIGHT.config(LIGHT.default_context))
            try:
                reply = backend.generate("What is the capital of Germany? Answer with the city name only.")
                results["qwen_reply"] = reply
                results["qwen_answer_matches"] = bool(re.search(r"\bBerlin\b", reply, re.IGNORECASE))
            finally:
                backend.close()

            install_model(WHISPER, lambda _message: None)
            with wave.open(str(report.with_name("speech.wav")), "rb") as recording:
                if (recording.getnchannels(), recording.getsampwidth(), recording.getframerate()) != (1, 2, 16000):
                    raise ValueError("Expected a mono 16 kHz PCM speech fixture.")
                audio = np.frombuffer(recording.readframes(recording.getnframes()), dtype="<i2").astype(np.float32)
            text = transcribe_windows_audio(audio / 32768.0, language="en")
            results["speech_reply"] = text
            results["speech_answer_matches"] = "blue kite" in text.casefold()
    except Exception:  # noqa: BLE001 - report unexpected failures from the windowed executable.
        results["error"] = traceback.format_exc(limit=12)
    report.write_text(json.dumps(results, indent=2), encoding="utf-8")
    if not all(results.get(key) for key in ("standard_portaudio", "qwen_answer_matches", "speech_answer_matches")):
        raise SystemExit(1)


def inference(output: str) -> None:
    import mlx_whisper  # pyright: ignore[reportMissingImports]
    import numpy as np

    from luma.ai.chat import local_chat_reply
    from luma.ai.mlx_backend import MLXBackend
    from luma.ai.model_catalog import BALANCED
    from luma.models import WHISPER, installed_model
    results = {}
    try:
        path = installed_model(WHISPER)
        result = mlx_whisper.transcribe(np.zeros(16000, dtype=np.float32), path_or_hf_repo=str(path), language="en", verbose=False)
        results["whisper_synthetic_silence"] = {"loaded": True, "text": result["text"]}
    except Exception as error:
        logging.getLogger(__name__).debug("Whisper inference probe failed", exc_info=True)
        results["whisper_error"] = f"{type(error).__name__}: {error}"
    try:
        backend = MLXBackend(BALANCED.config(BALANCED.default_context))
        try:
            reply = local_chat_reply("What is the capital of Germany? Answer with only the city name.", [], backend)
            results["qwen_reply"] = reply
            results["qwen_answer_matches"] = reply.strip(" .\n").casefold() == "berlin"
            calculation = local_chat_reply("Please add thirteen and seven.", [], backend)
            results["calculator_answer_matches"] = calculation == "20"
        finally:
            backend.close()
    except Exception as error:
        logging.getLogger(__name__).debug("Qwen inference probe failed", exc_info=True)
        results["qwen_error"] = f"{type(error).__name__}: {error}"
    try:
        from luma.audio.wake_word import create_keyword_spotter
        spotter = create_keyword_spotter()
        spotter.create_stream()
        results["wake_native_model"] = True
    except Exception as error:
        logging.getLogger(__name__).debug("Wake-word inference probe failed", exc_info=True)
        results["wake_status"] = str(error)
    Path(output).write_text(json.dumps(results, indent=2), encoding="utf-8")
    if any(name.endswith("_error") for name in results) or not all(results.get(key) for key in (
        "qwen_answer_matches", "calculator_answer_matches", "wake_native_model",
    )):
        raise SystemExit(1)
