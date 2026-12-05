"""Regression coverage for market quote routing, resolution, provider errors and presentation."""

from datetime import UTC, date, datetime

import pytest

from luma.core import controller
from luma.core.command import Intent
from luma.markets import quotes
from luma.markets.instruments import Instrument
from luma.markets.request import QuoteRequest, parse
from luma.markets.twelve_data import Listing, MarketDataError, Quote, TwelveData
from luma.nlu.router import route_command
from luma.paths import application_settings

NOW = datetime(2026, 11, 30, 20, 0, tzinfo=UTC)


@pytest.mark.parametrize(("text", "query"), [
    ("What are Tesla stocks?", "tesla"),
    ("What's Tesla's stock price?", "tesla"),
    ("How much is TSLA trading at?", "tsla"),
    ("What's Apple's stock price?", "apple"),
    ("How much is Nvidia up today?", "nvidia"),
    ("What's the S&P 500 at?", "s&p 500"),
    ("Wie steht die Tesla-Aktie?", "tesla"),
    ("Was kostet eine Apple-Aktie?", "apple"),
    ("price of AMD stock", "amd"),
    ("How is the Dow doing today?", "dow"),
    ("Wie steht der DAX?", "dax"),
    ("Aktienkurs von SAP", "sap"),
    ("What is Rivian stock trading at?", "rivian"),
])
def test_quote_requests_route_deterministically(text, query):
    request = parse(text)
    assert request is not None and request.query == query
    assert route_command(text).intent is Intent.MARKET_QUOTE


@pytest.mark.parametrize("text", [
    "How much is a coffee?", "How is my mom doing?", "What are stocks?", "How much is 5 plus 3?",
    "What's the price of milk?", "Is Tesla a good stock to buy?", "Show me my shares folder",
    "what are the latest stock market news", "What's the weather in Zurich?",
])
def test_other_questions_are_not_quotes(text):
    assert parse(text) is None
    assert route_command(text).intent is not Intent.MARKET_QUOTE


class FakeProvider:
    def __init__(self, quotes_by_symbol=None, listings=(), errors=None):
        self.quotes_by_symbol = quotes_by_symbol or {}
        self.listings = list(listings)
        self.errors = errors or {}
        self.requested: list[tuple[str, str]] = []

    def quote(self, symbol, exchange=""):
        self.requested.append((symbol, exchange))
        if symbol in self.errors:
            raise self.errors[symbol]
        return self.quotes_by_symbol[symbol]

    def search(self, text):
        return self.listings


def _quote(symbol="TSLA", price=411.91, change: float | None = 18.71, percent: float | None = 4.76, open_=True,
           minutes_ago=2, **fields):
    values = {
        "symbol": symbol, "name": fields.pop("name", "Tesla, Inc."), "exchange": fields.pop("exchange", "NASDAQ"),
        "currency": fields.pop("currency", "USD"), "price": price, "previous_close": fields.pop("previous", 393.2),
        "change": change, "percent_change": percent, "market_open": open_, "day": date(2026, 11, 30),
        "updated": datetime.fromtimestamp(NOW.timestamp() - minutes_ago * 60, UTC),
    }
    values.update(fields)
    return Quote(**values)


def test_answer_reports_exactly_the_provider_values():
    provider = FakeProvider({"TSLA": _quote()})
    result = quotes.answer(QuoteRequest("tesla", "Tesla"), provider, now=NOW)
    lines = result.text.splitlines()
    assert lines[0] == "Tesla, Inc. (TSLA · NASDAQ)"
    assert lines[1] == "411.91 USD, up 18.71 USD (+4.76%) from the previous close of 393.20 USD."
    assert lines[2].startswith("Market open · last price ") and lines[2].endswith("(2 min ago)")
    assert "pre-market and after-hours prices are not included" in lines[3]
    assert result.title == "TSLA · NASDAQ"
    assert result.rows[0] == "411.91 USD  ▲ +18.71 (+4.76%)"
    assert provider.requested == [("TSLA", "NASDAQ")]


def test_movement_question_and_closed_market():
    provider = FakeProvider({"NVDA": _quote("NVDA", 176.1, -3.2, -1.78, False, 300, name="NVIDIA Corporation",
                                            previous=179.3, day=date(2026, 11, 27))})
    result = quotes.answer(QuoteRequest("nvidia", "Nvidia", move=True), provider, now=NOW)
    assert "NVIDIA Corporation was down 1.78% at the last close (Fri 27 Nov) (-3.20 USD)." in result.text
    assert "Market closed · last regular-session close Fri 27 Nov" in result.text


