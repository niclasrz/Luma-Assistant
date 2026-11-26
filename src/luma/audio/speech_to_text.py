from __future__ import annotations

import sys
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    import numpy as np

from luma.models import WHISPER, installed_model

MODEL = WHISPER
TRANSCRIPTION_LANGUAGE_KEY = "speech/input_language"

ALLOWED_LANGUAGES = {
    "en",
    "de",
}


class InvalidTranscriptError(ValueError):
    """Whisper did not return usable text in a supported language."""


def transcribe_audio(
    audio: np.ndarray,
    language: str | None = None,
) -> str:
    """Transcribe English or German speech locally."""

    if language is not None:
        language = language.lower()

        if language not in ALLOWED_LANGUAGES:
            raise ValueError(
                f"Unsupported language requested: {language}"
            )

    if sys.platform == "win32":
        from luma.audio.windows_stt import transcribe_windows_audio
        return transcribe_windows_audio(audio, language)
    if sys.platform != "darwin":
        raise RuntimeError("Local speech transcription is unavailable on this platform.")

    model_path = installed_model(MODEL)
    import mlx_whisper  # pyright: ignore[reportMissingImports]
    result = mlx_whisper.transcribe(
        audio,
        path_or_hf_repo=str(model_path),
        verbose=False,
        language=language,
    )

    detected_language = result.get("language")

    if (
        isinstance(detected_language, str)
        and detected_language.lower() not in ALLOWED_LANGUAGES
    ):
        raise InvalidTranscriptError(
            f"Unsupported language detected: {detected_language.lower()}"
        )

    text = result.get("text")

    if not isinstance(text, str):
        raise InvalidTranscriptError(
            "Whisper returned an invalid transcript."
        )

    text = text.strip()

    if not text:
        raise InvalidTranscriptError(
            "Whisper returned an empty transcript."
        )

    return text
