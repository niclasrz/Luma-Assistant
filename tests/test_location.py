"""Tests für den MacOSLocationProvider.

Kein Test öffnet den echten macOS-Permission-Dialog und keiner ruft
Core Location tatsächlich auf. CLLocationManager wird durch einen
Fake ersetzt, der nur die Methoden besitzt, die der Provider nutzt.

Die Delegate-Klasse selbst bleibt echt — sie ist reine Weiterleitung
an den Provider und muss deshalb nicht gefakt werden.
"""

import sys
from collections.abc import Callable

import pytest

if sys.platform == "win32":
    pytest.skip("Core Location tests are macOS-only", allow_module_level=True)

from luma.location.macos import (
    CoreLocation,
    MacOSLocationProvider,
    kCLAuthorizationStatusDenied,
    kCLAuthorizationStatusNotDetermined,
    kCLAuthorizationStatusRestricted,
    kCLLocationAccuracyKilometer,
)
from luma.location.models import Location
from luma.location.provider import LocationError

kCLAuthorizationStatusAuthorizedAlways: int = CoreLocation.kCLAuthorizationStatusAuthorizedAlways


# Fakes

class _FakeCoordinate:
    def __init__(self, latitude: float, longitude: float) -> None:
        self.latitude = latitude
        self.longitude = longitude


class _FakeLocation:
    """Minimaler CLLocation-Ersatz.

    Der Provider ruft nur `loc.coordinate().latitude` und
    `.longitude` auf. Mehr braucht der Fake nicht.
    """

    def __init__(self, latitude: float, longitude: float) -> None:
        self._coordinate = _FakeCoordinate(latitude, longitude)

    def coordinate(self) -> _FakeCoordinate:
        return self._coordinate


class _FakeError:
    def __init__(self, message: str) -> None:
        self._message = message

    def localizedDescription(self) -> str:
        return self._message


# Signatur der Hooks: nehmen den Manager, geben nichts zurück.
_ManagerHook = Callable[["FakeLocationManager"], None]


class FakeLocationManager:
    """Ersetzt CLLocationManager. Nur was der Provider aufruft."""

    # Explizite Annotation, sonst inferiert Pylance aus der
    # None-Initialisierung, dass die Felder permanent None sind.
    on_request_when_in_use: _ManagerHook | None
    on_request_location: _ManagerHook | None

    def __init__(self, authorization_status: int) -> None:
        self.authorization_status = authorization_status
        self.delegate = None
        self.desired_accuracy = None

        self.request_when_in_use_calls = 0
        self.request_location_calls = 0
        self.stop_updating_calls = 0

        # Hooks, die der Test setzen kann, um asynchrone Callbacks
        # synchron zu simulieren.
        self.on_request_when_in_use = None
        self.on_request_location = None

    #vom Provider aufgerufen

    def setDelegate_(self, delegate) -> None:
        self.delegate = delegate

    def setDesiredAccuracy_(self, accuracy) -> None:
        self.desired_accuracy = accuracy

    def authorizationStatus(self) -> int:
        return self.authorization_status

    def requestWhenInUseAuthorization(self) -> None:
        self.request_when_in_use_calls += 1
        if self.on_request_when_in_use is not None:
            self.on_request_when_in_use(self)

    def requestLocation(self) -> None:
        self.request_location_calls += 1
        if self.on_request_location is not None:
            self.on_request_location(self)

    def stopUpdatingLocation(self) -> None:
        self.stop_updating_calls += 1


def _install_fake_manager(
    monkeypatch: pytest.MonkeyPatch,
    fake_manager: FakeLocationManager,
) -> None:
    """Patcht CLLocationManager im Provider-Modul.

    Der Provider ruft `CLLocationManager.alloc().init()` auf. Wir
    stellen ein Objekt bereit, dessen `alloc()` ein Objekt liefert,
    dessen `init()` unseren Fake zurückgibt.
    """

    class _Factory:
        services_enabled = True

        def alloc(self):
            return self

        def locationServicesEnabled(self):
            return self.services_enabled

        def init(self):
            return fake_manager

    monkeypatch.setattr(
        "luma.location.macos.CLLocationManager",
        _Factory(),
    )


#Tests

def test_non_positive_timeout_raises_value_error():
    with pytest.raises(ValueError):
        MacOSLocationProvider(timeout=0)

    with pytest.raises(ValueError):
        MacOSLocationProvider(timeout=-1)


