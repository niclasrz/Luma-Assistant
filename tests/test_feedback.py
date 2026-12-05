from array import array
from enum import Enum
from pathlib import Path
from types import SimpleNamespace
from wave import open as read_wave

from PySide6.QtCore import QSettings, QUrl
from PySide6.QtTest import QSignalSpy

from luma.gui import feedback
from luma.gui.feedback import Cue, InteractionFeedback, write_tone


class Player:
    class Status(Enum):
        Null = 0
        Loading = 1
        Ready = 2
        Error = 3

    def __init__(self):
        self.state = self.Status.Null
        self.url = QUrl()
        self.playing = False
        self.volume = 0.0
        self.plays = 0

    def source(self):
        return self.url

    def setSource(self, source):
        self.url = source
        self.state = self.Status.Loading

    def status(self):
        return self.state

    def setVolume(self, volume):
        self.volume = volume

    def play(self):
        self.playing = True
        self.plays += 1

    def isPlaying(self):
        return self.playing

    def stop(self):
        self.playing = False

    def deleteLater(self):
        pass


def test_original_tones_are_short_distinct_and_fade_out(tmp_path):
    contents = set()
    for cue in Cue:
        path = tmp_path / f"{cue.value}.wav"
        write_tone(path, cue)
        with read_wave(str(path), "rb") as clip:
            assert (clip.getnchannels(), clip.getsampwidth(), clip.getframerate()) == (1, 2, 24_000)
            frames = clip.getnframes()
            assert 0.04 <= frames / clip.getframerate() <= 0.25
            data = clip.readframes(frames)
        samples = array("h", data)
        assert samples[0] == samples[-1] == 0
        assert 500 < max(abs(sample) for sample in samples) <= 3600
        contents.add(data)
    assert len(contents) == len(Cue)


def test_feedback_deduplicates_and_skips_capture_and_quiet_mode(app, tmp_path, monkeypatch):
    settings = QSettings(str(tmp_path / "audio.ini"), QSettings.Format.IniFormat)
    controller = InteractionFeedback(settings)
    player, clock = Player(), SimpleNamespace(now=1.0)
    monkeypatch.setattr(controller, "_create_player", lambda: player)
    monkeypatch.setattr(feedback, "time", SimpleNamespace(monotonic=lambda: clock.now))

    assert not controller.play(Cue.WAKE)
    settings.setValue("feedback/mic_cues", True)
    controller.capture_active(True)
    assert controller.play(Cue.WAKE)
    assert not controller.play(Cue.LISTENING)
    assert not controller.play(Cue.TASK)
    player.state = player.Status.Ready
    controller._play_pending()
    assert player.plays == 1 and player.volume == 0.25
    controller.capture_active(False)
    controller.stop()
    clock.now += 1
    assert not player.isPlaying()
    assert controller.play(Cue.RESPONSE)
    settings.setValue("feedback/quiet", True)
    controller.settings_changed()
    player.state = player.Status.Ready
    controller._play_pending()
    assert player.plays == 1 and not controller.play(Cue.TASK)


def test_feedback_shutdown_releases_its_temporary_audio(app, tmp_path, monkeypatch):
    settings = QSettings(str(tmp_path / "audio.ini"), QSettings.Format.IniFormat)
    controller = InteractionFeedback(settings)
    player = Player()
    monkeypatch.setattr(controller, "_create_player", lambda: player)
    finished = QSignalSpy(controller.shutdown_finished)

    controller.begin_shutdown()
    wave_path = Path(player.source().toLocalFile())
    assert controller.shutting_down and wave_path.is_file()
    assert finished.wait(1000)
    assert not controller.shutting_down and not wave_path.exists()
    assert player.source().isEmpty()


def test_good_news_rises_and_errors_fall():
    for cue in (Cue.RESPONSE, Cue.TASK, Cue.STARTUP):
        pitches = [pitch for pitch, _, _ in feedback._NOTES[cue]]
        assert pitches == sorted(pitches) and len(set(pitches)) == len(pitches), cue
    errors = [pitch for pitch, _, _ in feedback._NOTES[Cue.ERROR]]
    assert errors == sorted(errors, reverse=True)


def test_each_event_has_its_own_haptic_rhythm(app, tmp_path, monkeypatch):
    settings = QSettings(str(tmp_path / "haptics.ini"), QSettings.Format.IniFormat)
    controller = InteractionFeedback(settings)
    performed: list[str] = []
    clock = SimpleNamespace(now=10.0)
    monkeypatch.setattr(feedback.QGuiApplication, "platformName", staticmethod(lambda: "cocoa"))
    monkeypatch.setattr(feedback, "time", SimpleNamespace(monotonic=lambda: clock.now))
    monkeypatch.setattr(controller, "_perform", performed.append)
    monkeypatch.setattr(feedback.QTimer, "singleShot", lambda delay, owner, call: call())

    rhythms = {}
    for cue in Cue:
        performed.clear()
        clock.now += 1
        assert controller.haptic(cue)
        rhythms[cue] = (tuple(performed), tuple(delay for _, delay in feedback._HAPTICS[cue]))
    assert len(set(rhythms.values())) == len(Cue)
    # Haptics are on by default, stay on in Quiet mode, and never repeat within a moment.
    settings.setValue("feedback/quiet", True)
    clock.now += 1
    assert controller.haptic(Cue.RESPONSE) and not controller.haptic(Cue.RESPONSE)
    settings.setValue("feedback/haptics", False)
    clock.now += 1
    assert not controller.haptic(Cue.RESPONSE)


def test_haptics_need_a_mac(app, tmp_path, monkeypatch):
    controller = InteractionFeedback(QSettings(str(tmp_path / "haptics.ini"), QSettings.Format.IniFormat))
    monkeypatch.setattr(feedback.QGuiApplication, "platformName", staticmethod(lambda: "windows"))
    assert not controller.haptic(Cue.TASK)
