from types import SimpleNamespace

import numpy as np
import pytest
import sounddevice

from luma.audio import microphone, wake_word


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
    stream = AudioStream([0.03] * 8)
    options = []
    def open_stream(**kwargs):
        options.append(kwargs)
        return stream
    monkeypatch.setattr(sounddevice, "InputStream", open_stream)
    with pytest.raises(InterruptedError):
        microphone.record_audio("USB Mic", stop_requested=lambda: stream.reads >= 2)
    assert stream.closed
    assert options[0]["device"] == "USB Mic"


def test_hold_records_across_a_pause_and_submits_audio_on_release(monkeypatch):
    stream = AudioStream([0.025] * 8 + [0.001] * 36 + [0.035] * 9)
    monkeypatch.setattr(sounddevice, "InputStream", lambda **kwargs: stream)
    result = microphone.record_audio(finish_requested=lambda: stream.reads >= 53)
    assert stream.closed and stream.reads == 53
    assert np.isclose(result[0], 0.025)
    assert np.isclose(result[-1], 0.035)


def test_hold_release_before_recording_never_opens_the_microphone(monkeypatch):
    def unexpected(**kwargs):
        pytest.fail("The button was released before opening the microphone")

    monkeypatch.setattr(sounddevice, "InputStream", unexpected)
    with pytest.raises(TimeoutError, match="No speech"):
        microphone.record_audio(finish_requested=lambda: True)


def test_wake_capture_keeps_one_stream_and_preserves_audio_before_detection(monkeypatch):
    stream = AudioStream([0.025, 0.026, 0.028] + [0.035] * 5)
    opens = []
    monkeypatch.setattr(sounddevice, "InputStream", lambda **kw: (opens.append(kw), stream)[1])
    spotter = SimpleNamespace(
        create_stream=lambda: SimpleNamespace(accept_waveform=lambda *args: None),
        is_ready=lambda _: stream.reads == 3,
        decode_stream=lambda _: None,
        get_result=lambda _: "LUMA" if stream.reads == 3 else "",
    )
    monkeypatch.setattr(wake_word, "create_keyword_spotter", lambda: spotter)
    captures = []
    assert wake_word.listen_for_wake_word(capture=captures.append)
    assert len(opens) == 1 and stream.closed
    assert np.isclose(captures[0][0], 0.025)
    assert np.any(np.isclose(captures[0], 0.035))
