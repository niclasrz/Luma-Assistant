"""Measurement and interpretation of one bounded diagnostic request."""

from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from sys import platform
from time import monotonic, sleep

import psutil

from luma.diagnostics import DiagnosticsError, Kind

_SAMPLE_SECONDS = 0.65
_SCAN_SECONDS = 0.25
_MAX_PROCESSES = 512
_GIB = 1024 ** 3
_MIB = 1024 ** 2


@dataclass(frozen=True, slots=True)
class Process:
    pid: int
    created: float
    name: str
    resident: int | None
    cpu: float | None
    sampled: float


@dataclass(frozen=True, slots=True)
class Scan:
    items: tuple[Process, ...]
    skipped: int
    bounded: bool


@dataclass(frozen=True, slots=True)
class Activity:
    cpu: float | None
    seconds: float
    busiest: tuple[tuple[str, float], ...]
    received: float | None
    sent: float | None
    skipped: int
    bounded: bool


def _check(cancelled: Callable[[], bool]) -> None:
    if cancelled():
        raise InterruptedError


def _safe(query: Callable):
    try:
        return query()
    except (psutil.Error, OSError, NotImplementedError):
        return None


def _process(proc: psutil.Process, cpu: bool) -> Process | None:
    with proc.oneshot():
        name, created = _safe(proc.name), _safe(proc.create_time)
        if not name or created is None:
            return None
        times = _safe(proc.cpu_times) if cpu else None
        memory = _safe(proc.memory_info) if not cpu else None
    resident = memory.rss if memory is not None else None
    used = times.user + times.system if times is not None else None
    if resident is None and used is None:
        return None
    return Process(proc.pid, created, " ".join(name.split())[:50], resident, used, monotonic())


def _scan(cpu: bool, cancelled: Callable[[], bool]) -> Scan:
    began = monotonic()
    results: list[Process] = []
    skipped = 0
    bounded = False
    try:
        for index, proc in enumerate(psutil.process_iter()):
            _check(cancelled)
            if index >= _MAX_PROCESSES or monotonic() - began >= _SCAN_SECONDS:
                bounded = True
                break
            entry = _safe(lambda proc=proc: _process(proc, cpu))
            if entry is None:
                skipped += 1
            else:
                results.append(entry)
    finally:
        psutil.process_iter.cache_clear()
    return Scan(tuple(results), skipped, bounded)


def _network() -> dict[str, tuple[int, int]]:
    table = _safe(lambda: psutil.net_io_counters(pernic=True, nowrap=False))
    if not table:
        return {}
    return {interface: (counts.bytes_recv, counts.bytes_sent) for interface, counts in table.items()
            if interface.casefold() != "lo" and not interface.casefold().startswith(("lo0", "loopback"))}


def _activity(cancelled: Callable[[], bool]) -> Activity:
    scan = _scan(True, cancelled)
    # A first non-blocking cpu_percent call establishes the baseline for this worker.
    _safe(psutil.cpu_percent)
    begin_network = _network()
    begin = monotonic()
    while (remaining := _SAMPLE_SECONDS - (monotonic() - begin)) > 0:
        _check(cancelled)
        sleep(min(0.05, remaining))
    _check(cancelled)
    end_network = _network()
    cpu = _safe(psutil.cpu_percent)
    seconds = monotonic() - begin
    received = sent = None
    if begin_network and begin_network.keys() == end_network.keys():
        delta_network = [
            (end_network[interface][0] - rx, end_network[interface][1] - tx)
            for interface, (rx, tx) in begin_network.items()
        ]
        if all(rx >= 0 and tx >= 0 for rx, tx in delta_network):
            received = sum(rx for rx, _ in delta_network) / seconds
            sent = sum(tx for _, tx in delta_network) / seconds

    busiest: list[tuple[str, float]] = []
    skipped = scan.skipped
    started = monotonic()
    bounded = scan.bounded
    for first in scan.items:
        _check(cancelled)
        if monotonic() - started >= _SCAN_SECONDS:
            bounded = True
            break
        second = _safe(lambda pid=first.pid: _process(psutil.Process(pid), True))
        if second is None or second.created != first.created or first.cpu is None or second.cpu is None:
            skipped += 1
            continue
        duration = second.sampled - first.sampled
        delta = second.cpu - first.cpu
        if delta > 0 and duration > 0:
            busiest.append((first.name, delta * 100 / duration))
    busiest.sort(key=lambda item: (-item[1], item[0].casefold()))
    return Activity(cpu, seconds, tuple(busiest[:3]), received, sent, skipped, bounded)


def _coverage(skipped: int, bounded: bool) -> str:
    notes = []
    if skipped == 1:
        notes.append("one process was inaccessible or ended")
    elif skipped > 1:
        notes.append(f"{skipped} processes were inaccessible or ended")
    if bounded:
        notes.append("the process scan reached its time or count limit")
    return " Coverage: " + ", ".join(notes) + "." if notes else ""


