import time
from collections import deque
from collections.abc import Callable, Iterable

import numpy as np


def get_input_devices() -> list[str]:
    """Return the names of available audio input devices."""
    import sounddevice as sd

    devices = sd.query_devices()
    input_devices: list[str] = []

    for device in devices:
        if device["max_input_channels"] > 0:
            name = str(device["name"])

            if name not in input_devices:
                input_devices.append(name)

    return input_devices


def record_audio(
    device_name: str | None = None,
    sample_rate: int = 16000,
    silence_duration: float = 1.7,
    max_duration: float = 15.0,
    volume_threshold: float = 0.012,
    speech_start_duration: float = 0.2,
    stop_requested: Callable[[], bool] | None = None,
    *,
    finish_requested: Callable[[], bool] | None = None,
) -> np.ndarray:
    """Record one bounded utterance from the selected microphone."""
    block_size = max(1, round(sample_rate * 0.05))
    if stop_requested and stop_requested():
        raise InterruptedError("Audio recording interrupted.")
    if finish_requested and finish_requested():
        raise TimeoutError("No speech detected.")
    import sounddevice as sd

    with sd.InputStream(
        device=device_name or None, samplerate=sample_rate,
        channels=1, dtype="float32", blocksize=block_size,
    ) as stream:
        return record_from_stream(
            stream, block_size, sample_rate, silence_duration, max_duration,
            volume_threshold, speech_start_duration, stop_requested, finish_requested=finish_requested,
        )


def record_from_stream(
    stream, block_size: int, sample_rate: int, silence_duration: float = 1.7,
    max_duration: float = 15.0, volume_threshold: float = 0.012,
    speech_start_duration: float = 0.2,
    stop_requested: Callable[[], bool] | None = None,
    prebuffer: Iterable[np.ndarray] = (),
    *,
    finish_requested: Callable[[], bool] | None = None,
) -> np.ndarray:
    """Preserve speech onset and keep the same stream after wake detection."""
    duration = block_size / sample_rate
    prefix = tuple(prebuffer)
    lead = deque(prefix, maxlen=len(prefix) + max(1, round(0.45 / duration)))
    chunks = []
    speech_blocks = 0
    silence_blocks = 0
    noise = volume_threshold / 6
    deadline = time.monotonic() + max_duration
    required = max(1, round(speech_start_duration / duration))
    quiet_limit = max(1, round(silence_duration / duration))

    for _ in range(max(1, round(max_duration / duration))):
        if stop_requested and stop_requested():
            raise InterruptedError("Audio recording interrupted.")
        if (finish_requested and finish_requested()) or time.monotonic() >= deadline:
            break
        chunk, _ = stream.read(block_size)
        if stop_requested and stop_requested():
            raise InterruptedError("Audio recording interrupted.")
        audio = chunk.reshape(-1).copy()
        rms = float(np.sqrt(np.mean(audio ** 2)))
        threshold = max(volume_threshold * 0.45, min(volume_threshold * 2, noise * 3))

        if chunks:
            chunks.append(audio)
            silence_blocks = 0 if rms >= threshold * 0.75 else silence_blocks + 1
            if finish_requested is None and silence_blocks >= quiet_limit:
                break
        else:
            lead.append(audio)
            if rms >= threshold:
                speech_blocks += 1
                if speech_blocks >= required:
                    chunks.extend(lead)
            else:
                speech_blocks = 0
                noise = 0.9 * noise + 0.1 * rms

    if not chunks:
        raise TimeoutError("No speech detected.")
    return np.concatenate(chunks)
