"""Bounded microphone capture.

PortAudio's blocking reads wait without a timeout. When an input device stops
delivering audio, for example after sleep or a Bluetooth disconnect, a blocking
read never returns and its worker can no longer observe cancellation. Callback
streams hand blocks to a queue instead, and every wait here has a deadline.
"""

import logging
import queue
import threading
import time
from collections import deque
from collections.abc import Callable, Iterable, Iterator
from contextlib import contextmanager

import numpy as np

# macOS can take a few seconds to activate a Bluetooth microphone.
START_TIMEOUT = 8.0
STALL_TIMEOUT = 3.0
_QUEUE_BLOCKS = 256

_streams = threading.Lock()
_open_streams = 0
_devices_stale = False


class MicrophoneStalled(OSError):
    """The input device stopped delivering audio."""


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


class BlockReader:
    """Pass callback blocks to one reader without waiting indefinitely."""

    def __init__(self, stop_requested: Callable[[], bool] | None = None) -> None:
        self._blocks: queue.Queue[np.ndarray] = queue.Queue(maxsize=_QUEUE_BLOCKS)
        self._stop_requested = stop_requested
        self._timeout = START_TIMEOUT
        self._stall_timeout = STALL_TIMEOUT

    def receive(self, indata: np.ndarray, _frames: int, _time: object, _status: object) -> None:
        # Runs on the audio thread, which must never block.
        block = indata.copy()
        while True:
            try:
                self._blocks.put_nowait(block)
                return
            except queue.Full:
                try:
                    self._blocks.get_nowait()  # Keep the newest audio when the reader falls behind.
                except queue.Empty:
                    pass

    def read(self, _frames: int) -> tuple[np.ndarray, bool]:
        deadline = time.monotonic() + self._timeout
        while True:
            if self._stop_requested is not None and self._stop_requested():
                raise InterruptedError("Audio recording interrupted.")
            try:
                block = self._blocks.get(timeout=0.05)
            except queue.Empty:
                if time.monotonic() >= deadline:
                    raise MicrophoneStalled(
                        "The microphone stopped sending audio. Check the input device and try again."
                    ) from None
                continue
            self._timeout = self._stall_timeout
            return block, False


def _mark_devices_stale() -> None:
    global _devices_stale
    with _streams:
        _devices_stale = True


def _refresh_devices(sd) -> None:
    """Reload PortAudio's device list, which it otherwise keeps from startup."""
    global _devices_stale
    if not _devices_stale or _open_streams:
        return
    _devices_stale = False
    terminate, initialize = getattr(sd, "_terminate", None), getattr(sd, "_initialize", None)
    if not callable(terminate) or not callable(initialize):
        return
    try:
        terminate()
        initialize()
    except Exception:  # The next stream reports an unusable audio system.
        logging.getLogger(__name__).debug("Could not reload audio devices", exc_info=True)


@contextmanager
def input_blocks(
    device_name: str | None, sample_rate: int, block_size: int,
    stop_requested: Callable[[], bool] | None = None,
) -> Iterator[BlockReader]:
    """Open one mono input stream and always release it."""
    global _open_streams
    import sounddevice as sd

    reader = BlockReader(stop_requested)
    with _streams:
        _refresh_devices(sd)
        _open_streams += 1
    stream = None
    try:
        try:
            stream = sd.InputStream(
                device=device_name or None, samplerate=sample_rate, channels=1, dtype="float32",
                blocksize=block_size, callback=reader.receive,
            )
            stream.start()
        except Exception:
            _mark_devices_stale()
            raise
        try:
            yield reader
        except MicrophoneStalled:
            _mark_devices_stale()
            raise
    finally:
        if stream is not None:
            # Abort discards pending audio instead of waiting for it to drain.
            stream.abort(ignore_errors=True)
            stream.close(ignore_errors=True)
        with _streams:
            _open_streams -= 1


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

    with input_blocks(device_name, sample_rate, block_size, stop_requested) as stream:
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
