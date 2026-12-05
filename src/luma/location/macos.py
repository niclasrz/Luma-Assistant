from __future__ import annotations

import threading
import time
from importlib import import_module
from typing import Protocol

from luma.location.models import Location
from luma.location.provider import LocationError

# PyObjC exposes these symbols through module-level runtime lookups.
CoreLocation = import_module("CoreLocation")
Foundation = import_module("Foundation")
objc = import_module("objc")

CLLocationManager = CoreLocation.CLLocationManager
kCLAuthorizationStatusDenied: int = CoreLocation.kCLAuthorizationStatusDenied
kCLAuthorizationStatusNotDetermined: int = CoreLocation.kCLAuthorizationStatusNotDetermined
kCLAuthorizationStatusRestricted: int = CoreLocation.kCLAuthorizationStatusRestricted
kCLLocationAccuracyKilometer: float = CoreLocation.kCLLocationAccuracyKilometer


class _LocationManager(Protocol):
    def authorizationStatus(self) -> int: ...
    def setDelegate_(self, delegate: _LocationDelegate | None) -> None: ...
    def setDesiredAccuracy_(self, accuracy: float) -> None: ...
    def requestWhenInUseAuthorization(self) -> None: ...
    def requestLocation(self) -> None: ...
    def stopUpdatingLocation(self) -> None: ...

# A 100 ms RunLoop interval keeps authorization responsive without busy-waiting.
_RUNLOOP_SLICE_S = 0.1

# Allow enough time for a user to respond to the permission dialog.
_DEFAULT_TIMEOUT_S = 30.0

# Naming the town is a courtesy; the forecast never waits long for it.
_NAMING_TIMEOUT_S = 2.5

# While the system's permission prompt is still awaiting an answer, later requests report
# that at once instead of each blocking for the full timeout again.
_PROMPT_PENDING_S = 10 * 60
_prompt_asked_at: float | None = None


def _on_main_thread(work) -> None:
    """Queue work on the main thread, whose run loop Qt's Cocoa event loop already drives."""
    Foundation.NSOperationQueue.mainQueue().addOperationWithBlock_(work)


class _LocationDelegate(Foundation.NSObject):
    """Forward CLLocationManagerDelegate events to MacOSLocationProvider.

    The delegate does not own timeouts, errors, or request state.
    """

    def initWithOwner_(self, owner):
        delegate = objc.super(_LocationDelegate, self).init()
        if delegate is None:
            return None
        delegate._owner = owner
        return delegate

    def locationManagerDidChangeAuthorization_(self, manager):
        self._owner._on_authorization_change(manager.authorizationStatus())

    def locationManager_didUpdateLocations_(self, manager, locations):
        self._owner._on_locations(locations)

    def locationManager_didFailWithError_(self, manager, error):
        self._owner._on_error(error)