def test_authorized_successful_location(monkeypatch):
    fake_manager = FakeLocationManager(
        authorization_status=kCLAuthorizationStatusAuthorizedAlways,
    )

    def on_request_location(manager):
        location = _FakeLocation(52.52, 13.405)
        manager.delegate.locationManager_didUpdateLocations_(
            manager, [location]
        )

    fake_manager.on_request_location = on_request_location
    _install_fake_manager(monkeypatch, fake_manager)

    provider = MacOSLocationProvider(timeout=1.0)
    result = provider.get_location()

    assert result.latitude == 52.52
    assert result.longitude == 13.405


def test_desired_accuracy_is_set_to_kilometer(monkeypatch):
    fake_manager = FakeLocationManager(
        authorization_status=kCLAuthorizationStatusAuthorizedAlways,
    )

    def on_request_location(manager):
        location = _FakeLocation(1.0, 2.0)
        manager.delegate.locationManager_didUpdateLocations_(
            manager, [location]
        )

    fake_manager.on_request_location = on_request_location
    _install_fake_manager(monkeypatch, fake_manager)

    MacOSLocationProvider(timeout=1.0).get_location()

    assert fake_manager.desired_accuracy == kCLLocationAccuracyKilometer


def test_denied_raises_and_does_not_request_location(monkeypatch):
    fake_manager = FakeLocationManager(
        authorization_status=kCLAuthorizationStatusDenied,
    )
    _install_fake_manager(monkeypatch, fake_manager)

    provider = MacOSLocationProvider(timeout=1.0)

    with pytest.raises(LocationError):
        provider.get_location()

    assert fake_manager.request_location_calls == 0


def test_restricted_raises_and_does_not_request_location(monkeypatch):
    fake_manager = FakeLocationManager(
        authorization_status=kCLAuthorizationStatusRestricted,
    )
    _install_fake_manager(monkeypatch, fake_manager)

    provider = MacOSLocationProvider(timeout=1.0)

    with pytest.raises(LocationError):
        provider.get_location()

    assert fake_manager.request_location_calls == 0


def test_not_determined_triggers_permission_request(monkeypatch):
    fake_manager = FakeLocationManager(
        authorization_status=kCLAuthorizationStatusNotDetermined,
    )

    def on_request_when_in_use(manager):
        # Nutzer erteilt die Freigabe; der Delegate feuert.
        manager.authorization_status = kCLAuthorizationStatusAuthorizedAlways
        manager.delegate.locationManagerDidChangeAuthorization_(manager)

    def on_request_location(manager):
        location = _FakeLocation(52.52, 13.405)
        manager.delegate.locationManager_didUpdateLocations_(
            manager, [location]
        )

    fake_manager.on_request_when_in_use = on_request_when_in_use
    fake_manager.on_request_location = on_request_location
    _install_fake_manager(monkeypatch, fake_manager)

    provider = MacOSLocationProvider(timeout=1.0)
    result = provider.get_location()

    assert fake_manager.request_when_in_use_calls == 1
    # Genau ein Fix-Request nach erfolgreicher Freigabe.
    assert fake_manager.request_location_calls == 1
    assert result.latitude == 52.52
    assert result.longitude == 13.405


def test_timeout_raises_location_error(monkeypatch):
    fake_manager = FakeLocationManager(
        authorization_status=kCLAuthorizationStatusAuthorizedAlways,
    )
    # Kein on_request_location-Hook -> nie ein Fix -> Timeout.
    _install_fake_manager(monkeypatch, fake_manager)

    provider = MacOSLocationProvider(timeout=0.2)

    with pytest.raises(LocationError):
        provider.get_location()


def test_core_location_error_raises_location_error(monkeypatch):
    fake_manager = FakeLocationManager(
        authorization_status=kCLAuthorizationStatusAuthorizedAlways,
    )

    def on_request_location(manager):
        error = _FakeError("Location unavailable")
        manager.delegate.locationManager_didFailWithError_(manager, error)

    fake_manager.on_request_location = on_request_location
    _install_fake_manager(monkeypatch, fake_manager)

    provider = MacOSLocationProvider(timeout=1.0)

    with pytest.raises(LocationError):
        provider.get_location()


