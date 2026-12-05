from __future__ import annotations

import json
from dataclasses import replace
from socket import AF_INET, SOCK_STREAM, socket
from time import monotonic
from typing import TYPE_CHECKING
from urllib.error import HTTPError
from urllib.request import Request, urlopen

import pytest
from PySide6.QtCore import QObject, QSettings
from PySide6.QtTest import QTest

from luma.core.presentation import ResultCard
from luma.gui.now_playing import (
    BROWSER,
    MEDIA,
    TOKEN,
    NowPlaying,
    enabled,
    pairing_code,
)
from luma.gui.status_pill import Status, StatusPill
from luma.playback import (
    EXPAND,
    NEXT,
    PAUSE,
    PLAY,
    Playback,
    Sessions,
    browser,
    caption,
    seconds,
    time_label,
)
from luma.playback.browser import parse_update
from luma.playback.windows import source_name

if TYPE_CHECKING:
    from collections.abc import Callable

    from luma.gui.status_pill import Indication

SONG = Playback("spotify", "Spotify", "Short title", "Artist", True, 6, 120, (PAUSE, NEXT), seek=True)


def test_sessions_choose_relevant_playing_item_then_expire_pause():
    video = replace(SONG, key="browser", title="Video", source="YouTube")
    state = Sessions()

    def selected(at: float) -> str | None:
        media = state.choose(10, at)
        return media.key if media is not None else None

    state.accept(SONG, 0)
    state.accept(video, 1)
    assert selected(1) == "browser"
    state.accept(SONG, 2)
    assert selected(2) == "browser"
    state.touch("spotify", 3)
    assert selected(3) == "spotify"
    state.accept(replace(SONG, playing=False), 4)
    assert selected(4) == "browser"
    state.forget("browser")
    assert selected(9) == "spotify"
    state.accept(replace(SONG, playing=False), 12)
    assert state.choose(10, 14) is None
    assert state.choose(10, 26) is None


def test_media_fields_and_time_indicators_remain_bounded():
    assert caption("Abc\n\t" + "x" * 800) == "Abc " + "x" * 176
    assert seconds(float("inf")) is None
    assert seconds(float("nan")) is None
    assert seconds(False) is None
    assert time_label(65) == "1:05" and time_label(3735) == "1:02:15"
    assert SONG.timing == "0:06 / 2:00"
    assert replace(SONG, duration=None).progress is None
    assert source_name(r"C:\Program Files\BraveSoftware\Brave-Browser\Application\brave.exe") == "Brave"
    assert source_name("SpotifyAB.SpotifyMusic_abc!Spotify") == "Spotify"
    assert not source_name("private-unknown.exe")


class Renderer:
    def __init__(self):
        self.now: Indication | None = None
        self.on_action: Callable[[str], None] | None = None
        self.on_seek: Callable[[float], None] | None = None

    @property
    def visible(self) -> Indication:
        assert self.now is not None
        return self.now

    def present(self, indication: Indication) -> bool:
        self.now = indication
        return True

    def hide(self):
        self.now = None

    def close(self):
        self.hide()


def test_media_yields_to_tasks_and_approval_then_returns(app):
    renderer = Renderer()
    pill = StatusPill(renderer)
    emitted = []
    pill.playback_action.connect(lambda *args: emitted.append(args))
    pill.playback(SONG)
    assert renderer.visible.title == "Playing" and renderer.visible.actions == (EXPAND,)
    assert renderer.on_action is not None and renderer.on_seek is not None
    renderer.on_action(EXPAND)
    assert renderer.visible.expanded and renderer.visible.title == SONG.title
    renderer.on_action(PAUSE)
    renderer.on_seek(.5)
    assert emitted == [(SONG.key, PAUSE, None), (SONG.key, "Seek", .5)]
    pill.begin("voice", Status.LISTENING)
    pill.playback(replace(SONG, title="Next song"))
    assert renderer.visible.status is Status.LISTENING
    assert pill.ask("approval", ResultCard("Review action", ("Keep this visible",)), ("Approve", "Cancel"))
    pill.playback(replace(SONG, title="New song"))
    assert renderer.visible.actions == ("Approve", "Cancel")
    pill.finish("approval")
    pill.finish("voice", Status.RESULT, value="40")
    assert renderer.visible.title == "Result · 40"
    pill._expire()
    assert renderer.visible.title == "New song" and renderer.visible.expanded
    pill.set_prefs(tasks=False, controls=False)
    media = renderer.visible.playback
    assert media is not None and not media.actions and not media.seek
    pill.begin("voice", Status.LISTENING)
    assert renderer.visible.status is Status.PLAYBACK
    pill.close()
    assert renderer.now is None


def test_loopback_pairing_state_persists_and_stops_when_disabled(app, tmp_path, monkeypatch):
    with socket(AF_INET, SOCK_STREAM) as reserved:
        reserved.bind(("127.0.0.1", 0))
        port = reserved.getsockname()[1]
    monkeypatch.setattr(browser, "PORT", port)
    settings = QSettings(str(tmp_path / "playback.ini"), QSettings.Format.IniFormat)
    assert enabled(settings, MEDIA) and not enabled(settings, BROWSER, False)
    settings.setValue(BROWSER, True)
    code = pairing_code(settings)
    reopened = QSettings(str(tmp_path / "playback.ini"), QSettings.Format.IniFormat)
    assert reopened.value(TOKEN) == code and reopened.value(BROWSER, False, type=bool)
    owner = QObject()
    now_playing = NowPlaying(settings, "cocoa", owner)
    items = []
    now_playing.changed.connect(items.append)
    now_playing.configure()
    worker = now_playing._browser
    assert worker is not None
    body = {"session": "session:invalid", "source": "youtube", "title": "Test track", "playing": True}
    assert parse_update(body) is None
    body["session"] = "isolated-tab-19042"

    def post(token):
        req = Request(f"http://127.0.0.1:{port}/playback", data=json.dumps(body).encode(),
                      headers={"Authorization": f"Bearer {token}", "Content-Type": "application/json"})
        with urlopen(req, timeout=1) as response:
            return json.load(response)

    deadline = monotonic() + 3
    try:
        while monotonic() < deadline:
            try:
                with pytest.raises(HTTPError, match="403"):
                    post("invalid")
                break
            except OSError:
                QTest.qWait(30)
        assert post(code) == {"connected": True}
        QTest.qWait(60)
        assert items[-1].title == "Test track"
        now_playing.send(items[-1].key, PAUSE, None)
        assert post(code)["command"] == PAUSE
        body["playing"] = False
        QTest.qWait(40)
        assert post(code) == {"connected": True}
        QTest.qWait(60)
        assert items[-1].actions == (PLAY,)
        now_playing.suspend(True)
        assert now_playing._browser is None and not now_playing._tick.isActive()
        assert worker.wait(1500)
        QTest.qWait(50)
        now_playing.suspend(False)
        assert now_playing._browser is not None and now_playing._browser is not worker
        settings.setValue(MEDIA, False)
        now_playing.configure()
        assert now_playing._browser is None and not now_playing._tick.isActive()
    finally:
        now_playing.close()
        for thread in tuple(now_playing._retiring):
            thread.wait(1500)
        QTest.qWait(30)