def test_old_prices_during_trading_are_flagged_and_missing_changes_are_omitted():
    provider = FakeProvider({"TSLA": _quote(change=None, percent=None, minutes_ago=45)})
    text = quotes.answer(QuoteRequest("tesla", "Tesla"), provider, now=NOW).text
    assert "the data may be delayed for this exchange" in text
    assert "411.91 USD." in text and "up" not in text.split("\n")[1]


def test_unavailable_index_falls_back_to_a_labelled_etf():
    refused = MarketDataError("plan", "plan")
    spy = _quote("SPY", 682.1, 3.4, 0.5, name="SPDR S&P 500 ETF Trust", exchange="NYSE", previous=678.7)
    provider = FakeProvider({"SPY": spy}, errors={"SPX": refused})
    result = quotes.answer(QuoteRequest("s&p 500", "S&P 500"), provider, now=NOW)
    assert "The S&P 500 index level isn't available with your Twelve Data plan" in result.text
    assert "its price is not the index level" in result.text and result.title == "SPY · NYSE"
    nasdaq = FakeProvider(errors={"IXIC": refused})
    with pytest.raises(MarketDataError, match="Nasdaq Composite index level isn't available"):
        quotes.answer(QuoteRequest("nasdaq", "Nasdaq"), nasdaq, now=NOW)


def test_index_levels_are_points_not_currency():
    provider = FakeProvider({"GDAXI": _quote("GDAXI", 24123.4, -51.2, -0.21, name="DAX PERFORMANCE-INDEX",
                                             exchange="XETR", currency="EUR", previous=24174.6)})
    text = quotes.answer(QuoteRequest("dax", "DAX"), provider, now=NOW).text
    assert "24,123.40 points, down 51.20 points (-0.21%)" in text


def test_names_resolve_to_primary_listings_and_ambiguity_asks():
    assert quotes.resolve(QuoteRequest("nvidia", "Nvidia"), FakeProvider()) == Instrument(
        "NVDA", "NVIDIA Corporation", "NASDAQ")
    assert quotes.resolve(QuoteRequest("tsla", "TSLA"), FakeProvider()).symbol == "TSLA"
    assert quotes.resolve(QuoteRequest("rivn", "RIVN"), FakeProvider()).symbol == "RIVN"
    rivian = FakeProvider(listings=[
        Listing("RIV", "Rivian Automotive, Inc.", "XETR", "Common Stock", "Germany", "EUR"),
        Listing("RIVN", "Rivian Automotive, Inc.", "NASDAQ", "Common Stock", "United States", "USD"),
        Listing("RV1", "Rivian Call Warrant", "MTA", "Warrant", "Italy", "EUR"),
    ])
    assert quotes.resolve(QuoteRequest("rivian", "Rivian"), rivian).symbol == "RIVN"
    shared = FakeProvider(listings=[
        Listing("ACME", "Acme Corp", "NYSE", "Common Stock", "United States", "USD"),
        Listing("ACMI", "Acme Industries", "NASDAQ", "Common Stock", "United States", "USD"),
    ])
    with pytest.raises(quotes.Ambiguous, match="Several companies match “Acme”"):
        quotes.resolve(QuoteRequest("acme", "Acme"), shared)
    with pytest.raises(MarketDataError, match="No listed company"):
        quotes.resolve(QuoteRequest("zzzz corp", "Zzzz Corp"), FakeProvider())


# Provider client


def _client(monkeypatch, response=None, error=None, key="secret-key-1234567890"):
    calls = []

    def fetch(url, **options):
        calls.append((url, options))
        if error is not None:
            raise error
        return response

    monkeypatch.setattr("luma.markets.twelve_data.fetch_json", fetch)
    return TwelveData(key), calls


def test_client_sends_the_key_only_in_a_header_and_parses_the_quote(monkeypatch):
    client, calls = _client(monkeypatch, {
        "symbol": "AAPL", "name": "Apple Inc.", "exchange": "NASDAQ", "currency": "USD", "datetime": "2026-11-30",
        "timestamp": 1796049000, "last_quote_at": 1796068260, "close": "354.62", "previous_close": "358.54001",
        "change": "-3.92001", "percent_change": "-1.093325", "is_market_open": True,
    })
    quote = client.quote("AAPL", "NASDAQ")
    url, options = calls[0]
    assert "secret-key" not in url and options["headers"] == {"Authorization": "apikey secret-key-1234567890"}
    assert (quote.price, quote.change, quote.percent_change, quote.market_open) == (354.62, -3.92001, -1.093325, True)
    assert quote.updated == datetime.fromtimestamp(1796068260, UTC)


