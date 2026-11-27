"""Own one finite sleep-prevention request without a background poller."""

from __future__ import annotations

import sys
from collections.abc import Callable
from threading import Lock, Timer
from time import time
from typing import Protocol

from luma.diagnostics import MAX_SECONDS, MIN_SECONDS


class PowerError(RuntimeError):
    pass


class Lease(Protocol):
    def close(self) -> None: ...


class Scheduled(Protocol):
    def cancel(self) -> None: ...


def native_request(seconds: int) -> Lease:
    platform = sys.platform
    if platform == "darwin":
        from luma.diagnostics.macos import request
    elif platform == "win32":
        from luma.diagnostics.windows import request
    else:
        raise PowerError("Keep Awake is unavailable on this platform.")
    return request(seconds)


def _schedule(seconds: int, callback: Callable[[], None]) -> Scheduled:
    timer = Timer(seconds, callback)
    timer.daemon = True
    timer.start()
    return timer


class KeepAwake:
    def __init__(
        self,
        changed: Callable[[float | None, str], None],
        acquire: Callable[[int], Lease] = native_request,
        schedule: Callable[[int, Callable[[], None]], Scheduled] = _schedule,
        clock: Callable[[], float] = time,
    ) -> None:
        self._changed = changed
        self._acquire = acquire
        self._schedule = schedule
        self._clock = clock
        self._lock = Lock()
        self._lease: Lease | None = None
        self._deadline: float | None = None
        self._timer: Scheduled | None = None

    @property
    def deadline(self) -> float | None:
        with self._lock:
            return self._deadline

    def start(self, seconds: int) -> float:
        if not MIN_SECONDS <= seconds <= MAX_SECONDS:
            raise PowerError("Choose a Keep Awake duration between 1 minute and 24 hours.")
        with self._lock:
            lease = self._acquire(seconds)
            try:
                self._release_locked()
                timer = self._schedule(seconds, lambda: self._expire(lease))
            except (OSError, RuntimeError) as error:
                lease.close()
                raise PowerError("The sleep request could not be timed safely.") from error
            self._lease = lease
            self._timer = timer
            self._deadline = deadline = self._clock() + seconds
        self._changed(deadline, "")
        return deadline

    def _release_locked(self) -> bool:
        lease = self._lease
        if lease is None:
            return False
        # Keep a failed release available for retry while its original timer
        # still bounds the operation.
        lease.close()
        if self._timer is not None:
            self._timer.cancel()
        self._lease = self._timer = None
        self._deadline = None
        return True

    def _expire(self, lease: Lease) -> None:
        with self._lock:
            if self._lease is not lease:
                return
            try:
                self._release_locked()
            except PowerError:
                self._timer = self._schedule(5, lambda: self._expire(lease))
                error = "Release could not be confirmed. Luma will retry."
                deadline = self._deadline
            else:
                error = "Keep Awake expired."
                deadline = None
        self._changed(deadline, error)

    def stop(self) -> bool:
        with self._lock:
            released = self._release_locked()
        if released:
            self._changed(None, "")
        return released

    def stop_if_expired(self) -> None:
        with self._lock:
            lease = self._lease if self._deadline is not None and self._clock() >= self._deadline else None
        if lease is not None:
            self._expire(lease)

    def shutdown(self) -> None:
        try:
            self.stop()
        except PowerError:
            # Process exit also releases OS-owned assertions and handles.
            return
