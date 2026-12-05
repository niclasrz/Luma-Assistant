"""Primary listings for widely followed companies and indices.

Provider name search ranks warrants and foreign receipts above the main listing for
names such as "Nvidia", so common names resolve here first and deterministically.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from unicodedata import category, normalize


@dataclass(frozen=True)
class Instrument:
    symbol: str
    name: str
    exchange: str = ""
    kind: str = "stock"  # stock, index or etf
    note: str = ""
    # A clearly labelled fund that tracks an index, used only when the index itself is unavailable.
    proxy: Instrument | None = None


def key(text: str) -> str:
    """Case-, accent- and punctuation-insensitive form of a name."""
    folded = normalize("NFKD", text.casefold().replace("ß", "ss"))
    folded = "".join(char for char in folded if category(char) != "Mn")
    folded = folded.replace("&", " and ")
    return " ".join(re.findall(r"[a-z0-9]+", folded))


_SPY = Instrument("SPY", "SPDR S&P 500 ETF Trust", "NYSE", "etf", "an exchange-traded fund that tracks the S&P 500")
_DIA = Instrument("DIA", "SPDR Dow Jones Industrial Average ETF Trust", "NYSE", "etf",
                  "an exchange-traded fund that tracks the Dow Jones Industrial Average")
_QQQ = Instrument("QQQ", "Invesco QQQ Trust", "NASDAQ", "etf", "an exchange-traded fund that tracks the Nasdaq-100")

_ENTRIES: tuple[tuple[Instrument, tuple[str, ...]], ...] = (
    # Indices
    (Instrument("SPX", "S&P 500", kind="index", proxy=_SPY), ("s&p 500", "s&p", "sp500", "sp 500", "s and p 500",
                                                            "s and p", "standard and poor's 500")),
    (Instrument("DJI", "Dow Jones Industrial Average", kind="index", proxy=_DIA), ("dow jones", "dow", "the dow",
                                                                                  "dow jones industrial average")),
    (Instrument("IXIC", "Nasdaq Composite", kind="index"), ("nasdaq", "nasdaq composite")),
    (Instrument("NDX", "Nasdaq-100", kind="index", proxy=_QQQ), ("nasdaq 100", "nasdaq-100")),
    (Instrument("GDAXI", "DAX", "XETR", "index"), ("dax", "dax index", "dax 40")),
    (Instrument("FTSE", "FTSE 100", "LSE", "index"), ("ftse", "ftse 100")),
    (Instrument("N225", "Nikkei 225", "JPX", "index"), ("nikkei", "nikkei 225")),
    (Instrument("STOXX50E", "Euro Stoxx 50", "SIX", "index"), ("euro stoxx 50", "eurostoxx 50", "euro stoxx")),
    (Instrument("SSMI", "Swiss Market Index", "SIX", "index"), ("smi", "swiss market index")),
    # United States
    (Instrument("TSLA", "Tesla, Inc.", "NASDAQ"), ("tesla",)),
    (Instrument("AAPL", "Apple Inc.", "NASDAQ"), ("apple",)),
    (Instrument("NVDA", "NVIDIA Corporation", "NASDAQ"), ("nvidia",)),
    (Instrument("MSFT", "Microsoft Corporation", "NASDAQ"), ("microsoft",)),
    (Instrument("AMZN", "Amazon.com, Inc.", "NASDAQ"), ("amazon",)),
    (Instrument("GOOGL", "Alphabet Inc. Class A", "NASDAQ", note="Alphabet also trades as GOOG (Class C)."),
     ("alphabet", "google")),
    (Instrument("META", "Meta Platforms, Inc.", "NASDAQ"), ("meta", "meta platforms", "facebook")),
    (Instrument("NFLX", "Netflix, Inc.", "NASDAQ"), ("netflix",)),
    (Instrument("AMD", "Advanced Micro Devices, Inc.", "NASDAQ"), ("amd", "advanced micro devices")),
    (Instrument("INTC", "Intel Corporation", "NASDAQ"), ("intel",)),
    (Instrument("AVGO", "Broadcom Inc.", "NASDAQ"), ("broadcom",)),
    (Instrument("ADBE", "Adobe Inc.", "NASDAQ"), ("adobe",)),
    (Instrument("CSCO", "Cisco Systems, Inc.", "NASDAQ"), ("cisco",)),
    (Instrument("COST", "Costco Wholesale Corporation", "NASDAQ"), ("costco",)),
    (Instrument("PEP", "PepsiCo, Inc.", "NASDAQ"), ("pepsi", "pepsico")),
    (Instrument("ASML", "ASML Holding N.V.", "NASDAQ", note="Also listed in Amsterdam as ASML."), ("asml",)),
    (Instrument("PLTR", "Palantir Technologies Inc.", "NASDAQ"), ("palantir",)),
    (Instrument("COIN", "Coinbase Global, Inc.", "NASDAQ"), ("coinbase",)),
    (Instrument("ABNB", "Airbnb, Inc.", "NASDAQ"), ("airbnb",)),
    (Instrument("IBM", "International Business Machines Corporation", "NYSE"), ("ibm",)),
    (Instrument("ORCL", "Oracle Corporation", "NYSE"), ("oracle",)),
    (Instrument("CRM", "Salesforce, Inc.", "NYSE"), ("salesforce",)),
    (Instrument("KO", "The Coca-Cola Company", "NYSE"), ("coca cola", "coca-cola", "coke")),
    (Instrument("MCD", "McDonald's Corporation", "NYSE"), ("mcdonald's", "mcdonalds")),
    (Instrument("DIS", "The Walt Disney Company", "NYSE"), ("disney", "walt disney")),
    (Instrument("NKE", "NIKE, Inc.", "NYSE"), ("nike",)),
    (Instrument("BA", "The Boeing Company", "NYSE"), ("boeing",)),
    (Instrument("JPM", "JPMorgan Chase & Co.", "NYSE"), ("jpmorgan", "jp morgan", "jpmorgan chase")),
    (Instrument("V", "Visa Inc.", "NYSE"), ("visa",)),
    (Instrument("MA", "Mastercard Incorporated", "NYSE"), ("mastercard",)),
    (Instrument("BRK.B", "Berkshire Hathaway Inc. Class B", "NYSE", note="Class A trades as BRK.A."),
     ("berkshire", "berkshire hathaway")),
    (Instrument("WMT", "Walmart Inc.", "NYSE"), ("walmart",)),
    (Instrument("XOM", "Exxon Mobil Corporation", "NYSE"), ("exxon", "exxonmobil", "exxon mobil")),
    (Instrument("PFE", "Pfizer Inc.", "NYSE"), ("pfizer",)),
    (Instrument("JNJ", "Johnson & Johnson", "NYSE"), ("johnson & johnson", "johnson and johnson")),
    (Instrument("UBER", "Uber Technologies, Inc.", "NYSE"), ("uber",)),
    (Instrument("SPOT", "Spotify Technology S.A.", "NYSE"), ("spotify",)),
    (Instrument("SHOP", "Shopify Inc.", "NASDAQ"), ("shopify",)),
    (Instrument("TSM", "Taiwan Semiconductor Manufacturing Company Limited", "NYSE",
                note="This is the US-listed depositary receipt."), ("tsmc", "taiwan semiconductor")),
    # Germany (Xetra)
    (Instrument("SAP", "SAP SE", "XETR"), ("sap",)),
    (Instrument("SIE", "Siemens AG", "XETR"), ("siemens",)),
    (Instrument("VOW3", "Volkswagen AG Vz.", "XETR"), ("volkswagen", "vw")),
    (Instrument("BMW", "Bayerische Motoren Werke AG", "XETR"), ("bmw",)),
    (Instrument("MBG", "Mercedes-Benz Group AG", "XETR"), ("mercedes", "mercedes-benz", "mercedes benz")),
    (Instrument("ALV", "Allianz SE", "XETR"), ("allianz",)),
    (Instrument("DBK", "Deutsche Bank AG", "XETR"), ("deutsche bank",)),
    (Instrument("ADS", "adidas AG", "XETR"), ("adidas",)),
    # Switzerland (SIX)
    (Instrument("NESN", "Nestlé S.A.", "SIX"), ("nestle", "nestlé")),
    (Instrument("NOVN", "Novartis AG", "SIX"), ("novartis",)),
    (Instrument("ROG", "Roche Holding AG", "SIX"), ("roche",)),
    (Instrument("UBSG", "UBS Group AG", "SIX"), ("ubs",)),
    (Instrument("ZURN", "Zurich Insurance Group AG", "SIX"), ("zurich insurance",)),
    (Instrument("ABBN", "ABB Ltd", "SIX"), ("abb",)),
    (Instrument("LOGN", "Logitech International S.A.", "SIX"), ("logitech",)),
)

_BY_NAME = {key(name): instrument for instrument, names in _ENTRIES for name in names}
_BY_SYMBOL = {instrument.symbol: instrument for instrument, _names in _ENTRIES}
INDEX_NAMES = tuple(sorted((name for instrument, names in _ENTRIES if instrument.kind == "index" for name in names),
                           key=len, reverse=True))


def known(text: str) -> Instrument | None:
    return _BY_NAME.get(key(text))


def by_symbol(symbol: str) -> Instrument | None:
    return _BY_SYMBOL.get(symbol.upper())
