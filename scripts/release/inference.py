"""Offline inference probe using existing models only."""

import json
import logging
from pathlib import Path


def inference(output: str) -> None:
    import mlx_whisper
    import numpy as np
    from mlx_lm import generate, load

    from luma.models import QWEN, WHISPER, installed_model
    results = {}
    try:
        path = installed_model(WHISPER)
        result = mlx_whisper.transcribe(np.zeros(16000, dtype=np.float32), path_or_hf_repo=str(path), language="en", verbose=False)
        results["whisper_synthetic_silence"] = {"loaded": True, "text": result["text"]}
    except Exception as error:
        logging.getLogger(__name__).debug("Whisper inference probe failed", exc_info=True)
        results["whisper_error"] = f"{type(error).__name__}: {error}"
    try:
        path = installed_model(QWEN)
        loaded = load(str(path), return_config=False)
        model, tokenizer = loaded[0], loaded[1]
        text = generate(model, tokenizer, prompt="Reply OK.", max_tokens=4, verbose=False)
        results["qwen_generation"] = text
        from luma.actions.calculator import calculate
        from luma.ai.config import DEFAULT_AI_CONFIG
        from luma.ai.interpreter import CommandInterpreter
        from luma.ai.mlx_backend import MLXBackend
        backend = MLXBackend(DEFAULT_AI_CONFIG)
        backend.model, backend.tokenizer = model, tokenizer
        command = CommandInterpreter(backend).interpret("Please add thirteen and seven.")
        results["ai_fallback"] = {"intent": command.intent.value, "target": command.target}
        results["ai_calculation"] = calculate(command.target) if command.target else None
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
    if any(name.endswith("_error") for name in results):
        raise SystemExit(1)
