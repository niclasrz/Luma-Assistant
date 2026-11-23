"""Retrieve narrowly scoped facts from first-party public sources."""

import http.client
import json
import re
import time
from collections.abc import Callable
from contextlib import closing
from dataclasses import dataclass
from datetime import date
from decimal import Decimal
from html.parser import HTMLParser
from urllib.parse import urlsplit
from xml.etree import ElementTree

PYTHON_DOWNLOADS = "https://www.python.org/downloads/"
ECB_RATES = "https://www.ecb.europa.eu/stats/eurofxref/eurofxref-daily.xml"
ECB_SOURCE = (
    "https://www.ecb.europa.eu/stats/policy_and_exchange_rates/euro_reference_exchange_rates/html/index.en.html"
)
_POPULATION_INDICATOR = "SP.POP.TOTL"
_COUNTRIES = {
    "CHE": ("Switzerland", "Schweiz"),
    "DEU": ("Germany", "Deutschland"),
    "AUT": ("Austria", "Österreich"),
    "FRA": ("France", "Frankreich"),
    "GBR": ("United Kingdom", "Vereinigtes Königreich"),
    "USA": ("United States", "Vereinigte Staaten"),
}
_COUNTRY_LOCATIONS = {"CHE": "CH", "DEU": "DE", "AUT": "AT", "FRA": "FR", "GBR": "GB", "USA": "US"}
_MAX_RESPONSE = 512 * 1024
_PYTHON_LINK = re.compile(r"/downloads/release/python-([0-9]{3,7})/")
_PYTHON_VERSION = re.compile(r"Python ([0-9]{1,2})\.([0-9]{1,2})\.([0-9]{1,3})")
_RATE_FEED_NAMESPACE = "{http://www.ecb.int/vocabulary/2002-08-01/eurofxref}"
_CURRENCIES = frozenset({
    "EUR", "USD", "JPY", "CZK", "DKK", "GBP", "HUF", "PLN", "RON", "SEK", "CHF", "ISK", "NOK", "TRY",
    "AUD", "BRL", "CAD", "CNY", "HKD", "IDR", "ILS", "INR", "KRW", "MXN", "MYR", "NZD", "PHP", "SGD", "THB", "ZAR",
})
_PAIR = re.compile(r"\b([a-z]{3})\s*(?:/|→|\b(?:in|to|into|zu|gegen)\b)\s*([a-z]{3})\b", re.IGNORECASE)
_GERMAN = re.compile(
    r"\b(?:wie|welche[nr]?|aktuell\w*|neuste\w*|neueste\w*|einwohner\w*|wechselkurs\w*|"
    r"nachrichten|heute|derzeit)\b", re.IGNORECASE,
)
_CURRENT = re.compile(
    r"\b(?:latest|newest|currently|today(?:'s)?|right now|current (?:version|release|population|exchange|price)|"
    r"recent news|live score|breaking news|"
    r"stock price|aktuell\w*|neueste\w*|neuste\w*|heute|derzeit|börsenkurs\w*)\b", re.IGNORECASE,
)
_POPULATION = re.compile(r"\b(?:current population|population (?:of|in)|einwohnerzahl|wie viele einwohner)\b", re.IGNORECASE)
_EXCHANGE = re.compile(r"\b(?:exchange rates?|wechselkurs\w*)\b", re.IGNORECASE)
_PYTHON = re.compile(r"\bpython\b", re.IGNORECASE)
_RELEASE = re.compile(r"\b(?:version|release|released|veröffentlicht\w*)\b", re.IGNORECASE)
_MONTHS = dict(zip(["Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec"], range(1, 13), strict=True))
_RELEASE_DATE = re.compile(r"([A-Z][a-z]{2,3})\.? ([0-9]{1,2}), ([0-9]{4})")
_YEAR = re.compile(r"\b(?:19|20)[0-9]{2}\b")

CancelCheck = Callable[[], bool] | None


@dataclass(frozen=True)
class Citation:
    title: str
    url: str


@dataclass(frozen=True)
class KnowledgeAnswer:
    text: str
    citation: Citation | None = None


class SourceDataError(ValueError):
    """The source did not provide a usable observation."""


class ConflictingSourceData(SourceDataError):
    """The source gave incompatible values for the same observation."""


def _population_link(country: str) -> str:
    return f"https://data.worldbank.org/indicator/{_POPULATION_INDICATOR}?locations={_COUNTRY_LOCATIONS[country]}"


def trusted_source_url(url: str) -> bool:
    python_origin = "https://www.python.org"
    return (
        url == ECB_SOURCE
        or url in {_population_link(country) for country in _COUNTRIES}
        or url.startswith(python_origin) and _PYTHON_LINK.fullmatch(url[len(python_origin):]) is not None
    )


def _check_cancel(stop_requested: CancelCheck) -> None:
    if stop_requested is not None and stop_requested():
        raise InterruptedError("Online lookup cancelled.")


