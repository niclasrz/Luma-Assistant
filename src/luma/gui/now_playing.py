"""Lifetime of local playback sources and their connection to the status overlay."""

from secrets import token_urlsafe
from time import monotonic

from PySide6.QtCore import QObject, QSettings, QTimer, Signal

from luma.playback import Playback, Sessions
from luma.playback.browser import BrowserBridge
from luma.playback.worker import NativePlayback

TASKS = "island/task_activity"
MEDIA = "island/now_playing"
CONTROLS = "island/playback_controls"
PAUSE_SECONDS = "island/pause_seconds"
SPOTIFY = "island/spotify_desktop"
BROWSER = "island/browser_bridge"
TOKEN = "island/browser_pairing_code"
PAUSE_OPTIONS = (0, 5, 10, 20, 30)


def enabled(settings: QSettings, key: str, default: bool = True) -> bool:
    return settings.value(key, default, type=bool) is True


def pairing_code(settings: QSettings) -> str:
    code = settings.value(TOKEN, "", type=str)
    if not isinstance(code, str) or not code:
        code = token_urlsafe(24)
        settings.setValue(TOKEN, code)
        settings.sync()
    return code


class NowPlaying(QObject):
    changed = Signal(object)

    def __init__(self, settings: QSettings, platform: str, parent: QObject) -> None:
        super().__init__(parent)
        self.settings = settings
        self.platform = platform
        self._sessions = Sessions()
        self._last: Playback | None = None
        self._native_keys: set[str] = set()
        self._native: NativePlayback | None = None
        self._browser: BrowserBridge | None = None
        self._retiring: set[NativePlayback | BrowserBridge] = set()
        self._native_requested = self._browser_requested = False
        self._closed = self._suspended = False
        self._tick = QTimer(self)
        self._tick.setInterval(1000)
        self._tick.timeout.connect(self._refresh)

    def configure(self) -> None:
        if self._closed:
            return
        media = enabled(self.settings, MEDIA) and not self._suspended
        native = media and (self.platform == "windows" or enabled(self.settings, SPOTIFY, False))
        browser = media and enabled(self.settings, BROWSER, False)
        if self._native_requested != native:
            self._native_requested = native
            if not native:
                self._stop_native()
        if self._browser_requested != browser:
            self._browser_requested = browser
            if not browser:
                self._stop_browser()
        self._start_requested()
        if not media or not (native or browser):
            self._sessions.clear()
        self._refresh()

    def _start_requested(self) -> None:
        if self._closed:
            return
        if self._native_requested and self._native is None and not any(isinstance(w, NativePlayback) for w in self._retiring):
            native = self._native = NativePlayback(self.platform, self.parent())
            native.updated.connect(self._native_update)
            native.finished.connect(self._worker_finished)
            native.start()
        if self._browser_requested and self._browser is None and not any(isinstance(w, BrowserBridge) for w in self._retiring):
            browser = self._browser = BrowserBridge(pairing_code(self.settings), self.parent())
            browser.updated.connect(self._browser_update)
            browser.finished.connect(self._worker_finished)
            browser.start()

    @property
    def current(self) -> Playback | None:
        return self._last

    def suspend(self, suspend: bool) -> None:
        if self._suspended != suspend:
            self._suspended = suspend
            self.configure()

    def _native_update(self, items: tuple[Playback, ...]) -> None:
        if self.sender() is not self._native:
            return
        seen = {media.key for media in items}
        for key in self._native_keys - seen:
            self._sessions.forget(key)
        self._native_keys = seen
        now = monotonic()
        for media in items:
            self._sessions.accept(media, now)
        self._refresh()

    def _browser_update(self, key: str, media: Playback | None) -> None:
        if self.sender() is not self._browser:
            return
        if media is None:
            self._sessions.forget(key)
        else:
            self._sessions.accept(media, monotonic())
        self._refresh()

    def _refresh(self) -> None:
        pause = self.settings.value(PAUSE_SECONDS, 10, type=int)
        media = self._sessions.choose(pause if pause in PAUSE_OPTIONS else 10)
        if media != self._last:
            self._last = media
            self.changed.emit(media)
        if self._sessions:
            if not self._tick.isActive():
                self._tick.start()
        else:
            self._tick.stop()

    def send(self, key: str, action: str, fraction: float | None) -> None:
        if self._last is None or self._last.key != key:
            return
        if not enabled(self.settings, CONTROLS):
            return
        if action == "Seek":
            if not self._last.seek or fraction is None or not 0 <= fraction <= 1:
                return
        elif action not in self._last.actions:
            return
        self._sessions.touch(key, monotonic())
        if key.startswith("browser:") and self._browser is not None:
            self._browser.send(key, action, fraction)
        elif self._native is not None:
            self._native.send(key, action, fraction)

    def _worker_finished(self) -> None:
        worker = self.sender()
        if worker in self._retiring:
            self._retiring.discard(worker)
            worker.deleteLater()
            self._start_requested()
        # A denied or unavailable provider stays stopped until it is explicitly enabled again.

    def _retire(self, worker: NativePlayback | BrowserBridge) -> None:
        if worker.isRunning():
            self._retiring.add(worker)
            if isinstance(worker, NativePlayback):
                worker.stop()
            else:
                worker.requestInterruption()
        else:
            worker.deleteLater()

    def _stop_native(self) -> None:
        if self._native is not None:
            self._retire(self._native)
            self._native = None
        for key in self._native_keys:
            self._sessions.forget(key)
        self._native_keys.clear()

    def _stop_browser(self) -> None:
        if self._browser is not None:
            self._retire(self._browser)
            self._browser = None
        self._sessions.forget_matching("browser:")

    def close(self) -> None:
        self._closed = True
        self._tick.stop()
        self._stop_native()
        self._stop_browser()
        self._sessions.clear()
