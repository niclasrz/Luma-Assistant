"""CPU-only Windows transcription with explicitly installed local files."""

from functools import lru_cache

import numpy as np

from luma.windows_models import WHISPER, installed_model


@lru_cache(maxsize=1)
def _load_model():
    from faster_whisper import WhisperModel  # pyright: ignore[reportMissingImports]

    return WhisperModel(
        str(installed_model(WHISPER)),
        device="cpu",
        compute_type="int8",
        local_files_only=True,
    )


def transcribe_windows_audio(audio: np.ndarray, language: str | None = None) -> str:
    segments, info = _load_model().transcribe(audio, language=language, beam_size=5)
    if info.language and info.language.casefold() not in {"de", "en"}:
        raise ValueError(f"Unsupported language detected: {info.language.casefold()}")
    text = " ".join(segment.text.strip() for segment in segments).strip()
    if not text:
        raise ValueError("Whisper returned an empty transcript.")
    return text