def _download(url: str, stop_requested: CancelCheck) -> bytes:
    """Request only the provider URL already constructed by the lookup."""
    _check_cancel(stop_requested)
    parsed = urlsplit(url)
    if parsed.hostname is None:
        raise SourceDataError("Missing provider host")
    path = parsed.path + ("?" + parsed.query if parsed.query else "")
    deadline = time.monotonic() + 8
    with closing(http.client.HTTPSConnection(parsed.hostname, timeout=3)) as connection:
        connection.request("GET", path, headers={
            "Accept-Encoding": "identity",
            "User-Agent": "Luma-Assistant",
        })
        with connection.getresponse() as response:
            if response.status != 200:
                raise SourceDataError("Provider did not return an observation")
            content = bytearray()
            while True:
                _check_cancel(stop_requested)
                if time.monotonic() > deadline:
                    raise TimeoutError("Online lookup timed out")
                chunk = response.read1(8192)
                if not chunk:
                    return bytes(content)
                content.extend(chunk)
                if len(content) > _MAX_RESPONSE:
                    raise SourceDataError("Provider response too large")


def _population(content: bytes, country: str, german: bool, requested_year: str | None) -> KnowledgeAnswer:
    payload = json.loads(content)
    if not isinstance(payload, list) or len(payload) != 2 or not isinstance(payload[1], list):
        raise SourceDataError("Invalid World Bank response")
    observations: dict[int, set[int]] = {}
    for record in payload[1]:
        if not isinstance(record, dict) or record.get("countryiso3code") != country:
            continue
        indicator = record.get("indicator")
        if not isinstance(indicator, dict) or indicator.get("id") != _POPULATION_INDICATOR:
            continue
        year, value = record.get("date"), record.get("value")
        if (isinstance(year, str) and re.fullmatch(r"(?:19|20)[0-9]{2}", year)
                and (requested_year is None or year == requested_year)
                and type(value) is int and 0 < value <= 10_000_000_000):
            observations.setdefault(int(year), set()).add(value)
    if not observations:
        raise SourceDataError("Population unavailable")
    year = max(observations)
    if len(observations[year]) != 1:
        raise ConflictingSourceData("Conflicting population estimates")
    value = f"{next(iter(observations[year])):,}"
    name = _COUNTRIES[country][int(german)]
    text = (
        f"{name} hatte laut der Weltbank im Jahr {year} geschätzt {value.replace(',', '’')} Einwohner."
        if german else f"The World Bank estimates the population of {name} at {value} in {year}."
    )
    return KnowledgeAnswer(text, Citation("World Bank · Population, total", _population_link(country)))


def _exchange_rate(content: bytes, base: str, target: str, german: bool) -> KnowledgeAnswer:
    xml = content.decode("utf-8")
    if re.search(r"<!\s*(?:DOCTYPE|ENTITY)", xml, re.IGNORECASE):
        raise SourceDataError("Unsupported XML declaration")
    root = ElementTree.fromstring(xml)
    day_tags = [tag for tag in root.iter(f"{_RATE_FEED_NAMESPACE}Cube") if "time" in tag.attrib]
    if len(day_tags) != 1:
        raise SourceDataError("Missing or ambiguous ECB reference date")
    day = date.fromisoformat(day_tags[0].attrib["time"])
    rates = {"EUR": Decimal(1)}
    for entry in day_tags[0].findall(f"{_RATE_FEED_NAMESPACE}Cube"):
        currency, value = entry.get("currency"), entry.get("rate", "")
        if currency not in _CURRENCIES or not re.fullmatch(r"[0-9]{1,8}(?:\.[0-9]{1,12})?", value):
            continue
        rate = Decimal(value)
        if currency in rates and rates[currency] != rate:
            raise ConflictingSourceData("Conflicting ECB reference rates")
        if rate > 0:
            rates[currency] = rate
    if base not in rates or target not in rates:
        raise SourceDataError("Currency missing from ECB rates")
    rate = f"{rates[target] / rates[base]:.6g}"
    text = (
        f"EZB-Referenzkurs vom {day.isoformat()}: 1 {base} ≈ {rate.replace('.', ',')} {target}."
        if german else f"ECB reference rate on {day.isoformat()}: 1 {base} ≈ {rate} {target}."
    )
    return KnowledgeAnswer(text, Citation("European Central Bank · Reference exchange rates", ECB_SOURCE))


