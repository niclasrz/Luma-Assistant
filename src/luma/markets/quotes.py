"""Resolve a quote request to a listing and describe the provider's values without adding any."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Protocol

from luma.markets.instruments import Instrument, by_symbol, key, known
from luma.markets.request import TICKER, QuoteRequest
from luma.markets.twelve_data import Listing, MarketDataError, Quote

SOURCE_NOTE = "Twelve Data · regular session"
# A price older than this while the market is open is called out as possibly delayed.
_STALE_MINUTES = 20
_TRADABLE = ("Common Stock", "ETF", "Depositary Receipt", "Preferred Stock", "REIT")
_PREFERRED_EXCHANGES = ("NASDAQ", "NYSE", "NYSE ARCA", "SIX", "XETR", "LSE", "Euronext", "TSX")


class Provider(Protocol):
    def quote(self, symbol: str, exchange: str = "") -> Quote: ...
    def search(self, text: str) -> list[Listing]: ...


class Ambiguous(Exception):
    pass


@dataclass(frozen=True)
class QuoteAnswer:
    text: str
    title: str
    rows: tuple[str, ...]


def resolve(request: QuoteRequest, provider: Provider) -> Instrument:
    if (instrument := known(request.query)) is not None:
        return instrument
    if TICKER.fullmatch(request.spelled):
        return by_symbol(request.spelled) or Instrument(request.spelled.upper(), request.spelled.upper())
    wanted = key(request.query)
    listings = [listing for listing in provider.search(request.query) if listing.kind in _TRADABLE]
    named = [listing for listing in listings if key(listing.name).startswith(wanted)
             or listing.symbol.casefold() == request.query.casefold()]
    if not named:
        raise MarketDataError(f"No listed company or fund called “{request.spelled}” was found. Try its ticker "
                              "symbol, such as TSLA.", "not_found")
    companies: dict[str, Listing] = {}
    for listing in sorted(named, key=_preference):
        companies.setdefault(key(listing.name), listing)
    if len(companies) > 1:
        options = "; ".join(f"{listing.name} ({listing.symbol}, {listing.exchange})"
                            for listing in list(companies.values())[:3])
        raise Ambiguous(f"Several companies match “{request.spelled}”: {options}. Ask again with the ticker symbol.")
    best = next(iter(companies.values()))
    return Instrument(best.symbol, best.name, best.exchange, "etf" if best.kind == "ETF" else "stock")


def _preference(listing: Listing) -> tuple[int, int]:
    country = 0 if listing.country == "United States" else 1
    exchange = _PREFERRED_EXCHANGES.index(listing.exchange) if listing.exchange in _PREFERRED_EXCHANGES else 99
    return country, exchange


def answer(request: QuoteRequest, provider: Provider, *, now: datetime | None = None) -> QuoteAnswer:
    instrument = resolve(request, provider)
    proxy_note = ""
    try:
        quote = provider.quote(instrument.symbol, instrument.exchange)
    except MarketDataError as error:
        if instrument.kind != "index" or error.kind not in {"plan", "not_found", "key"}:
            raise
        if instrument.proxy is None:
            raise MarketDataError(f"The {instrument.name} index level isn't available with your Twelve Data plan.",
                                  error.kind) from error
        proxy = instrument.proxy
        quote = provider.quote(proxy.symbol, proxy.exchange)
        proxy_note = (f"The {instrument.name} index level isn't available with your Twelve Data plan. Showing "
                      f"{proxy.name} ({proxy.symbol}), {proxy.note}; its price is not the index level.")
        instrument = proxy
    return describe(quote, instrument, request, proxy_note, now=now or datetime.now(UTC))


def _money(value: float, currency: str, index: bool) -> str:
    digits = 2 if abs(value) >= 1 else 4
    amount = f"{value:,.{digits}f}"
    if index:
        return f"{amount} points"
    return f"{amount} {currency}".strip()


def describe(quote: Quote, instrument: Instrument, request: QuoteRequest, note: str = "", *,
             now: datetime) -> QuoteAnswer:
    index = instrument.kind == "index"
    name = quote.name or instrument.name
    where = " · ".join(part for part in (quote.symbol, quote.exchange) if part)
    lines = [f"{name} ({where})" if where else name]
    if note:
        lines.append(note)
    if instrument.note:
        lines.append(instrument.note)
    price = _money(quote.price, quote.currency, index)
    change = ""
    if quote.change is not None and quote.percent_change is not None:
        direction = "up" if quote.change > 0 else "down" if quote.change < 0 else "unchanged"
        amount = _money(abs(quote.change), quote.currency, index)
        change = (f", {direction} {amount} ({quote.percent_change:+.2f}%)" if direction != "unchanged"
                  else ", unchanged")
        if quote.previous_close is not None:
            change += f" from the previous close of {_money(quote.previous_close, quote.currency, index)}"
    if request.move and quote.change is not None and quote.percent_change is not None:
        when = "today" if quote.market_open else f"at the last close ({_day(quote)})"
        verb = "is" if quote.market_open else "was"
        movement = "up" if quote.change > 0 else "down" if quote.change < 0 else "unchanged"
        lines.append(f"{name} {verb} {movement} {abs(quote.percent_change):.2f}% {when}"
                     f" ({quote.change:+,.2f}{'' if index else ' ' + quote.currency}).")
    lines.append(f"{price}{change}.")
    status = _status(quote, now)
    lines.append(status)
    lines.append("Regular-session price from Twelve Data; pre-market and after-hours prices are not included.")
    arrow = "▲" if (quote.change or 0) > 0 else "▼" if (quote.change or 0) < 0 else "■"
    headline = price
    if quote.change is not None and quote.percent_change is not None:
        headline += f"  {arrow} {quote.change:+,.2f} ({quote.percent_change:+.2f}%)"
    rows = (headline, status.split(" (")[0], SOURCE_NOTE)
    return QuoteAnswer("\n".join(lines), where or name, rows)


def _day(quote: Quote) -> str:
    if quote.day is None:
        return "the latest trading day"
    return f"{quote.day:%a} {quote.day.day} {quote.day:%b}"


def _status(quote: Quote, now: datetime) -> str:
    when = ""
    if quote.updated is not None:
        local = quote.updated.astimezone()
        minutes = max(0, round((now - quote.updated).total_seconds() / 60))
        age = "just now" if minutes < 1 else f"{minutes} min ago" if minutes < 120 else f"{minutes // 60} h ago"
        when = f"last price {local:%H:%M} your time ({age})"
        if quote.market_open and minutes > _STALE_MINUTES:
            when += "; the data may be delayed for this exchange"
    if quote.market_open is True:
        return "Market open" + (f" · {when}" if when else "")
    if quote.market_open is False:
        return f"Market closed · last regular-session close {_day(quote)}" + (f" · {when}" if when else "")
    return "Market status not reported" + (f" · {when}" if when else "")
