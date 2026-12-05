"""Offline inference probe using existing models only."""

import json
import logging
from pathlib import Path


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
