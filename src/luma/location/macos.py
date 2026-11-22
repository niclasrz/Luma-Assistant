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

    Delegate callbacks are asynchronous; a threading event and RunLoop
    processing allow get_location() to offer a synchronous interface.
    """

    def __init__(self, timeout: float = _DEFAULT_TIMEOUT_S) -> None:
        if timeout <= 0:
            raise ValueError("timeout must be greater than zero")

        self._timeout = timeout

        # State populated by delegate callbacks.
        self._event = threading.Event()
        self._result: Location | None = None
        self._error: str | None = None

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

        try:
            manager = self._setup_manager()
            self._ensure_authorized(manager)
            self._request_fix(manager)

            if self._error is not None:
                raise LocationError(self._error)

            if self._result is None:
                # Defensive check in case _pump() returned without a location.
                raise LocationError(
                    "Core Location did not deliver a location"
                )

            return self._result
        finally:
            self._cleanup()

    # Delegate callbacks

    def _on_authorization_change(self, status) -> None:
        # Ignore the initial undetermined status; wait for a decision.
        if status != kCLAuthorizationStatusNotDetermined:
            self._event.set()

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
        self._error = f"Core Location error: {error.localizedDescription()}"
        self._event.set()

    # Internal setup and request lifecycle

    def _reset(self) -> None:
        self._event = threading.Event()
        self._result = None
        self._error = None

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

    def _ensure_authorized(self, manager: _LocationManager) -> None:
        """Request authorization when necessary and validate the result."""
        status = manager.authorizationStatus()

        if status == kCLAuthorizationStatusNotDetermined:
            manager.requestWhenInUseAuthorization()
            self._pump()  # _pump() raises LocationError on timeout.

            status = manager.authorizationStatus()

            if status == kCLAuthorizationStatusNotDetermined:
                # The authorization request was not answered before the timeout.
                raise LocationError(
                    "Location authorization was not determined"
                )

        if status in (
            kCLAuthorizationStatusDenied,
            kCLAuthorizationStatusRestricted,
        ):
            raise LocationError(
                "Core Location authorization denied or restricted"
            )

    def _request_fix(self, manager: _LocationManager) -> None:
        """Request one location update and wait for its result."""
        self._event.clear()
        manager.requestLocation()

        try:
            self._pump()
        finally:
            # Stop updates even after a timeout rather than relying on the provider.
            manager.stopUpdatingLocation()

    def _cleanup(self) -> None:
        """Release manager and delegate references."""
        if self._manager is not None:
            self._manager.setDelegate_(None)

        self._delegate = None
        self._manager = None

    def _pump(self) -> None:
        """Process the RunLoop until a delegate event arrives or the request times out.

        Raises:
            LocationError: on timeout.
        """
        deadline = time.monotonic() + self._timeout

        while not self._event.is_set():
            if time.monotonic() >= deadline:
                raise LocationError("Core Location request timed out")

            Foundation.NSRunLoop.currentRunLoop().runMode_beforeDate_(
                Foundation.NSDefaultRunLoopMode,
                Foundation.NSDate.dateWithTimeIntervalSinceNow_(_RUNLOOP_SLICE_S),
            )