class _PythonReleaseIndex(HTMLParser):
    def __init__(self) -> None:
        super().__init__()
        self.releases: dict[tuple[int, ...], set[date]] = {}
        self._field = ""
        self._text: list[str] = []
        self._link = ""
        self._version: tuple[int, ...] | None = None

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        attributes = dict(attrs)
        classes = (attributes.get("class") or "").split()
        if tag == "span" and "release-number" in classes:
            self._field, self._link, self._version = "number", "", None
            self._text.clear()
        elif tag == "span" and "release-date" in classes:
            self._field = "date"
            self._text.clear()
        elif tag == "a" and self._field == "number":
            self._link = attributes.get("href") or ""

    def handle_data(self, data: str) -> None:
        if self._field:
            self._text.append(data)

    def handle_endtag(self, tag: str) -> None:
        if tag != "span" or not self._field:
            return
        value = "".join(self._text).strip()
        if self._field == "number":
            version = _PYTHON_VERSION.fullmatch(value)
            link = _PYTHON_LINK.fullmatch(self._link)
            if version and link and link[1] == "".join(version.groups()):
                self._version = tuple(int(part) for part in version.groups())
        elif self._version is not None:
            matched = _RELEASE_DATE.fullmatch(value)
            if matched and matched[1][:3] in _MONTHS:
                release = date(int(matched[3]), _MONTHS[matched[1][:3]], int(matched[2]))
                self.releases.setdefault(self._version, set()).add(release)
            self._version = None
        self._field = ""


def _python_release(content: bytes, german: bool) -> KnowledgeAnswer:
    index = _PythonReleaseIndex()
    index.feed(content.decode("utf-8"))
    index.close()
    if not index.releases:
        raise SourceDataError("Python stable releases unavailable")
    version = max(index.releases)
    dates = index.releases[version]
    if len(dates) != 1:
        raise ConflictingSourceData("Conflicting Python release dates")
    released = dates.pop().isoformat()
    number = ".".join(map(str, version))
    slug = "".join(map(str, version))
    text = (
        f"Python {number} ist laut python.org die neueste stabile Version. Veröffentlichung am {released}."
        if german else f"Python.org lists Python {number} as the latest stable release, published on {released}."
    )
    return KnowledgeAnswer(text, Citation("Python Software Foundation", f"https://www.python.org/downloads/release/python-{slug}/"))


def current_answer(question: str, *, enabled: bool, stop_requested: CancelCheck = None) -> KnowledgeAnswer | None:
    german = _GERMAN.search(question) is not None
    population = _POPULATION.search(question) is not None
    current = _CURRENT.search(question) is not None
    pair = _PAIR.search(question)
    exchange = _EXCHANGE.search(question) is not None and (current or pair is not None)
    if not (population or exchange or current):
        return None
    if not enabled:
        return KnowledgeAnswer(
            "Aktuelle Angaben lassen sich offline nicht prüfen. Aktiviere die Online-Abfrage für unterstützte Themen."
            if german else "I cannot verify current information offline. Enable online lookup for supported topics."
        )
    try:
        if population:
            for country, names in _COUNTRIES.items():
                if any(re.search(rf"\b{re.escape(name)}\b", question, re.IGNORECASE) for name in names):
                    match = _YEAR.search(question)
                    year = match[0] if match is not None else None
                    series = f"date={year}" if year is not None else "mrnev=1"
                    url = (
                        f"https://api.worldbank.org/v2/country/{country}/indicator/"
                        f"{_POPULATION_INDICATOR}?format=json&{series}"
                    )
                    return _population(_download(url, stop_requested), country, german, year)
        elif exchange:
            if pair:
                base, target = (code.upper() for code in pair.groups())
                if base in _CURRENCIES and target in _CURRENCIES:
                    if _YEAR.search(question) or re.search(r"\b(?:yesterday|gestern)\b", question, re.IGNORECASE):
                        return KnowledgeAnswer(
                            "Die Online-Abfrage unterstützt den jüngsten EZB-Referenzkurs."
                            if german else "Online lookup supports the latest published ECB reference rate."
                        )
                    return _exchange_rate(_download(ECB_RATES, stop_requested), base, target, german)
            return KnowledgeAnswer(
                "Nenne zwei Währungscodes, zum Beispiel EUR/CHF."
                if german else "Include two currency codes, such as EUR/CHF."
            )
        elif _PYTHON.search(question) and _RELEASE.search(question):
            return _python_release(_download(PYTHON_DOWNLOADS, stop_requested), german)
    except InterruptedError:
        raise
    except ConflictingSourceData:
        return KnowledgeAnswer(
            "Die Quelle liefert widersprüchliche Angaben."
            if german else "The source returned conflicting information. I could not verify an answer."
        )
    except (OSError, http.client.HTTPException, ValueError, ElementTree.ParseError):
        return KnowledgeAnswer(
            "Die Quelle ist gerade nicht verfügbar oder liefert keine gültigen Daten."
            if german else "The source is unavailable or did not provide usable data. Try again later."
        )
    return KnowledgeAnswer(
        "Die Online-Abfrage deckt ausgewählte Länder, EZB-Wechselkurse und Python-Versionen ab."
        if german else "Online lookup covers selected countries’ populations, ECB exchange rates, and Python releases."
    )
