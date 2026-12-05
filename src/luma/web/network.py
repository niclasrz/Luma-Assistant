"""Bounded HTTPS requests to public hosts for online lookup.

Web pages and search results are untrusted. Requests use HTTPS on port 443,
connect only to public addresses, re-check every redirect, accept a small set
of text formats and stop at fixed size and time limits. Each request runs on a
daemon thread, so cancellation never waits for DNS or a stalled connection.
"""

from __future__ import annotations

import http.client
import ipaddress
import queue
import socket
import ssl
import threading
import time
import zlib
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from functools import cache
from urllib.parse import urljoin, urlsplit

Stop = Callable[[], bool] | None

USER_AGENT = "LumaAssistant/0.1 (local desktop assistant)"
PAGE_TYPES = frozenset({"text/html", "application/xhtml+xml", "text/plain"})
DATA_TYPES = frozenset({"application/json", "text/json"})
FEED_TYPES = frozenset({"application/rss+xml", "application/atom+xml", "application/xml", "text/xml"})
PAGE_LIMIT = 1_500_000
DATA_LIMIT = 700_000
_MAX_REDIRECTS = 4
_CONNECT_TIMEOUT = 4.0
# Limits concurrent sockets across chat and voice requests.
_slots = threading.BoundedSemaphore(6)


class FetchError(OSError):
    """A page or provider could not be retrieved within the limits."""


class HTTPStatusError(FetchError):
    """The source answered with an HTTP status other than 200."""

    def __init__(self, status: int) -> None:
        super().__init__(f"The source returned HTTP {status}.")
        self.status = status


class BlockedAddress(FetchError):
    """The URL points at a private, local or otherwise non-public destination."""


@dataclass(frozen=True, slots=True)
class Response:
    url: str
    content_type: str
    charset: str
    body: bytes

    def text(self) -> str:
        return self.body.decode(self.charset, errors="replace")


@cache
def _tls() -> ssl.SSLContext:
    try:
        import certifi

        context = ssl.create_default_context(cafile=certifi.where())
    except (ImportError, OSError):
        context = ssl.create_default_context()
    context.minimum_version = ssl.TLSVersion.TLSv1_2
    return context


def check_cancel(stop: Stop) -> None:
    try:
        cancelled = stop is not None and stop()
    except RuntimeError as error:
        # A cancelled Qt caller can finish while a native resolver unwinds.
        raise InterruptedError("Online lookup cancelled.") from error
    if cancelled:
        raise InterruptedError("Online lookup cancelled.")


def public_ip(value: str) -> bool:
    try:
        address = ipaddress.ip_address(value)
    except ValueError:
        return False
    if isinstance(address, ipaddress.IPv6Address) and address.ipv4_mapped is not None:
        address = address.ipv4_mapped
    return address.is_global and not address.is_multicast


def validate_url(url: str, *, allow_private: bool = False) -> str:
    """Return the IDNA host of a permitted HTTPS URL or raise BlockedAddress."""
    if len(url) > 2048 or any(ord(character) < 33 for character in url):
        raise BlockedAddress("Unsupported address.")
    parts = urlsplit(url)
    loopback = parts.hostname in {"localhost", "127.0.0.1", "::1"}
    # Plain HTTP is accepted only for a search service the user runs on this computer.
    scheme_allowed = parts.scheme == "https" or (allow_private and loopback and parts.scheme == "http")
    if not scheme_allowed or parts.username or parts.password or not parts.hostname:
        raise BlockedAddress("Only HTTPS addresses without credentials are permitted.")
    try:
        port = parts.port
    except ValueError as error:
        raise BlockedAddress("Unsupported port.") from error
    if port not in (None, 443) and not allow_private:
        raise BlockedAddress("Only the standard HTTPS port is permitted.")
    host = parts.hostname.rstrip(".")
    try:
        host = host.encode("idna").decode("ascii")
    except UnicodeError as error:
        raise BlockedAddress("Unsupported host name.") from error
    if not allow_private:
        if host == "localhost" or host.endswith((".localhost", ".local", ".internal", ".home.arpa")):
            raise BlockedAddress("Local network addresses are not permitted.")
        try:
            ipaddress.ip_address(host)
        except ValueError:
            if "." not in host:
                raise BlockedAddress("Local network addresses are not permitted.") from None
        else:
            if not public_ip(host):
                raise BlockedAddress("Private network addresses are not permitted.")
    return host


