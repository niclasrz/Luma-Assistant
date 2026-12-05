"""Bounded HTTPS JSON requests for explicitly enabled integrations."""

import json
import time
from collections.abc import Callable

MAX_RESPONSE_BYTES = 2_000_000
_TIMEOUT = 10.0


class NetworkError(RuntimeError):
    """Unable to exchange a bounded response with the provider."""


class HttpError(NetworkError):
    def __init__(self, status: int):
        super().__init__(f"The provider returned HTTP {status}.")
        self.status = status


def check_cancel(stop_requested: Callable[[], bool] | None) -> None:
    if stop_requested is not None and stop_requested():
        raise InterruptedError("Request cancelled.")


def request_object(
    method: str, url: str, *, headers: dict[str, str] | None = None,
    body: dict[str, object] | None = None, form: dict[str, str] | None = None,
    stop_requested: Callable[[], bool] | None = None,
) -> dict:
    check_cancel(stop_requested)
    if not url.startswith("https://"):
        raise ValueError("Integration requests require HTTPS.")
    import httpx

    headers = {"Accept-Encoding": "identity", **(headers or {})}
    deadline = time.monotonic() + _TIMEOUT
    try:
        # Authorization headers must never follow a redirect to another origin.
        with (
            httpx.Client(timeout=_TIMEOUT, follow_redirects=False) as client,
            client.stream(method, url, headers=headers, json=body, data=form) as response,
        ):
            if response.status_code >= 300:
                raise HttpError(response.status_code)
            if response.headers.get("Content-Encoding", "identity").lower() != "identity":
                raise NetworkError("The provider returned an unsupported response encoding.")
            content = bytearray()
            for chunk in response.iter_bytes():
                check_cancel(stop_requested)
                if time.monotonic() >= deadline or len(content) + len(chunk) > MAX_RESPONSE_BYTES:
                    raise NetworkError("The provider response exceeded its time or size limit.")
                content.extend(chunk)
    except httpx.TimeoutException as error:
        raise NetworkError("The provider took too long to respond.") from error
    except httpx.RequestError as error:
        raise NetworkError("Could not connect to the provider. Check your network connection.") from error
    check_cancel(stop_requested)
    if not content:
        return {}
    try:
        decoded = json.loads(content)
    except (ValueError, UnicodeError, RecursionError) as error:
        raise NetworkError("The provider returned an unreadable response.") from error
    if not isinstance(decoded, dict):
        raise NetworkError("The provider returned an unexpected response.")
    return decoded
