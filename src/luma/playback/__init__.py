"""Local playback metadata and arbitration for the status overlay."""

from dataclasses import dataclass, replace
from time import monotonic

PLAY, PAUSE, PREVIOUS, NEXT = "Play", "Pause", "Previous", "Next"
EXPAND, COLLAPSE = "Show playback", "Hide playback"
MAX_ARTWORK = 512 * 1024
STALE_SECONDS = 13


def caption(value: object, limit: int = 180) -> str:
    return " ".join(value.split())[:limit] if isinstance(value, str) else ""


def seconds(value: object) -> float | None:
    return float(value) if isinstance(value, (float, int)) and not isinstance(value, bool) and 0 <= value <= 604800 else None


def time_label(value: float) -> str:
    minutes, remainder = divmod(max(0, int(value)), 60)
    hours, minutes = divmod(minutes, 60)
    return f"{hours}:{minutes:02}:{remainder:02}" if hours else f"{minutes}:{remainder:02}"


@dataclass(frozen=True, slots=True)
class Playback:
    key: str
    source: str
    title: str
    artist: str
    playing: bool
    position: float | None = None
    duration: float | None = None
    actions: tuple[str, ...] = ()
    artwork: bytes = b""
    preferred: bool = False
    seek: bool = False

    @property
    def state(self) -> str:
        return "Playing" if self.playing else "Paused"

    @property
    def timing(self) -> str:
        if self.position is None or not self.duration:
            return ""
        return f"{time_label(self.position)} / {time_label(self.duration)}"

    @property
    def progress(self) -> float | None:
        return min(1., self.position / self.duration) if self.position is not None and self.duration else None


@dataclass(slots=True)
class _Observation:
    media: Playback
    heard: float
    activity: float
    paused: float | None


class Sessions:
    """Only current sessions live here. Repeated idle updates never extend a pause."""

    def __init__(self) -> None:
        self._seen: dict[str, _Observation] = {}
        self.current = ""

    def accept(self, media: Playback, now: float) -> None:
        old = self._seen.get(media.key)
        changed = old is None or (old.media.title, old.media.artist, old.media.playing, old.media.preferred) != (
            media.title, media.artist, media.playing, media.preferred,
        )
        paused = None if media.playing else old.paused if old is not None and old.paused is not None else now
        self._seen[media.key] = _Observation(media, now, now if changed or old is None else old.activity, paused)
        if len(self._seen) > 24:
            oldest = min(self._seen, key=lambda key: self._seen[key].heard)
            self._seen.pop(oldest)

    def forget(self, key: str) -> None:
        self._seen.pop(key, None)

    def forget_matching(self, prefix: str) -> None:
        self._seen = {key: item for key, item in self._seen.items() if not key.startswith(prefix)}

    def clear(self) -> None:
        self._seen.clear()
        self.current = ""

    def __bool__(self) -> bool:
        return bool(self._seen)

    def touch(self, key: str, now: float) -> None:
        if entry := self._seen.get(key):
            entry.activity = now

    def choose(self, pause_seconds: int, now: float | None = None) -> Playback | None:
        now = monotonic() if now is None else now
        self._seen = {key: item for key, item in self._seen.items() if now - item.heard < STALE_SECONDS}
        eligible = [item for item in self._seen.values() if item.paused is None or now - item.paused < pause_seconds]
        best = max(eligible, key=lambda v: (v.media.playing, v.activity, v.media.preferred,
                                            v.media.key == self.current, v.media.key), default=None)
        self.current = best.media.key if best is not None else ""
        if best is None:
            return None
        media = best.media
        if media.position is not None and media.playing:
            media = replace(media, position=float(int(min(media.duration or 604800, media.position + max(0, now - best.heard)))))
        return media
