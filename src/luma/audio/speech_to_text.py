import sys

import numpy as np

if sys.platform != "win32":
    import mlx_whisper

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

    result = mlx_whisper.transcribe(
        audio,
        path_or_hf_repo=str(installed_model(MODEL)),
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
