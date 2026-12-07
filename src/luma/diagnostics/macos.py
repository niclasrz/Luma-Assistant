"""Native idle-sleep assertions and read-only macOS battery metadata."""

import ctypes
import json
import re
import subprocess
from functools import cache
from time import monotonic

from luma.diagnostics.power import PowerError


@cache
def _libraries():
    return (
        ctypes.CDLL("/System/Library/Frameworks/IOKit.framework/IOKit"),
        ctypes.CDLL("/System/Library/Frameworks/CoreFoundation.framework/CoreFoundation"),
    )


def _bind(library, name, result, *arguments):
    function = getattr(library, name)
    function.argtypes, function.restype = arguments, result
    return function


def _strings(framework):
    pointer = ctypes.c_void_p
    make = _bind(framework, "CFStringCreateWithCString", pointer, pointer, ctypes.c_char_p, ctypes.c_uint32)
    release = _bind(framework, "CFRelease", None, pointer)
    return lambda value: make(None, value, 0x08000100), release


class MacLease:
    def __init__(self, identifier: int, deadline: float | None, release) -> None:
        self.identifier: int | None = identifier
        self._deadline = deadline
        self._release = release

    def close(self) -> None:
        if self.identifier is None:
            return
        # After the native timeout, the assertion can already be gone.
        result = self._release(self.identifier)
        # The native timeout already removed the ID on this path. macOS can
        # report either kIOReturnBadArgument or kIOReturnNotFound for that ID.
        expired = self._deadline is not None and monotonic() >= self._deadline and result in {0xE00002C2, 0xE00002F0}
        if result != 0 and not expired:
            raise PowerError("macOS did not confirm release of the power assertion.")
        self.identifier = None


class MacSession:
    def __init__(self, assertions: list[MacLease]) -> None:
        self.assertions = assertions

    def close(self) -> None:
        error = None
        for lease in self.assertions:
            try:
                lease.close()
            except PowerError as problem:
                error = problem
        if error is not None:
            raise error


def request(seconds: int | None, *, system: bool = True, display: bool = False) -> MacSession:
    assertions = []
    try:
        if system:
            assertions.append(_request_assertion(b"PreventUserIdleSystemSleep", seconds))
        if display:
            assertions.append(_request_assertion(b"PreventUserIdleDisplaySleep", seconds))
    except PowerError:
        MacSession(assertions).close()
        raise
    return MacSession(assertions)


def _request_assertion(kind: bytes, seconds: int | None) -> MacLease:
    try:
        kit, foundation = _libraries()
        string, free = _strings(foundation)
        pointer, code = ctypes.c_void_p, ctypes.c_uint32
        create = _bind(kit, "IOPMAssertionCreateWithDescription", code,
                       pointer, pointer, pointer, pointer, pointer, ctypes.c_double, pointer, ctypes.POINTER(code))
        release = _bind(kit, "IOPMAssertionRelease", code, code)
    except (OSError, AttributeError) as error:
        raise PowerError("Native macOS sleep assertions are unavailable.") from error
    values = [string(value) for value in (
        kind, b"Luma Keep Awake", b"TimeoutActionRelease",
    )]
    try:
        identifier = code()
        if not all(values) or create(values[0], values[1], None, None, None, seconds or 0,
                                     values[2], ctypes.byref(identifier)) != 0:
            raise PowerError("macOS denied the idle-sleep assertion.")
        return MacLease(identifier.value, monotonic() + seconds if seconds is not None else None, release)
    finally:
        for value in values:
            if value:
                free(value)


def idle_assertions() -> bool | None:
    try:
        kit, foundation = _libraries()
        string, free = _strings(foundation)
        pointer = ctypes.c_void_p
        status = _bind(kit, "IOPMCopyAssertionsStatus", ctypes.c_uint32, ctypes.POINTER(pointer))
        field = _bind(foundation, "CFDictionaryGetValue", pointer, pointer, pointer)
        number = _bind(foundation, "CFNumberGetValue", ctypes.c_bool, pointer, ctypes.c_int, pointer)
        table = pointer()
        if status(ctypes.byref(table)) != 0 or not table.value:
            return None
        try:
            for kind in (b"PreventUserIdleSystemSleep", b"PreventSystemSleep"):
                key = string(kind)
                if not key:
                    return None
                try:
                    value = field(table, key)
                    level = ctypes.c_int32()
                    if value and number(value, 3, ctypes.byref(level)) and level.value:
                        return True
                finally:
                    free(key)
            return False
        finally:
            free(table)
    except (OSError, TypeError, AttributeError):
        return None


def battery_details() -> str:
    try:
        info = subprocess.run(
            ["/usr/sbin/system_profiler", "SPPowerDataType", "-json", "-detailLevel", "mini"],
            check=True, capture_output=True, timeout=1.5,
        )
        inventory = json.loads(info.stdout)
    except (OSError, ValueError, subprocess.SubprocessError):
        return ""
    if not isinstance(inventory, dict):
        return ""
    report = []
    entries = inventory.get("SPPowerDataType", ())
    if not isinstance(entries, list):
        return ""
    for item in entries:
        if not isinstance(item, dict):
            continue
        health = item.get("sppower_battery_health_info")
        charge = item.get("sppower_battery_charge_info")
        if isinstance(health, dict):
            cycles = health.get("sppower_battery_cycle_count")
            if isinstance(cycles, int) and cycles >= 0:
                report.append(f"Battery cycles: {cycles}.")
            capacity = health.get("sppower_battery_health_maximum_capacity")
            if isinstance(capacity, str) and re.fullmatch(r"(?:100|[0-9]{1,2})%", capacity):
                report.append(f"macOS-reported maximum capacity: {capacity}.")
        if isinstance(charge, dict):
            state = charge.get("sppower_battery_is_charging")
            if state == "TRUE":
                report.append("macOS reports charging.")
            elif state == "FALSE":
                report.append("macOS reports the battery is not charging.")
    return " ".join(report)
