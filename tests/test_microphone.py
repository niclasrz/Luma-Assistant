from itertools import count
from threading import Event, Timer
from time import monotonic
from types import SimpleNamespace

import numpy as np
import pytest
import sounddevice

from luma.audio import microphone, wake_word


class CallbackStream:
    """Deliver fixed levels through the stream callback, as PortAudio does."""

    def __init__(self, levels):
        self.levels = list(levels)
        self.options = {}
        self.opened = 0
        self.started = self.aborted = self.closed = False

    def open(self, **options):
        self.options = options
        self.opened += 1
        return self

    def start(self):
        self.started = True
        size = self.options["blocksize"]
        for level in self.levels:
            self.options["callback"](np.full((size, 1), level, dtype=np.float32), size, None, None)

    def abort(self, ignore_errors=True):
        self.aborted = True

    def close(self, ignore_errors=True):
        self.closed = True


class AudioStream:
    def __init__(self, levels):
        self.levels = iter(levels)
        self.reads = 0
        self.closed = False

    def __enter__(self):
        return self

    def __exit__(self, *_):
        self.closed = True

    def read(self, size):
        self.reads += 1
        return np.full((size, 1), next(self.levels, 0), dtype=np.float32), False


def test_quiet_speech_with_onset_and_natural_pause():
    # The former fixed 0.012 onset threshold rejected every block of this utterance.
    levels = [0.001] * 8 + [0.003, 0.004] + [0.008] * 8 + [0.001] * 26 + [0.009] * 8
    assert max(levels) < 0.012
    result = microphone.record_from_stream(AudioStream(levels), 800, 16000)
    blocks = result.reshape(-1, 800)[:, 0]
    assert np.any(np.isclose(blocks, 0.003))
    assert np.count_nonzero(np.isclose(blocks, 0.009)) == 8


def test_isolated_transient_does_not_start_recording():
    stream = AudioStream([0.002] * 4 + [0.06] + [0.002] * 20)
    with pytest.raises(TimeoutError):
        microphone.record_from_stream(stream, 800, 16000, max_duration=1)
    assert stream.reads == 20


def test_cancellation_releases_selected_microphone(monkeypatch):
    stream = CallbackStream([0.03] * 8)
    monkeypatch.setattr(sounddevice, "InputStream", stream.open)
    with pytest.raises(InterruptedError):
        microphone.record_audio("USB Mic", stop_requested=lambda: stream.started)
    assert stream.aborted and stream.closed
    assert stream.options["device"] == "USB Mic"


def test_hold_records_across_a_pause_and_submits_audio_on_release(monkeypatch):
    stream = CallbackStream([0.025] * 8 + [0.001] * 36 + [0.035] * 9)
    monkeypatch.setattr(sounddevice, "InputStream", stream.open)
    checks = count(1)
    # One check before opening the stream, then one before each of the 53 reads.
    result = microphone.record_audio(finish_requested=lambda: next(checks) > 54)
    assert stream.closed
    assert result.size == 53 * 800
    assert np.isclose(result[0], 0.025)
    assert np.isclose(result[-1], 0.035)


def test_hold_release_before_recording_never_opens_the_microphone(monkeypatch):
    def unexpected(**kwargs):
        pytest.fail("The button was released before opening the microphone")

    monkeypatch.setattr(sounddevice, "InputStream", unexpected)
    with pytest.raises(TimeoutError, match="No speech"):
        microphone.record_audio(finish_requested=lambda: True)


def test_wake_capture_keeps_one_stream_and_preserves_audio_before_detection(monkeypatch):
    stream = CallbackStream([0.025, 0.026, 0.028] + [0.035] * 5 + [0.0] * 20)
    monkeypatch.setattr(sounddevice, "InputStream", stream.open)
    accepted = []
    spotter = SimpleNamespace(
        create_stream=lambda: SimpleNamespace(accept_waveform=lambda *args: accepted.append(args)),
        is_ready=lambda _: len(accepted) == 3,
        decode_stream=lambda _: None,
        get_result=lambda _: "LUMA" if len(accepted) == 3 else "",
    )
    monkeypatch.setattr(wake_word, "create_keyword_spotter", lambda: spotter)
    captures = []
    assert wake_word.listen_for_wake_word(capture=captures.append)
    assert stream.opened == 1 and stream.closed
    assert np.isclose(captures[0][0], 0.025)
    assert np.any(np.isclose(captures[0], 0.035))


def test_silent_device_raises_instead_of_blocking(monkeypatch):
    stream = CallbackStream([])
    monkeypatch.setattr(sounddevice, "InputStream", stream.open)
    monkeypatch.setattr(microphone, "START_TIMEOUT", 0.2)
    started = monotonic()
    with pytest.raises(microphone.MicrophoneStalled):
        microphone.record_audio()
    assert monotonic() - started < 2
    assert stream.aborted and stream.closed


def test_device_that_stops_mid_recording_raises(monkeypatch):
    stream = CallbackStream([0.03] * 6)
    monkeypatch.setattr(sounddevice, "InputStream", stream.open)
    monkeypatch.setattr(microphone, "STALL_TIMEOUT", 0.2)
    with pytest.raises(microphone.MicrophoneStalled):
        microphone.record_audio()
    assert stream.closed


def test_cancellation_is_observed_while_waiting_for_audio(monkeypatch):
    stream = CallbackStream([])
    monkeypatch.setattr(sounddevice, "InputStream", stream.open)
    cancel = Event()
    Timer(0.1, cancel.set).start()
    started = monotonic()
    with pytest.raises(InterruptedError):
        microphone.record_audio(stop_requested=cancel.is_set)
    assert monotonic() - started < 1
    assert stream.closed


def test_stalled_device_list_is_reloaded_before_the_next_stream(monkeypatch):
    reloads = []
    monkeypatch.setattr(sounddevice, "_terminate", lambda: reloads.append("terminate"))
    monkeypatch.setattr(sounddevice, "_initialize", lambda: reloads.append("initialize"))
    monkeypatch.setattr(microphone, "START_TIMEOUT", 0.1)
    monkeypatch.setattr(microphone, "_devices_stale", False)
    monkeypatch.setattr(sounddevice, "InputStream", CallbackStream([]).open)
    with pytest.raises(microphone.MicrophoneStalled):
        microphone.record_audio()
    assert reloads == []
    stream = CallbackStream([0.03] * 20 + [0.0] * 40)
    monkeypatch.setattr(sounddevice, "InputStream", stream.open)
    assert microphone.record_audio().size
    assert reloads == ["terminate", "initialize"]


def test_unavailable_device_is_released_and_marks_the_list_stale(monkeypatch):
    def missing(**_options):
        raise ValueError("No input device matching 'Headset'")

    monkeypatch.setattr(microphone, "_devices_stale", False)
    monkeypatch.setattr(sounddevice, "InputStream", missing)
    with pytest.raises(ValueError, match="Headset"):
        microphone.record_audio("Headset")
    assert microphone._devices_stale and microphone._open_streams == 0


def test_reader_keeps_the_newest_audio_when_the_consumer_falls_behind(monkeypatch):
    monkeypatch.setattr(microphone, "_QUEUE_BLOCKS", 2)
    reader = microphone.BlockReader()
    for level in (0.1, 0.2, 0.3):
        reader.receive(np.full((4, 1), level, dtype=np.float32), 4, None, None)
    assert np.isclose(reader.read(4)[0][0, 0], 0.2)
    assert np.isclose(reader.read(4)[0][0, 0], 0.3)