def test_empty_locations_are_ignored():
    """didUpdateLocations([]) setzt weder Result noch Event.

    Ruft die Callback-Methode direkt auf, ohne den Umweg über den
    Delegate. Dadurch wird ausschliesslich die Verantwortung dieser
    einen Methode getestet: leere Liste rein -> nichts passiert.

    Ein vorheriger Entwurf hatte stattdessen erst [] und dann eine
    gueltige Location im selben Hook geschickt. Das war nicht
    aussagekraeftig, weil die gueltige Location das Result ohnehin
    gesetzt haette -- selbst wenn [] faelschlich das Event gesetzt
    haette.
    """
    provider = MacOSLocationProvider(timeout=1.0)

    # Ausgangszustand sicherstellen, falls __init__ das mal aendert.
    provider._event.clear()
    provider._result = None

    provider._on_locations([])

    assert provider._result is None
    assert not provider._event.is_set()


def test_multiple_locations_last_one_wins(monkeypatch):
    fake_manager = FakeLocationManager(
        authorization_status=kCLAuthorizationStatusAuthorizedAlways,
    )

    def on_request_location(manager):
        locations = [
            _FakeLocation(1.0, 2.0),
            _FakeLocation(3.0, 4.0),
        ]
        manager.delegate.locationManager_didUpdateLocations_(
            manager, locations
        )

    fake_manager.on_request_location = on_request_location
    _install_fake_manager(monkeypatch, fake_manager)

    provider = MacOSLocationProvider(timeout=1.0)
    result = provider.get_location()

    assert result.latitude == 3.0
    assert result.longitude == 4.0


def test_cleanup_releases_manager_and_delegate(monkeypatch):
    fake_manager = FakeLocationManager(
        authorization_status=kCLAuthorizationStatusAuthorizedAlways,
    )

    def on_request_location(manager):
        location = _FakeLocation(1.0, 2.0)
        manager.delegate.locationManager_didUpdateLocations_(
            manager, [location]
        )

    fake_manager.on_request_location = on_request_location
    _install_fake_manager(monkeypatch, fake_manager)

    provider = MacOSLocationProvider(timeout=1.0)
    provider.get_location()

    # Provider hat seine Referenzen freigegeben, und der Fake-Manager
    # wurde explizit abgemeldet (setDelegate_(None) im Cleanup).
    assert provider._manager is None
    assert provider._delegate is None
    assert fake_manager.delegate is None

def test_unanswered_permission_prompt_is_reported_as_undetermined(monkeypatch):
    fake_manager = FakeLocationManager(authorization_status=kCLAuthorizationStatusNotDetermined)
    _install_fake_manager(monkeypatch, fake_manager)
    with pytest.raises(LocationError) as failure:
        MacOSLocationProvider(timeout=0.2).get_location()
    assert failure.value.kind == "undetermined"
    assert fake_manager.request_location_calls == 0


def test_denied_and_disabled_carry_their_kind(monkeypatch):
    fake_manager = FakeLocationManager(authorization_status=kCLAuthorizationStatusDenied)
    _install_fake_manager(monkeypatch, fake_manager)
    with pytest.raises(LocationError) as failure:
        MacOSLocationProvider(timeout=0.2).get_location()
    assert failure.value.kind == "denied"
    from luma.location import macos

    monkeypatch.setattr(macos.CLLocationManager, "services_enabled", False)
    with pytest.raises(LocationError) as failure:
        MacOSLocationProvider(timeout=0.2).get_location()
    assert failure.value.kind == "disabled"


@pytest.fixture(autouse=True)
def _no_pending_prompt(monkeypatch):
    from luma.location import macos

    monkeypatch.setattr(macos, "_prompt_asked_at", None)
    # Naming the town asks Apple's geocoder over the network; these tests stay offline.
    monkeypatch.setattr(macos, "locality_name", lambda latitude, longitude: "")


def _from_worker_while_main_runs(provider: MacOSLocationProvider) -> "Location | LocationError":
    """Call get_location on a worker thread while this (main) thread runs its run loop, as Qt does."""
    import threading
    import time

    from luma.location.macos import Foundation

    outcome: list[Location | LocationError] = []
    worker = threading.Thread(target=lambda: outcome.append(_attempt(provider)), name="LumaWorker")
    worker.start()
    deadline = time.monotonic() + 5
    while worker.is_alive() and time.monotonic() < deadline:
        Foundation.NSRunLoop.currentRunLoop().runMode_beforeDate_(
            Foundation.NSDefaultRunLoopMode, Foundation.NSDate.dateWithTimeIntervalSinceNow_(0.02))
    worker.join(1)
    # Let the cleanup the worker queued run as well.
    for _ in range(5):
        Foundation.NSRunLoop.currentRunLoop().runMode_beforeDate_(
            Foundation.NSDefaultRunLoopMode, Foundation.NSDate.dateWithTimeIntervalSinceNow_(0.02))
    return outcome[0]