def _resolve(host: str, port: int, *, allow_private: bool) -> list[str]:
    try:
        entries = socket.getaddrinfo(host, port, type=socket.SOCK_STREAM)
    except (socket.gaierror, UnicodeError) as error:
        raise FetchError("The host could not be resolved.") from error
    addresses = list(dict.fromkeys(str(entry[4][0]) for entry in entries))
    if not addresses:
        raise FetchError("The host could not be resolved.")
    # Refuse the host when any record is private, so a later lookup cannot rebind it.
    if not allow_private and not all(public_ip(address) for address in addresses):
        raise BlockedAddress("The host resolves to a private network address.")
    return addresses[:3]


class _PinnedConnection(http.client.HTTPSConnection):
    """Connect to an address that was already checked and verify the certificate for the host."""

    def __init__(self, host: str, addresses: list[str], port: int, timeout: float) -> None:
        super().__init__(host, port, timeout=timeout, context=_tls())
        self._addresses = addresses

    def connect(self) -> None:
        failure: OSError | None = None
        for address in self._addresses:
            try:
                sock = socket.create_connection((address, self.port), self.timeout)
            except OSError as error:
                failure = error
                continue
            try:
                self.sock = _tls().wrap_socket(sock, server_hostname=self.host)
            except TimeoutError as error:
                # A stalled handshake on one address should not fail a host that has others.
                sock.close()
                failure = error
                continue
            except BaseException:
                sock.close()
                raise
            return
        raise failure or OSError("No address accepted the connection.")


def _read(
    response: http.client.HTTPResponse, limit: int, deadline: float, stop: Stop, encoding: str,
) -> bytes:
    content = bytearray()
    inflate = zlib.decompressobj(16 + zlib.MAX_WBITS) if encoding == "gzip" else None
    while True:
        check_cancel(stop)
        if time.monotonic() > deadline:
            raise FetchError("The source took too long to respond.")
        chunk = response.read1(16_384)
        if not chunk:
            break
        if inflate is not None:
            chunk = inflate.decompress(chunk, limit + 1 - len(content))
            if inflate.unconsumed_tail:
                raise FetchError("The source response is too large.")
        content.extend(chunk)
        if len(content) > limit:
            raise FetchError("The source response is too large.")
    return bytes(content)