@pytest.mark.parametrize(("status", "kind"), [(401, "key"), (403, "plan"), (404, "not_found"), (429, "limit"),
                                              (503, "offline")])
def test_client_maps_http_statuses(monkeypatch, status, kind):
    from luma.web.network import HTTPStatusError

    client, _ = _client(monkeypatch, error=HTTPStatusError(status))
    with pytest.raises(MarketDataError) as failure:
        client.quote("TSLA")
    assert failure.value.kind == kind and "secret-key" not in str(failure.value)


def test_client_maps_body_errors_offline_and_missing_prices(monkeypatch):
    from luma.web.network import FetchError, HTTPStatusError

    client, _ = _client(monkeypatch, {"status": "error", "code": 401, "message": "The 'demo' API key is only ..."})
    with pytest.raises(MarketDataError) as failure:
        client.quote("TSLA")
    assert failure.value.kind == "demo"
    demo, _ = _client(monkeypatch, error=HTTPStatusError(401), key="demo")
    with pytest.raises(MarketDataError) as failure:
        demo.quote("TSLA")
    assert failure.value.kind == "demo"
    offline, _ = _client(monkeypatch, error=FetchError("down"))
    with pytest.raises(MarketDataError, match="need an internet connection"):
        offline.quote("TSLA")
    empty, _ = _client(monkeypatch, {"symbol": "TSLA", "close": None})
    with pytest.raises(MarketDataError, match="no price"):
        empty.quote("TSLA")


# Controller and settings


@pytest.fixture
def quote_actions(monkeypatch):
    monkeypatch.setattr(controller, "log_command", lambda **kwargs: None)
    monkeypatch.setattr(controller, "get_interpreter", lambda *args: pytest.fail("no model for quotes"))
    provider = FakeProvider({"TSLA": _quote()})
    monkeypatch.setattr(controller, "TwelveData", lambda key, **options: provider)
    monkeypatch.setattr(controller, "market_key", lambda: "user-key-1234567890")
    application_settings().setValue("online_knowledge_enabled", True)
    return provider


def test_quote_reply_and_card_without_a_model(quote_actions):
    cards, sources = [], []
    reply = controller.process_command("Wie steht die Tesla-Aktie?", source="voice", on_card=cards.append,
                                       on_source=sources.append)
    assert reply.startswith("Tesla, Inc. (TSLA · NASDAQ)")
    assert cards[0].title == "TSLA · NASDAQ" and sources[0].url == "https://twelvedata.com/"


def test_quotes_respect_online_lookup_and_need_a_key(quote_actions, monkeypatch):
    application_settings().setValue("online_knowledge_enabled", False)
    assert "Turn on Online lookup" in controller.process_command("What's Tesla's stock price?")
    assert quote_actions.requested == []
    application_settings().setValue("online_knowledge_enabled", True)
    monkeypatch.setattr(controller, "market_key", lambda: None)
    assert "need your own free Twelve Data API key" in controller.process_command("What's Tesla's stock price?")


def test_provider_failures_are_reported_precisely(quote_actions):
    quote_actions.errors["TSLA"] = MarketDataError("Couldn't reach Twelve Data. Stock quotes need an internet "
                                                   "connection.", "offline")
    outcome = []
    reply = controller.process_command("How much is TSLA trading at?", on_outcome=outcome.append)
    assert reply.startswith("Couldn't reach Twelve Data") and outcome == [False]


def test_market_key_settings(app, monkeypatch):
    from luma.gui import privacy_settings
    from luma.gui.command_center import CommandCenter

    vault: dict[str, str] = {}
    monkeypatch.setattr(privacy_settings, "save_secret", lambda slot, value: vault.__setitem__(slot, value))
    monkeypatch.setattr(privacy_settings, "remove_secret", lambda slot: vault.pop(slot, None))
    center = CommandCenter()
    panel = center.findChild(privacy_settings.PrivacySettings)
    assert panel is not None
    try:
        panel.market_key.setText("short")
        panel._save_market_key()
        assert vault == {} and "exactly as shown" in panel.status.text()
        panel.market_key.setText("abcdef0123456789abcdef0123456789")
        panel._save_market_key()
        assert vault == {"market-data-twelvedata": "abcdef0123456789abcdef0123456789"}
        assert panel.market_key.text() == ""
        panel._remove_market_key()
        assert vault == {}
    finally:
        center.close()