def _ram(cancelled: Callable[[], bool]) -> str:
    memory = _safe(psutil.virtual_memory)
    scan = _scan(False, cancelled)
    top = sorted((item for item in scan.items if item.resident is not None),
                 key=lambda item: (-(item.resident or 0), item.name.casefold()))[:3]
    ranking = ", ".join(f"{item.name} {int((item.resident or 0) / _MIB):,} MiB" for item in top)
    reading = (f"Available physical RAM: {memory.available / _GIB:.1f} GiB of {memory.total / _GIB:.1f} GiB."
               if memory is not None else "Available physical RAM was not reported.")
    detail = f"Largest resident memory: {ranking}. Shared pages may appear in several processes." if ranking else (
        "Individual process memory was unavailable."
    )
    return f"{reading}\n{detail}" + _coverage(scan.skipped, scan.bounded)


def _storage():
    return _safe(lambda: psutil.disk_usage(str(Path.home())))


def _storage_report() -> str:
    volume = _storage()
    if volume is None:
        return "Free storage for your home volume could not be read."
    return f"Your home volume has {volume.free / _GIB:.1f} GiB free of {volume.total / _GIB:.1f} GiB."


def _cpu_report(activity: Activity) -> str:
    reading = (f"System CPU: {activity.cpu:.0f}% during a {activity.seconds:.1f}-second sample."
               if activity.cpu is not None else "System CPU utilization was unavailable.")
    if activity.busiest:
        values = ", ".join(f"{name} {percent:.0f}%" for name, percent in activity.busiest)
        reading += f" Busiest observed processes: {values} (100% is one logical CPU)."
    else:
        reading += " No process showed measurable CPU activity in the sample."
    return reading + _coverage(activity.skipped, activity.bounded)


def _assertions() -> str:
    if platform == "darwin":
        from luma.diagnostics.macos import idle_assertions

        state = idle_assertions()
        if state is not None:
            return f"System idle-sleep assertions: {'active' if state else 'none reported'}."
    return "System-wide idle-sleep assertions were unavailable."


def _battery(cancelled: Callable[[], bool]) -> str:
    try:
        power = _safe(psutil.sensors_battery)
    except AttributeError:
        power = None
    if power is None or not 0 <= power.percent <= 100:
        return "The operating system did not report a battery reading. Battery-drain diagnosis is unavailable."
    readings = [f"Battery: {power.percent:.0f}%.",
                "External power connected." if power.power_plugged else
                "On battery power." if power.power_plugged is False else "Power source unavailable."]
    if power.power_plugged is False and power.secsleft > 0:
        readings.append(f"OS estimate: {round(power.secsleft / 60)} minutes remaining.")
    else:
        readings.append("A remaining-time estimate is unavailable.")
    if platform == "darwin":
        from luma.diagnostics.macos import battery_details

        details = battery_details()
        if details:
            readings.append(details)
        else:
            readings.append("Battery health and cycle count were unavailable.")
    else:
        readings.append("Battery health and cycle count were unavailable.")
    activity = _activity(cancelled)
    readings.extend((_cpu_report(activity), _assertions(),
                     "CPU activity is a possible contributor. Exact energy use per process is unavailable."))
    return "\n".join(readings)


def report(kind: Kind, cancelled: Callable[[], bool]) -> str:
    _check(cancelled)
    if kind == "ram":
        return _ram(cancelled)
    if kind == "storage":
        return _storage_report()
    if kind == "battery":
        return _battery(cancelled)
    if kind != "slow":
        raise DiagnosticsError("That system diagnostic is unavailable.")
    activity = _activity(cancelled)
    memory, storage = _safe(psutil.virtual_memory), _storage()
    details = [_cpu_report(activity)]
    if memory is not None:
        details.append(f"Available physical RAM: {memory.available / _GIB:.1f} GiB of {memory.total / _GIB:.1f} GiB.")
    else:
        details.append("Available physical RAM was unavailable.")
    if storage is not None:
        details.append(f"Home volume free: {storage.free / _GIB:.1f} GiB.")
    else:
        details.append("Free storage for your home volume was unavailable.")
    if activity.received is not None and activity.sent is not None:
        details.append(f"Observed network transfer: {activity.received / 1024:.0f} KiB/s down, "
                       f"{activity.sent / 1024:.0f} KiB/s up (system totals).")
    else:
        details.append("Network transfer counters were unavailable.")
    if activity.cpu is not None and activity.cpu >= 80:
        details.append("CPU was busy during the sample. Check the listed processes if that continues.")
    if memory is not None and memory.total and memory.available / memory.total <= 0.10:
        details.append("Available RAM is low. Save work before closing apps you no longer need.")
    if storage is not None and storage.free < 10 * _GIB:
        details.append("Free storage is below 10 GiB. Review large files before clearing space.")
    if len(details) == 4:
        details.append("This snapshot did not identify a clear bottleneck. Try again while the slowdown is occurring.")
    return "\n".join(details)
