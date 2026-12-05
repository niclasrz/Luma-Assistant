"""Keep one local model warm across chat and command requests."""

import threading
import time
from collections.abc import Callable, Iterator
from contextlib import contextmanager

from luma.ai.backend import LocalBackend
from luma.ai.config import AIConfig
from luma.ai.factory import create_backend


class LocalModelSession:
    def __init__(self, idle_seconds: float = 120) -> None:
        self._idle_seconds = idle_seconds
        self._lock = threading.Lock()
        self._backend: LocalBackend | None = None
        self._config: AIConfig | None = None
        self._timer: threading.Timer | None = None
        self._expiry = 0.0

    @contextmanager
    def use(
        self, config: AIConfig, stop_requested: Callable[[], bool] | None = None,
        *, on_create: Callable[[], None] | None = None,
    ) -> Iterator[LocalBackend]:
        def check_cancel() -> None:
            if stop_requested is not None and stop_requested():
                raise InterruptedError("Local response cancelled.")

        check_cancel()
        while not self._lock.acquire(timeout=0.05):
            check_cancel()
        try:
            check_cancel()
            if self._timer is not None:
                self._timer.cancel()
                self._timer = None
            if config != self._config:
                if on_create is not None:
                    on_create()
                self._release()
                self._backend = create_backend(config)
                self._config = config
            assert self._backend is not None
            yield self._backend
        finally:
            try:
                if self._backend is not None and self._timer is None:
                    self._expiry = time.monotonic() + self._idle_seconds
                    self._timer = threading.Timer(self._idle_seconds, self._expire, args=(self._expiry,))
                    self._timer.daemon = True
                    self._timer.start()
            finally:
                self._lock.release()

    def _release(self) -> None:
        backend = self._backend
        self._backend = None
        self._config = None
        if backend is not None:
            backend.close()

    @contextmanager
    def maintenance(self) -> Iterator[None]:
        """Keep chat inactive while its installation or storage location changes."""
        if not self._lock.acquire(blocking=False):
            raise RuntimeError("Wait for the active local model response, then try again.")
        try:
            if self._timer is not None:
                self._timer.cancel()
                self._timer = None
                self._expiry = 0.0
            self._release()
            yield
        finally:
            self._lock.release()

    def _expire(self, deadline: float) -> None:
        with self._lock:
            if deadline == self._expiry:
                self._timer = None
                self._release()


local_models = LocalModelSession()