def _attempt(provider: MacOSLocationProvider) -> "Location | LocationError":
    try:
        return provider.get_location()
    except LocationError as error:
        return error


class _ThreadRecordingManager(FakeLocationManager):
    def __init__(self, authorization_status: int) -> None:
        super().__init__(authorization_status)
        self.threads: list[str] = []

    def _record(self) -> None:
        import threading

        self.threads.append(threading.current_thread().name)

    def setDelegate_(self, delegate) -> None:
        self._record()
        super().setDelegate_(delegate)

    def requestWhenInUseAuthorization(self) -> None:
        self._record()
        super().requestWhenInUseAuthorization()

    def requestLocation(self) -> None:
        self._record()
        super().requestLocation()


def test_worker_requests_run_core_location_on_the_main_thread(monkeypatch):
    # Root cause of the never-shown permission prompt: weather runs on a Qt worker thread,
    # and a manager created there has no run loop for its prompt or delegate callbacks.
    import threading

    fake_manager = _ThreadRecordingManager(kCLAuthorizationStatusNotDetermined)

    def on_request_when_in_use(manager):
        manager.authorization_status = kCLAuthorizationStatusAuthorizedAlways
        manager.delegate.locationManagerDidChangeAuthorization_(manager)

    def on_request_location(manager):
        manager.delegate.locationManager_didUpdateLocations_(manager, [_FakeLocation(47.37, 8.54)])

    fake_manager.on_request_when_in_use = on_request_when_in_use
    fake_manager.on_request_location = on_request_location
    _install_fake_manager(monkeypatch, fake_manager)

    provider = MacOSLocationProvider(timeout=2.0)
    result = _from_worker_while_main_runs(provider)

    assert not isinstance(result, LocationError), result
    assert (result.latitude, result.longitude) == (47.37, 8.54)
    main = threading.main_thread().name
    assert fake_manager.threads and set(fake_manager.threads) == {main}
    assert fake_manager.request_when_in_use_calls == 1 and fake_manager.request_location_calls == 1
    assert fake_manager.delegate is None and provider._manager is None


def test_worker_reports_denied_permission_without_waiting(monkeypatch):
    import time

    fake_manager = _ThreadRecordingManager(kCLAuthorizationStatusDenied)
    _install_fake_manager(monkeypatch, fake_manager)
    began = time.monotonic()
    result = _from_worker_while_main_runs(MacOSLocationProvider(timeout=3.0))
    assert isinstance(result, LocationError) and result.kind == "denied"
    assert time.monotonic() - began < 2 and fake_manager.request_location_calls == 0


def test_an_unanswered_prompt_does_not_block_the_next_request_again(monkeypatch):
    import time

    fake_manager = FakeLocationManager(authorization_status=kCLAuthorizationStatusNotDetermined)
    _install_fake_manager(monkeypatch, fake_manager)
    with pytest.raises(LocationError):
        MacOSLocationProvider(timeout=0.2).get_location()
    began = time.monotonic()
    with pytest.raises(LocationError) as failure:
        MacOSLocationProvider(timeout=5.0).get_location()
    assert failure.value.kind == "undetermined" and time.monotonic() - began < 1
    assert fake_manager.request_when_in_use_calls == 1


def test_answering_the_prompt_later_is_used_by_the_next_request(monkeypatch):
    fake_manager = FakeLocationManager(authorization_status=kCLAuthorizationStatusNotDetermined)
    _install_fake_manager(monkeypatch, fake_manager)
    with pytest.raises(LocationError):
        MacOSLocationProvider(timeout=0.2).get_location()
    # The user chose Allow in the still-open system prompt.
    fake_manager.authorization_status = kCLAuthorizationStatusAuthorizedAlways

    def on_request_location(manager):
        assert manager.delegate is not None
        manager.delegate.locationManager_didUpdateLocations_(manager, [_FakeLocation(1.0, 2.0)])

    fake_manager.on_request_location = on_request_location
    assert MacOSLocationProvider(timeout=1.0).get_location().latitude == 1.0
