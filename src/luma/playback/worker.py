"""Run media providers away from the GUI thread and stop without waiting on a provider."""

import asyncio
from queue import Empty, Queue

from PySide6.QtCore import QThread, Signal

from luma.playback import Playback


class NativePlayback(QThread):
    updated = Signal(object)
    failed = Signal()

    def __init__(self, platform: str, parent=None) -> None:
        super().__init__(parent)
        self.platform = platform
        self._commands: Queue[tuple[str, str, float | None]] = Queue(maxsize=16)
        self._loop = None
        self._event = None

    def _wake(self) -> None:
        loop, event = self._loop, self._event
        if loop is not None and event is not None:
            try:
                loop.call_soon_threadsafe(event.set)
            except RuntimeError:
                pass

    def stop(self) -> None:
        self.requestInterruption()
        self._wake()

    def send(self, key: str, action: str, fraction: float | None) -> None:
        if not self._commands.full():
            self._commands.put_nowait((key, action, fraction))
            self._wake()

    def run(self) -> None:
        try:
            asyncio.run(self._listen())
        except (AttributeError, ImportError, OSError, RuntimeError, TimeoutError):
            if not self.isInterruptionRequested():
                self.failed.emit()
        finally:
            self._loop = self._event = None

    async def _listen(self) -> None:
        self._loop, self._event = asyncio.get_running_loop(), asyncio.Event()
        if self.platform == "cocoa":
            from luma.playback.spotify import KEY, Spotify

            spotify = Spotify()

            async def read() -> tuple[Playback, ...]:
                result = spotify.read()
                return (result,) if result is not None else ()

            async def send(key, action, fraction):
                if key == KEY:
                    spotify.send(action, fraction)

            def close() -> None:
                pass
        else:
            from luma.playback.windows import WindowsMedia

            windows = WindowsMedia(self._wake)
            read, send, close = windows.read, windows.send, windows.close
        try:
            while not self.isInterruptionRequested():
                self._event.clear()
                while not self.isInterruptionRequested():
                    try:
                        command = self._commands.get_nowait()
                    except Empty:
                        break
                    try:
                        await send(*command)
                    except (OSError, RuntimeError, TimeoutError):
                        continue
                if self.isInterruptionRequested():
                    break
                self.updated.emit(await read())
                if self.platform == "cocoa" and spotify.denied:
                    self.failed.emit()
                    break
                try:
                    await asyncio.wait_for(self._event.wait(), timeout=4)
                except TimeoutError:
                    pass
        finally:
            close()
