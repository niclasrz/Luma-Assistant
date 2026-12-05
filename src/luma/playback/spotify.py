"""Spotify desktop playback on macOS through its installed AppleScript dictionary."""

from importlib import import_module
from typing import Any

from luma.playback import NEXT, PAUSE, PLAY, PREVIOUS, Playback, caption, seconds

BUNDLE_ID = "com.spotify.client"
KEY = "spotify:mac"
_COMMANDS = {PLAY: "play", PAUSE: "pause", PREVIOUS: "previous track", NEXT: "next track"}


class Spotify:
    def __init__(self) -> None:
        self._appkit = import_module("AppKit")
        self._foundation = import_module("Foundation")
        self._objc = import_module("objc")
        self._scripts: dict[tuple[str, int], Any] = {}
        self._authorized = False
        self.denied = False

    def _running(self) -> bool:
        return bool(self._appkit.NSRunningApplication.runningApplicationsWithBundleIdentifier_(BUNDLE_ID))

    def _send(self, code: str):
        with self._objc.autorelease_pool():
            # The first request can show the system consent sheet. Keep normal polling bounded.
            timeout = 2 if self._authorized else 5
            key = code, timeout
            script = self._scripts.get(key)
            if script is None:
                source = f'if application id "{BUNDLE_ID}" is not running then return {{}}\nwith timeout of {timeout} seconds\ntell application id "{BUNDLE_ID}"\n{code}\nend tell\nend timeout'
                script = self._foundation.NSAppleScript.alloc().initWithSource_(source)
                if script is None:
                    return None
                self._scripts[key] = script
            result, error = script.executeAndReturnError_(None)
            if error is not None:
                self.denied = int(error.get("NSAppleScriptErrorNumber", 0)) == -1743
                return None
            if result is None:
                return None
            self._authorized = True
            return tuple(result.descriptorAtIndex_(i).stringValue() for i in range(1, result.numberOfItems() + 1))

    def read(self) -> Playback | None:
        if self.denied or not self._running():
            return None
        values = self._send(
            'set stateName to player state as text\n'
            'if stateName is not "playing" and stateName is not "paused" then return {}\n'
            'set song to current track\n'
            'return {stateName, name of song as text, artist of song as text, '
            'player position as text, duration of song as text}'
        )
        if not values or len(values) != 5:
            return None
        state, title, artist, position, duration = values
        try:
            position, duration = float(str(position).replace(",", ".")), float(str(duration).replace(",", "."))
            # Spotify returns milliseconds in current builds despite the dictionary's description.
            duration = duration / 1000 if duration >= 10_000 else duration
        except ValueError:
            position = duration = None
        return Playback(KEY, "Spotify", caption(title), caption(artist), state == "playing",
                        seconds(position), seconds(duration), (PAUSE if state == "playing" else PLAY, PREVIOUS, NEXT),
                        seek=seconds(duration) is not None) if caption(title) else None

    def send(self, action: str, fraction: float | None = None) -> None:
        if not self._running() or self.denied:
            return
        if action in _COMMANDS:
            self._send(_COMMANDS[action])
        elif action == "Seek" and fraction is not None:
            reading = self.read()
            if reading is not None and reading.duration:
                self._send(f"set player position to {min(1., max(0., fraction)) * reading.duration:.3f}")
