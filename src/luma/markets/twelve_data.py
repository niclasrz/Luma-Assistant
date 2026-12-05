"""Quotes and symbol search from Twelve Data with the user's own API key.

Documentation: https://twelvedata.com/docs/market-data/quote. The free Basic plan is
licensed for personal use; Luma shows the data only to the person whose key it is.
"""

from __future__ import annotations

import urllib.parse
from dataclasses import dataclass
from datetime import UTC, date, datetime
from math import isfinite
from typing import Any

from luma.web.network import (
    BlockedAddress,
    FetchError,
    HTTPStatusError,
    Stop,
    fetch_json,
)

API = "https://api.twelvedata.com"
SOURCE = "https://twelvedata.com/"
KEY_SLOT = "market-data-twelvedata"


class MarketDataError(Exception):
    """`kind` is offline, key, demo, plan, not_found, limit or invalid."""

    def __init__(self, message: str, kind: str) -> None:
        super().__init__(message)
        self.kind = kind


@dataclass(frozen=True)
class Quote:
    symbol: str
    name: str
    exchange: str
    currency: str
    price: float
    previous_close: float | None
    change: float | None
    percent_change: float | None
    market_open: bool | None
    day: date | None
    updated: datetime | None


@dataclass(frozen=True)
class Listing:
    symbol: str
    name: str
    exchange: str
    kind: str
    country: str
    currency: str


def _number(value: object) -> float | None:
    if value is None or isinstance(value, bool):
        return None
    try:
        number = float(value)  # type: ignore[arg-type]
    except (TypeError, ValueError):
        return None
    return number if isfinite(number) else None


class TwelveData:
    def __init__(self, key: str, *, timeout: float = 6.0, stop: Stop = None) -> None:
        self._key = key
        self._timeout = timeout
        self._stop = stop

    def _get(self, path: str, params: dict[str, str]) -> dict[str, Any]:
        url = f"{API}/{path}?{urllib.parse.urlencode(params)}"
        try:
            # The key travels in a header so it never appears in a URL or an error message.
            data = fetch_json(url, stop=self._stop, timeout=self._timeout, follow=False,
                              headers={"Authorization": f"apikey {self._key}"})
        except HTTPStatusError as error:
            raise self._status_error(error.status, "demo" if self._key == "demo" else "") from error
        except BlockedAddress as error:
            raise MarketDataError("Twelve Data resolved to an address Luma does not contact.", "invalid") from error
        except FetchError as error:
            raise MarketDataError("Couldn't reach Twelve Data. Stock quotes need an internet connection.",
                                  "offline") from error
        if not isinstance(data, dict):
            raise MarketDataError("Twelve Data returned an invalid response.", "invalid")
        if data.get("status") == "error":
            code = data.get("code")
            message = data.get("message")
            raise self._status_error(code if isinstance(code, int) else 400, message if isinstance(message, str) else "")
        return data

    @staticmethod
    def _status_error(status: int, message: str) -> MarketDataError:
        if status == 401 and "demo" in message.casefold():
            return MarketDataError("The Twelve Data demo key only covers a few sample symbols. Add your own free key "
                                   "in Options › Market data.", "demo")
        if status == 401:
            return MarketDataError("Twelve Data didn't accept the API key, or it doesn't cover this symbol. Check "
                                   "the key in Options › Market data.", "key")
        if status == 403:
            return MarketDataError("This instrument isn't included in your Twelve Data plan.", "plan")
        if status == 404:
            return MarketDataError("Twelve Data has no quote for that symbol.", "not_found")
        if status == 429:
            return MarketDataError("Twelve Data's request limit for your plan was reached (the free plan allows 8 "
                                   "requests a minute and 800 a day). Try again later.", "limit")
        if status >= 500:
            return MarketDataError("Twelve Data is unavailable right now. Try again later.", "offline")
        return MarketDataError("Twelve Data couldn't answer this request.", "invalid")

    def quote(self, symbol: str, exchange: str = "") -> Quote:
        params = {"symbol": symbol}
        if exchange:
            params["exchange"] = exchange
        data = self._get("quote", params)
        price = _number(data.get("close"))
        if price is None:
            raise MarketDataError("Twelve Data returned no price for that symbol.", "invalid")
        day = None
        if isinstance(data.get("datetime"), str):
            try:
                day = date.fromisoformat(data["datetime"][:10])
            except ValueError:
                day = None
        stamp = data.get("last_quote_at") or data.get("timestamp")
        updated = datetime.fromtimestamp(stamp, UTC) if isinstance(stamp, int) and stamp > 0 else None
        open_flag = data.get("is_market_open")
        return Quote(
            str(data.get("symbol") or symbol), str(data.get("name") or symbol), str(data.get("exchange") or exchange),
            str(data.get("currency") or ""), price, _number(data.get("previous_close")), _number(data.get("change")),
            _number(data.get("percent_change")), open_flag if isinstance(open_flag, bool) else None, day, updated,
        )

    def search(self, text: str) -> list[Listing]:
        data = self._get("symbol_search", {"symbol": text, "outputsize": "30"})
        rows = data.get("data")
        if not isinstance(rows, list):
            return []
        listings = []
        for row in rows:
            if isinstance(row, dict) and isinstance(row.get("symbol"), str):
                listings.append(Listing(
                    row["symbol"], str(row.get("instrument_name") or ""), str(row.get("exchange") or ""),
                    str(row.get("instrument_type") or ""), str(row.get("country") or ""), str(row.get("currency") or ""),
                ))
        return listings
