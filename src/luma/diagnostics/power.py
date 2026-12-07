"""Own one process-scoped sleep-prevention session."""

from __future__ import annotations

import sys
from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime, timedelta
from importlib import import_module
from threading import Lock, Timer
from time import time
from typing import Protocol

import psutil

from luma.diagnostics import MAX_SECONDS, MIN_SECONDS


class PowerError(RuntimeError):
    pass


class Lease(Protocol):
    def close(self) -> None: ...


class Scheduled(Protocol):
    def cancel(self) -> None: ...


@dataclass(frozen=True, slots=True)
class Session:
    seconds: int | None
    system: bool = True
    display: bool = False
    ac_only: bool = False
    battery_minimum: int = 20
    closed_lid: bool = False
    label: str = "Indefinitely"
    condition: Callable[[], bool] | None = None

    def stop_reason(self) -> str:
        try:
            battery = psutil.sensors_battery()
        except (OSError, RuntimeError, NotImplementedError):
            return "Power source could not be checked safely." if self.ac_only or self.closed_lid else ""
        if self.closed_lid and not external_display():
            return "Apple clamshell mode requires a connected external display."
        if (self.ac_only or self.closed_lid) and (battery is None or battery.power_plugged is not True):
            return "External power is required for this session."
        if battery is not None and battery.power_plugged is not True and battery.percent <= self.battery_minimum:
            return f"Battery reached the {self.battery_minimum}% cutoff."
        if sys.platform == "darwin":
            try:
                process = import_module("Foundation").NSProcessInfo.processInfo()
                if process.thermalState() >= 2:
                    return "macOS reported serious thermal pressure."
            except (ImportError, AttributeError, RuntimeError):
                if self.closed_lid:
                    return "macOS thermal status could not be checked safely."
        if self.condition is not None and not self.condition():
            return f"{self.label} finished."
        return ""


def external_display() -> bool:
    if sys.platform != "darwin":
        return False
    try:
        quartz = import_module("Quartz")
        error, displays, _ = quartz.CGGetOnlineDisplayList(32, None, None)
        return error == 0 and any(not quartz.CGDisplayIsBuiltin(display) for display in displays)
    except (ImportError, OSError, RuntimeError):
        return False


def application_condition(name: str) -> Callable[[], bool]:
    target = name.casefold().removesuffix(".app").removesuffix(".exe")
    for proc in psutil.process_iter(("name", "create_time"), ad_value=None):
        executable = (proc.info["name"] or "").casefold().removesuffix(".app").removesuffix(".exe")
        if target == executable and proc.info["create_time"] is not None:
            def running(process=proc) -> bool:
                try:
                    return process.is_running() and process.status() != psutil.STATUS_ZOMBIE
                except psutil.NoSuchProcess:
                    return False
                except psutil.AccessDenied:
                    return process.is_running()
            return running
    raise PowerError(f"Open {name} before starting an application-based session.")


def until_seconds(text: str, now: datetime | None = None) -> int | None:
    import re

    from luma.agenda.request import MissingTime, update_timing

    local = now is None
    now = now or datetime.now().astimezone()
    value = text.strip()
    tomorrow = value.startswith(("tomorrow", "morgen"))
    value = re.sub(r"^(?:today|tomorrow|heute|morgen)(?: (?:at|um))? *", "", value)
    timing = update_timing(MissingTime("Keep Awake"), "08:00" if value in {"morning", "morgens", "früh"} else value, now)
    if timing is None or timing.start is None:
        return None
    day = now.date() + timedelta(days=int(tomorrow))
    wall_time = datetime.combine(day, timing.start)
    if not tomorrow and not text.startswith(("today", "heute")) and wall_time <= now.replace(tzinfo=None):
        wall_time += timedelta(days=1)
    end = wall_time.astimezone() if local else wall_time.replace(tzinfo=now.tzinfo)
    if end.replace(tzinfo=None) != wall_time:
        return None
    seconds = int(end.timestamp() - now.timestamp())
    return seconds if 1 <= seconds <= MAX_SECONDS * 2 else None


def native_request(session: int | Session) -> Lease:
    if isinstance(session, int):
        session = Session(session)
    platform = sys.platform
    if platform == "darwin":
        from luma.diagnostics.macos import request
    elif platform == "win32":
        from luma.diagnostics.windows import request
    else:
        raise PowerError("Keep Awake is unavailable on this platform.")
    return request(session.seconds, system=session.system, display=session.display)


def _schedule(seconds: int, callback: Callable[[], None]) -> Scheduled:
    timer = Timer(seconds, callback)
    timer.daemon = True
    timer.start()
    return timer


class KeepAwake:
    def __init__(
        self,
        changed: Callable[[float | None, str], None],
        acquire: Callable[[int | Session], Lease] = native_request,
        schedule: Callable[[int, Callable[[], None]], Scheduled] = _schedule,
        clock: Callable[[], float] = time,
    ) -> None:
        self._changed = changed
        self._acquire = acquire
        self._schedule = schedule
        self._clock = clock
        self._lock = Lock()
        self._lease: Lease | None = None
        self._session: Session | None = None
        self._poll: Scheduled | None = None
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

    @property
    def session(self) -> Session | None:
        with self._lock:
            return self._session

    def start_session(self, session: Session) -> None:
        if not session.system and not session.display:
            raise PowerError("Enable system sleep prevention, display sleep prevention, or both.")
        if session.seconds is not None and not 1 <= session.seconds <= MAX_SECONDS * 2:
            raise PowerError("Choose an end time within the next 48 hours.")
        if reason := session.stop_reason():
            raise PowerError(reason)
        with self._lock:
            lease = self._acquire(session)
            timer = poll = None
            try:
                timer = self._schedule(session.seconds, lambda: self._expire(lease)) if session.seconds else None
                poll = self._schedule(5, lambda: self._check_conditions(lease))
                self._release_locked()
            except (OSError, RuntimeError) as error:
                for scheduled in (timer, poll):
                    if scheduled is not None:
                        scheduled.cancel()
                lease.close()
                raise PowerError("The sleep request could not be started safely.") from error
            self._lease, self._session, self._timer, self._poll = lease, session, timer, poll
            self._deadline = deadline = self._clock() + session.seconds if session.seconds else None
        self._changed(deadline, "")

    def _check_conditions(self, lease: Lease) -> None:
        with self._lock:
            session = self._session if self._lease is lease else None
        if session is None:
            return
        try:
            reason = session.stop_reason()
        except (OSError, RuntimeError, psutil.Error):
            reason = "A Keep Awake condition could not be checked safely."
        if reason:
            self._expire(lease, reason)
            return
        with self._lock:
            if self._lease is lease:
                self._poll = self._schedule(5, lambda: self._check_conditions(lease))

    def _release_locked(self) -> bool:
        lease = self._lease
        if lease is None:
            return False
        # Keep a failed release available for retry while its original timer
        # still bounds the operation.
        lease.close()
        if self._timer is not None:
            self._timer.cancel()
        if self._poll is not None:
            self._poll.cancel()
        self._lease = self._timer = self._poll = self._session = None
        self._deadline = None
        return True

    def _expire(self, lease: Lease, reason: str = "Keep Awake expired.") -> None:
        with self._lock:
            if self._lease is not lease:
                return
            try:
                self._release_locked()
            except PowerError:
                self._timer = self._schedule(5, lambda: self._expire(lease, reason))
                error = "Release could not be confirmed. Luma will retry."
                deadline = self._deadline
            else:
                error = reason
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
