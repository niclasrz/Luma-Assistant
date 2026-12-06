from __future__ import annotations

from collections import deque
from collections.abc import Callable
from functools import cache
from pathlib import Path
from typing import TYPE_CHECKING

from luma.audio.microphone import input_blocks, record_from_stream
from luma.models import WAKE_FILES, wake_directory
from luma.paths import resource_path

if TYPE_CHECKING:
    import numpy as np
    import sherpa_onnx

KEYWORDS_FILE = resource_path("audio", "keywords.txt")


@cache
def _keyword_spotter(model_dir: str) -> sherpa_onnx.KeywordSpotter:
    import sherpa_onnx

    tokens, encoder, decoder, joiner = (str(Path(model_dir) / filename) for filename in WAKE_FILES)
    return sherpa_onnx.KeywordSpotter(
        tokens=tokens,
        encoder=encoder,
        decoder=decoder,
        joiner=joiner,
        keywords_file=str(KEYWORDS_FILE),
        num_threads=1,
        sample_rate=16000,
        max_active_paths=4,
        keywords_score=3.0,
        keywords_threshold=0.10,
        provider="cpu",
    )


def create_keyword_spotter() -> sherpa_onnx.KeywordSpotter:
    """Return the keyword spotter, loading the model once per process.

    Listening restarts after every command, so each session creates a fresh
    stream on the shared spotter instead of loading the model again.
    """
    return _keyword_spotter(str(wake_directory()))


def listen_for_wake_word(
    device_name: str | None = None,
    stop_requested: Callable[[], bool] | None = None,
    capture: Callable[[np.ndarray], None] | None = None,
    detected: Callable[[], None] | None = None,
    cue_guard_blocks: int = 0,
) -> bool:
    """Listen until the wake word is detected or listening is interrupted."""

    spotter = create_keyword_spotter()
    sherpa_stream = spotter.create_stream()

    sample_rate = 16000
    block_duration = 0.1
    block_size = int(sample_rate * block_duration)
    recent = deque(maxlen=3)

    with input_blocks(device_name, sample_rate, block_size, stop_requested) as audio_stream:
        while True:
            if stop_requested is not None and stop_requested():
                raise InterruptedError("Wake word listening interrupted.")

            chunk, _ = audio_stream.read(block_size)
            audio_chunk = chunk.flatten()
            recent.append(audio_chunk)

            sherpa_stream.accept_waveform(sample_rate, audio_chunk)

            while spotter.is_ready(sherpa_stream):
                spotter.decode_stream(sherpa_stream)
                if spotter.get_result(sherpa_stream):
                    if detected is not None:
                        detected()
                    if capture is not None:
                        # An opted-in loudspeaker cue is outside the command recording.
                        for _ in range(cue_guard_blocks):
                            if stop_requested is not None and stop_requested():
                                raise InterruptedError("Wake word listening interrupted.")
                            audio_stream.read(block_size)
                        capture(record_from_stream(
                            audio_stream, block_size, sample_rate,
                            stop_requested=stop_requested, prebuffer=recent,
                        ))
                    return True