def _request(
    url: str, *, accept: frozenset[str], limit: int, headers: Mapping[str, str], stop: Stop,
    allow_private: bool, follow: bool, timeout: float,
) -> Response:
    deadline = time.monotonic() + timeout * 2
    for _ in range(_MAX_REDIRECTS + 1):
        check_cancel(stop)
        host = validate_url(url, allow_private=allow_private)
        parts = urlsplit(url)
        port = parts.port or (80 if parts.scheme == "http" else 443)
        addresses = _resolve(host, port, allow_private=allow_private)
        check_cancel(stop)
        path = (parts.path or "/") + (f"?{parts.query}" if parts.query else "")
        connection: http.client.HTTPConnection = (
            http.client.HTTPConnection(addresses[0], port, timeout=timeout) if parts.scheme == "http"
            else _PinnedConnection(host, addresses, port, timeout)
        )
        try:
            connection.request("GET", path, headers={
                "User-Agent": USER_AGENT, "Accept": ", ".join(sorted(accept)) + ", */*;q=0.1",
                "Accept-Encoding": "gzip, identity", **headers,
            })
            response = connection.getresponse()
            if response.status in (301, 302, 303, 307, 308):
                location = response.getheader("Location", "")
                if not follow or not location:
                    raise FetchError("The source redirected unexpectedly.")
                url = urljoin(url, location.strip())
                continue
            if response.status != 200:
                raise HTTPStatusError(response.status)
            kind, _, parameters = (response.getheader("Content-Type") or "").partition(";")
            kind = kind.strip().casefold()
            if kind not in accept:
                raise FetchError("The source returned an unsupported content type.")
            encoding = (response.getheader("Content-Encoding") or "identity").strip().casefold()
            if encoding not in ("identity", "gzip"):
                raise FetchError("The source returned an unsupported encoding.")
            length = response.getheader("Content-Length")
            if length is not None and length.isdigit() and int(length) > limit:
                raise FetchError("The source response is too large.")
            charset = "utf-8"
            for parameter in parameters.split(";"):
                name, _, value = parameter.partition("=")
                if name.strip().casefold() == "charset" and value.strip().strip('"'):
                    charset = value.strip().strip('"')
            try:
                "".encode(charset)
            except LookupError:
                charset = "utf-8"
            return Response(url, kind, charset, _read(response, limit, deadline, stop, encoding))
        except InterruptedError:
            raise
        except (http.client.HTTPException, ssl.SSLError, TimeoutError, ConnectionError) as error:
            raise FetchError("Could not connect to the source.") from error
        except OSError as error:
            if isinstance(error, FetchError):
                raise
            raise FetchError("Could not connect to the source.") from error
        finally:
            connection.close()
    raise FetchError("The source redirected too many times.")


def run_bounded[T](task: Callable[[], T], *, stop: Stop, timeout: float) -> T:
    """Run a blocking task on a daemon thread and stop waiting on cancel or timeout."""
    deadline = time.monotonic() + timeout
    while True:
        check_cancel(stop)
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            raise FetchError("The source took too long to respond.")
        if _slots.acquire(timeout=min(0.05, remaining)):
            break
    results: queue.Queue[tuple[bool, object]] = queue.Queue(maxsize=1)

    def work() -> None:
        try:
            check_cancel(stop)
            results.put((True, task()))
        except BaseException as error:  # noqa: BLE001 - The waiting caller re-raises every failure.
            results.put((False, error))
        finally:
            _slots.release()

    try:
        threading.Thread(target=work, name="Luma web request", daemon=True).start()
    except BaseException:
        _slots.release()
        raise
    while True:
        check_cancel(stop)
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            raise FetchError("The source took too long to respond.")
        try:
            succeeded, value = results.get(timeout=min(0.05, remaining))
        except queue.Empty:
            continue
        if succeeded:
            return value  # type: ignore[return-value]
        assert isinstance(value, BaseException)
        raise value


def fetch(
    url: str, *, stop: Stop = None, accept: frozenset[str] = PAGE_TYPES, limit: int = PAGE_LIMIT,
    headers: Mapping[str, str] | None = None, allow_private: bool = False, follow: bool = True,
    timeout: float = _CONNECT_TIMEOUT,
) -> Response:
    """Retrieve one bounded response. Provider calls with credentials pass follow=False.

    The timeout applies to connecting, the TLS handshake and each read; the
    whole request ends after twice that time.
    """

    def request() -> Response:
        return _request(
            url, accept=accept, limit=limit, headers=headers or {}, stop=stop,
            allow_private=allow_private, follow=follow, timeout=timeout,
        )

    return run_bounded(request, stop=stop, timeout=timeout * 2 + 2)


def fetch_json(url: str, *, stop: Stop = None, headers: Mapping[str, str] | None = None, **options) -> object:
    import json

    response = fetch(url, stop=stop, accept=DATA_TYPES, limit=DATA_LIMIT, headers=headers, **options)
    try:
        return json.loads(response.body.decode(response.charset, errors="strict"))
    except (ValueError, UnicodeError, RecursionError) as error:
        raise FetchError("The source returned unreadable data.") from error