class MacOSLocationProvider:
    """Location provider using Apple Core Location.

    Core Location delivers delegate callbacks on the run loop of the thread that created the
    manager, and macOS only presents the permission prompt for a manager on a thread with a
    running run loop. Worker threads have neither, so every Core Location call happens on the
    main thread: a worker queues the request there and waits for its result, while a caller
    on the main thread processes the run loop itself.
    """

    def __init__(self, timeout: float = _DEFAULT_TIMEOUT_S) -> None:
        if timeout <= 0:
            raise ValueError("timeout must be greater than zero")

        self._timeout = timeout

        # State populated by delegate callbacks on the main thread.
        self._event = threading.Event()
        self._result: Location | None = None
        self._error: str | None = None
        self._error_kind = "unavailable"
        self._awaiting_permission = False

        # Keep references alive during the request; CLLocationManager holds its delegate weakly.
        self._manager: _LocationManager | None = None
        self._delegate: _LocationDelegate | None = None

    # Public API

    def get_location(self) -> Location:
        """Request permission when needed, then return the current location.

        Raises:
            LocationError: on denied permission, provider errors, or timeout.
        """
        self._reset()
        if not CLLocationManager.locationServicesEnabled():
            raise LocationError("Location Services are turned off on this Mac", "disabled")

        on_main = bool(Foundation.NSThread.isMainThread())
        try:
            if on_main:
                self._start()
                self._pump()
            else:
                _on_main_thread(self._start)
                if not self._event.wait(self._timeout):
                    raise LocationError("Core Location request timed out", "timeout")
        except LocationError as error:
            if self._awaiting_permission:
                # The permission prompt was not answered in time; that is not a failed fix.
                raise LocationError("Location authorization was not determined", "undetermined") from error
            raise
        finally:
            if on_main:
                self._cleanup()
            else:
                _on_main_thread(self._cleanup)

        if self._error is not None:
            raise LocationError(self._error, self._error_kind)
        if self._result is None:
            raise LocationError("Core Location did not deliver a location", "timeout")
        name = locality_name(self._result.latitude, self._result.longitude)
        return Location(self._result.latitude, self._result.longitude, name) if name else self._result

    # Main-thread request lifecycle

    def _start(self) -> None:
        global _prompt_asked_at
        try:
            manager = self._setup_manager()
            status = manager.authorizationStatus()
            if status in (kCLAuthorizationStatusDenied, kCLAuthorizationStatusRestricted):
                self._fail("Core Location authorization denied or restricted", "denied")
            elif status == kCLAuthorizationStatusNotDetermined:
                if _prompt_asked_at is not None and time.monotonic() - _prompt_asked_at < _PROMPT_PENDING_S:
                    self._fail("Location authorization was not determined", "undetermined")
                    return
                _prompt_asked_at = time.monotonic()
                self._awaiting_permission = True
                manager.requestWhenInUseAuthorization()
            else:
                manager.requestLocation()
        except LocationError as error:
            self._fail(str(error), error.kind)
        except Exception as error:  # noqa: BLE001 - an Objective-C failure must reach the waiting caller
            self._fail(f"Core Location could not start: {error}", "unavailable")

    def _fail(self, message: str, kind: str) -> None:
        self._error = message
        self._error_kind = kind
        self._event.set()

    # Delegate callbacks

    def _on_authorization_change(self, status) -> None:
        global _prompt_asked_at
        # The manager reports the current status when its delegate is set; only a decision counts.
        if not self._awaiting_permission or status == kCLAuthorizationStatusNotDetermined:
            return
        self._awaiting_permission = False
        _prompt_asked_at = None
        if status in (kCLAuthorizationStatusDenied, kCLAuthorizationStatusRestricted):
            self._fail("Core Location authorization denied or restricted", "denied")
        elif self._manager is not None:
            self._manager.requestLocation()

    def _on_locations(self, locations) -> None:
        if not locations:
            return

        loc = locations[-1]
        coord = loc.coordinate()
        self._result = Location(
            latitude=float(coord.latitude),
            longitude=float(coord.longitude),
        )
        self._event.set()

    def _on_error(self, error) -> None:
        # kCLErrorDenied is 1; kCLErrorLocationUnknown (0) means no fix is available yet.
        code = error.code() if hasattr(error, "code") else None
        self._fail(f"Core Location error: {error.localizedDescription()}",
                   "denied" if code == 1 else "timeout" if code == 0 else "unavailable")

    # Internal setup and teardown

    def _reset(self) -> None:
        self._event = threading.Event()
        self._result = None
        self._error = None
        self._error_kind = "unavailable"
        self._awaiting_permission = False

    def _setup_manager(self) -> _LocationManager:
        """Create the manager and delegate.

        Kilometer-level accuracy is sufficient for weather and avoids
        requesting unnecessary precision.
        """
        manager: _LocationManager | None = CLLocationManager.alloc().init()
        delegate: _LocationDelegate | None = _LocationDelegate.alloc().initWithOwner_(self)
        if manager is None or delegate is None:
            raise LocationError("Could not initialize Core Location")
        self._manager = manager
        self._delegate = delegate
        manager.setDelegate_(delegate)
        manager.setDesiredAccuracy_(kCLLocationAccuracyKilometer)
        return manager

    def _cleanup(self) -> None:
        """Stop the request and release manager and delegate references."""
        if self._manager is not None:
            # Stop updates even after a timeout rather than relying on the provider.
            self._manager.stopUpdatingLocation()
            self._manager.setDelegate_(None)

        self._delegate = None
        self._manager = None

    def _pump(self) -> None:
        """Process the main RunLoop until a delegate event arrives or the request times out.

        Raises:
            LocationError: on timeout.
        """
        deadline = time.monotonic() + self._timeout

        while not self._event.is_set():
            if time.monotonic() >= deadline:
                raise LocationError("Core Location request timed out", "timeout")

            Foundation.NSRunLoop.currentRunLoop().runMode_beforeDate_(
                Foundation.NSDefaultRunLoopMode,
                Foundation.NSDate.dateWithTimeIntervalSinceNow_(_RUNLOOP_SLICE_S),
            )


def locality_name(latitude: float, longitude: float, timeout: float = _NAMING_TIMEOUT_S) -> str:
    """The town at approximate coordinates, from the system geocoder, or "" when it can't say.

    Only coordinates rounded to about one kilometre are passed on, the same precision the
    forecast uses.
    """
    done = threading.Event()
    found: list[str] = []

    def completed(placemarks, error) -> None:
        if error is None and placemarks:
            mark = placemarks[0]
            for field in ("locality", "subAdministrativeArea", "name"):
                value = getattr(mark, field)()
                if isinstance(value, str) and value.strip():
                    found.append(value.strip())
                    break
        done.set()

    def start() -> None:
        try:
            location = CoreLocation.CLLocation.alloc().initWithLatitude_longitude_(
                round(latitude, 2), round(longitude, 2))
            CoreLocation.CLGeocoder.alloc().init().reverseGeocodeLocation_completionHandler_(location, completed)
        except Exception:  # noqa: BLE001 - naming is optional; the forecast goes ahead without it
            done.set()

    if Foundation.NSThread.isMainThread():
        start()
        deadline = time.monotonic() + timeout
        while not done.is_set() and time.monotonic() < deadline:
            Foundation.NSRunLoop.currentRunLoop().runMode_beforeDate_(
                Foundation.NSDefaultRunLoopMode, Foundation.NSDate.dateWithTimeIntervalSinceNow_(_RUNLOOP_SLICE_S))
    else:
        _on_main_thread(start)
        done.wait(timeout)
    return found[0] if found and done.is_set() else ""
