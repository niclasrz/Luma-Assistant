"""Windows system media sessions exposed by the public GSMTC API."""

import asyncio
from collections.abc import Callable
from datetime import UTC, datetime
from importlib import import_module
from io import BytesIO
from pathlib import PureWindowsPath
from typing import Any

from PIL import Image

from luma.playback import (
    MAX_ARTWORK,
    NEXT,
    PAUSE,
    PLAY,
    PREVIOUS,
    Playback,
    caption,
    seconds,
)

_APPS = {
    "spotify": "Spotify", "brave": "Brave", "chrome": "Chrome", "msedge": "Edge", "firefox": "Firefox",
}


def source_name(app_id: str) -> str:
    executable = PureWindowsPath(app_id).stem.casefold()
    if app_id.casefold().startswith("spotifyab.spotifymusic_"):
        return "Spotify"
    return _APPS.get(executable, "")


async def _bounded(operation):
    return await asyncio.wait_for(operation, timeout=1.5)


class WindowsMedia:
    def __init__(self, wake):
        self._control = import_module("winrt.windows.media.control")
        self._streams = import_module("winrt.windows.storage.streams")
        self._manager = None
        self._listeners: list[tuple[Callable[[Any], None], Any]] = []
        self._sessions: dict[str, Any] = {}
        self._artwork: dict[str, tuple[tuple[str, str, str], bytes]] = {}
        self._wake = wake

    def _changed(self, *_args) -> None:
        self._wake()

    def _listen(self, source, event: str) -> None:
        token = getattr(source, f"add_{event}")(self._changed)
        self._listeners.append((getattr(source, f"remove_{event}"), token))

    def close(self) -> None:
        for remove, token in reversed(self._listeners):
            try:
                remove(token)
            except (OSError, RuntimeError):
                continue
        self._listeners.clear()
        self._artwork.clear()

    async def read(self) -> tuple[Playback, ...]:
        if self._manager is None:
            self._manager = await _bounded(self._control.GlobalSystemMediaTransportControlsSessionManager.request_async())
            self._listen(self._manager, "sessions_changed")
            self._listen(self._manager, "current_session_changed")
        manager = self._manager
        current = manager.get_current_session()
        current_id = current.source_app_user_model_id if current is not None else ""
        entries = {}
        for session in manager.get_sessions():
            app_id = session.source_app_user_model_id
            if source_name(app_id):
                # A browser normally exports one session. Avoid ambiguous controls if two share an app ID.
                entries.setdefault("windows:" + app_id, []).append(session)
        chosen = {key: values[0] for key, values in entries.items() if len(values) == 1}
        if set(chosen) != set(self._sessions) or any(chosen[key] != self._sessions[key] for key in self._sessions):
            for remove, token in self._listeners[2:]:
                try:
                    remove(token)
                except (OSError, RuntimeError):
                    continue
            del self._listeners[2:]
            self._sessions = chosen
            self._artwork = {key: item for key, item in self._artwork.items() if key in chosen}
            for session in chosen.values():
                self._listen(session, "media_properties_changed")
                self._listen(session, "playback_info_changed")
        readings = await asyncio.gather(
            *(self._snapshot(key, session, current_id) for key, session in self._sessions.items()),
            return_exceptions=True,
        )
        return tuple(value for value in readings if isinstance(value, Playback))

    async def _snapshot(self, key, session, current_id) -> Playback | None:
        info = session.get_playback_info()
        states = self._control.GlobalSystemMediaTransportControlsSessionPlaybackStatus
        if info is None or info.playback_status not in (states.PLAYING, states.PAUSED):
            self._artwork.pop(key, None)
            return None
        playing = info.playback_status == states.PLAYING
        props = await _bounded(session.try_get_media_properties_async())
        if props is None or not caption(props.title):
            self._artwork.pop(key, None)
            return None
        app_id = session.source_app_user_model_id
        controls = info.controls
        actions = tuple(label for label, available in (
            (PAUSE if playing else PLAY, controls.is_pause_enabled if playing else controls.is_play_enabled),
            (PREVIOUS, controls.is_previous_enabled), (NEXT, controls.is_next_enabled),
        ) if available)
        timeline = session.get_timeline_properties()
        duration = seconds((timeline.end_time - timeline.start_time).total_seconds())
        position = (timeline.position - timeline.start_time).total_seconds()
        if playing and timeline.last_updated_time and timeline.last_updated_time.tzinfo:
            age = (datetime.now(UTC) - timeline.last_updated_time).total_seconds()
            if 0 < age < 3600:
                position += age * (info.playback_rate or 1.)
        position = seconds(max(0., min(duration or 604800., position))) if duration else None
        metadata = (caption(props.title), caption(props.artist), caption(props.album_title))
        known = self._artwork.get(key)
        art = known[1] if known is not None and known[0] == metadata else await self._load_artwork(props.thumbnail)
        self._artwork[key] = metadata, art
        return Playback(key, source_name(app_id), metadata[0], metadata[1], playing, position, duration, actions, art,
                        app_id == current_id, bool(duration and controls.is_playback_position_enabled))

    async def _load_artwork(self, thumbnail) -> bytes:
        if thumbnail is None:
            return b""
        stream = reader = None
        try:
            stream = await _bounded(thumbnail.open_read_async())
            size = stream.size
            if not 0 < size <= MAX_ARTWORK:
                return b""
            reader = self._streams.DataReader(stream.get_input_stream_at(0))
            if await _bounded(reader.load_async(size)) != size:
                return b""
            data = bytearray(size)
            reader.read_bytes(data)
            with Image.open(BytesIO(data)) as image:
                if image.width * image.height > 4_000_000:
                    return b""
                image.thumbnail((128, 128))
                output = BytesIO()
                image.convert("RGBA").save(output, "PNG")
                return output.getvalue()
        except (TimeoutError, OSError, ValueError, RuntimeError):
            return b""
        finally:
            if reader is not None:
                reader.close()
            if stream is not None:
                stream.close()

    async def send(self, key: str, action: str, fraction: float | None) -> None:
        session = self._sessions.get(key)
        if session is None:
            return
        operations = {PLAY: session.try_play_async, PAUSE: session.try_pause_async,
                      PREVIOUS: session.try_skip_previous_async, NEXT: session.try_skip_next_async}
        if action in operations:
            await _bounded(operations[action]())
        elif action == "Seek" and fraction is not None:
            timeline = session.get_timeline_properties()
            target = timeline.start_time + (timeline.end_time - timeline.start_time) * fraction
            await _bounded(session.try_change_playback_position_async(round(target.total_seconds() * 10_000_000)))
