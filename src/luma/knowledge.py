"""Retrieve narrowly scoped facts from first-party public sources."""

import http.client
import json
import re
import time
from collections.abc import Callable
from contextlib import closing
from dataclasses import dataclass
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
from email.utils import parsedate_to_datetime
from html.parser import HTMLParser
from urllib.parse import urlencode, urlsplit
from xml.etree import ElementTree

PYTHON_DOWNLOADS = "https://www.python.org/downloads/"
ECB_RATES = "https://www.ecb.europa.eu/stats/eurofxref/eurofxref-daily.xml"
ECB_SOURCE = (
    "https://www.ecb.europa.eu/stats/policy_and_exchange_rates/euro_reference_exchange_rates/html/index.en.html"
)
FEDERAL_NEWS = "https://www.newsd.admin.ch/v1/search"
NASA_TECHNOLOGY = "https://www.nasa.gov/technology/feed/"
_SWISS_CIVICS_EN = "https://www.aboutswitzerland.eda.admin.ch/en/political-system"
_SWISS_CIVICS_DE = "https://www.aboutswitzerland.eda.admin.ch/de/politisches-system"
_NASA_ARTICLE = re.compile(r"https://(?:www|science)\.nasa\.gov/(?:[a-z0-9-]+/){2,8}")
_FEDERAL_ARTICLE = re.compile(r"https://www\.admin\.ch/(?:en|de)/newnsb/[a-zA-Z0-9_-]{8,80}")
_FEDERAL_ID = re.compile(r"[a-zA-Z0-9_-]{8,80}")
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
    r"medienmitteilungen|nachrichten|heute|derzeit)\b", re.IGNORECASE,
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
_FEDERAL_REQUEST = re.compile(
    r"\b(?:swiss (?:federal|government) (?:news|press releases)|"
    r"medienmitteilungen des bundes|nachrichten aus der bundesverwaltung)\b", re.IGNORECASE,
)
_NEWS_REQUEST = re.compile(
    r"(?:what(?:'s| is) (?:in the news|the latest news)(?: today)?|what happened in the news today|"
    r"today's news|news today|latest news|was gibt es heute in den nachrichten|nachrichten heute)",
    re.IGNORECASE,
)
_TODAY = re.compile(r"\b(?:today|heute|heutige[nr]?)\b", re.IGNORECASE)
_TECH_NEWS = re.compile(
    r"\b(?:technology news|tech news|nasa technology|technologie[- ]nachrichten|techniknachrichten)\b",
    re.IGNORECASE,
)
_SWISS_CAPITAL_EN = re.compile(
    r"(?:what(?:'s| is) (?:the )?)?(?:capital(?: city)?|federal city) of switzerland", re.IGNORECASE,
)
_SWISS_CAPITAL_DE = re.compile(
    r"(?:(?:was|welche stadt) ist (?:die )?|wie heißt die )?(?:hauptstadt|bundesstadt) der schweiz", re.IGNORECASE,
)

CancelCheck = Callable[[], bool] | None


@dataclass(frozen=True)
class Citation:
    title: str
    url: str
    # Web sources record where and when they were retrieved. Curated sources leave these empty.
    site: str = ""
    published: str = ""
    retrieved: str = ""
    read: bool = True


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


OPEN_METEO_SOURCE = "https://open-meteo.com/en/docs"
TWELVE_DATA_SOURCE = "https://twelvedata.com/"


def trusted_source_url(url: str) -> bool:
    python_origin = "https://www.python.org"
    return (
        url == ECB_SOURCE
        or url in {_SWISS_CIVICS_EN, _SWISS_CIVICS_DE, OPEN_METEO_SOURCE, TWELVE_DATA_SOURCE}
        or url in {_population_link(country) for country in _COUNTRIES}
        or url.startswith(python_origin) and _PYTHON_LINK.fullmatch(url[len(python_origin):]) is not None
        or _FEDERAL_ARTICLE.fullmatch(url) is not None
        or _NASA_ARTICLE.fullmatch(url) is not None
    )


def retrieved_source_url(url: str) -> bool:
    """Accept a web source address recorded by online lookup: public HTTPS without credentials."""
    from luma.web.network import BlockedAddress, validate_url

    try:
        validate_url(url)
    except BlockedAddress:
        return False
    return True


def openable_source(citation: Citation) -> bool:
    return trusted_source_url(citation.url) or bool(citation.retrieved) and retrieved_source_url(citation.url)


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


def _latest_federal_release(
    content: bytes, language: str, start: datetime, end: datetime,
) -> tuple[str, datetime, str] | None:
    payload = json.loads(content)
    if not isinstance(payload, dict) or not isinstance(items := payload.get("items"), list) or len(items) > 5:
        raise SourceDataError("Invalid federal press release list")
    releases: dict[str, tuple[str, datetime, str]] = {}
    for item in items:
        match item:
            case {
                "lang": str(locale), "publishDate": str(posted), "newsCategory": "medienmitteilung",
                "content": {"metadata": {"title": str(title), "language": {"groupId": str(identifier)}}},
            } if locale == language and _FEDERAL_ID.fullmatch(identifier) and len(posted) <= 40:
                published = datetime.fromisoformat(posted)
                title = " ".join(title.split())
                if published.tzinfo is None or not 1 <= len(title) <= 240 or not title.isprintable():
                    continue
                if not start <= published <= end:
                    continue
                release = title, published, identifier
                if identifier in releases and releases[identifier] != release:
                    raise ConflictingSourceData("Conflicting federal press release metadata")
                releases[identifier] = release
    return max(releases.values(), key=lambda release: (release[1], release[2]), default=None)


def _federal_news(today: bool, german: bool, stop_requested: CancelCheck) -> KnowledgeAnswer:
    from PySide6.QtCore import QDateTime, QTimeZone

    language = "de" if german else "en"
    time_zone = QTimeZone(b"Europe/Zurich")
    if not time_zone.isValid():
        raise SourceDataError("Swiss local time is unavailable")
    end = datetime.now(UTC).replace(microsecond=0)
    local_date = QDateTime.fromSecsSinceEpoch(int(end.timestamp()), time_zone).date()
    start_time = local_date.addDays(0 if today else -6).startOfDay(time_zone)
    start = datetime.fromtimestamp(start_time.toSecsSinceEpoch(), UTC)
    params = urlencode({
        "start_date": start.isoformat().replace("+00:00", "Z"),
        "end_date": end.isoformat().replace("+00:00", "Z"),
        "languages": language, "newsCategoryIDs": "medienmitteilung", "limit": 5, "offset": 0,
    })
    latest = _latest_federal_release(_download(f"{FEDERAL_NEWS}?{params}", stop_requested), language, start, end)
    if latest is None:
        period = ("heute" if german else "today") if today else (
            "in den letzten sieben Tagen" if german else "in the last seven days"
        )
        return KnowledgeAnswer(
            f"Der News Service Bund meldet {period} keine passende Medienmitteilung."
            if german else f"The Swiss Federal Administration returned no matching press release {period}."
        )
    title, published, identifier = latest
    local = QDateTime.fromSecsSinceEpoch(int(published.timestamp()), time_zone).toString("yyyy-MM-dd HH:mm t")
    text = (
        f"Jüngste Schweizer Bundesmitteilung im abgefragten Zeitraum\n\n{title}\n"
        f"Veröffentlicht {local}. Die Meldung enthält Angaben zum Ereignis."
        if german else f"Latest Swiss federal press release in the requested period\n\n{title}\n"
        f"Published {local}. See the release for the event details."
    )
    source = "Schweizerische Bundesverwaltung · Medienmitteilung" if german else "Swiss Federal Administration · Press release"
    return KnowledgeAnswer(text, Citation(source, f"https://www.admin.ch/{language}/newnsb/{identifier}"))


def _technology_update(content: bytes, *, now: datetime, today: bool, german: bool) -> KnowledgeAnswer:
    if b"<!DOCTYPE" in content:
        raise SourceDataError("Expected a public RSS feed")
    root = ElementTree.fromstring(content)
    if root.tag != "rss" or root.find("channel") is None:
        raise SourceDataError("Expected a public RSS feed")
    available: dict[str, tuple[datetime, str]] = {}
    for item in root.findall("./channel/item")[:60]:
        url = item.findtext("link", "").strip()
        title = " ".join(item.findtext("title", "").split())
        date_text = item.findtext("pubDate", "").strip()
        if len(url) > 512 or len(date_text) > 60 or not _NASA_ARTICLE.fullmatch(url) or not title:
            continue
        try:
            published = parsedate_to_datetime(date_text)
        except (ValueError, OverflowError):
            continue
        if published.tzinfo is None or not now - timedelta(days=7) <= published <= now:
            continue
        if today and published.astimezone(now.tzinfo).date() != now.date():
            continue
        if url not in available or published > available[url][0]:
            available[url] = (published, title[:190])
    if not available:
        return KnowledgeAnswer(
            "Im Technologie-Feed der NASA gibt es im abgefragten Zeitraum keine passende Meldung."
            if german else "NASA's Technology feed has no qualifying update for the requested period."
        )
    url, (published, title) = max(available.items(), key=lambda item: item[1][0])
    posted = published.astimezone(now.tzinfo).strftime("%Y-%m-%d %H:%M %Z")
    retrieved = now.strftime("%Y-%m-%d %H:%M %Z")
    text = (
        f"NASA-Technologie-Feed\n\n{title}\nVeröffentlicht {posted}. Abgerufen {retrieved}."
        if german else f"NASA Technology feed\n\n{title}\nPublished {posted}. Retrieved {retrieved}."
    )
    return KnowledgeAnswer(text, Citation("NASA", url))


def current_answer(
    question: str, *, enabled: bool, stop_requested: CancelCheck = None, on_lookup: Callable[[], None] | None = None,
) -> KnowledgeAnswer | None:
    statement, concise = re.subn(
        r"[?!]\s*(?:answer with only the city name|nenne nur die stadt)[.!]?\s*$", "", question, flags=re.IGNORECASE,
    )
    statement = statement.strip().rstrip(".!?").replace("’", "'")
    if _SWISS_CAPITAL_EN.fullmatch(statement):
        _check_cancel(stop_requested)
        return KnowledgeAnswer(
            "Bern" if concise else "Bern is Switzerland’s federal city and serves as its de facto capital.",
            Citation("Swiss Federal Department of Foreign Affairs", _SWISS_CIVICS_EN),
        )
    if _SWISS_CAPITAL_DE.fullmatch(statement):
        _check_cancel(stop_requested)
        return KnowledgeAnswer(
            "Bern" if concise else "Bern ist die Bundesstadt der Schweiz und erfüllt die Funktion der Hauptstadt.",
            Citation("Eidgenössisches Departement für auswärtige Angelegenheiten", _SWISS_CIVICS_DE),
        )
    german = _GERMAN.search(question) is not None
    population = _POPULATION.search(question) is not None
    current = _CURRENT.search(question) is not None
    pair = _PAIR.search(question)
    exchange = _EXCHANGE.search(question) is not None and (current or pair is not None)
    news = _FEDERAL_REQUEST.search(question) or _NEWS_REQUEST.fullmatch(question.strip().rstrip("?.!"))
    technology = _TECH_NEWS.search(question)
    if not (population or exchange or current or news or technology):
        return None
    if not enabled:
        return KnowledgeAnswer(
            "Aktuelle Angaben lassen sich offline nicht prüfen. Aktiviere die Online-Abfrage in den Optionen."
            if german else "I cannot verify current information offline. Turn on Online lookup in Options to search the web."
        )

    def download(url: str):
        if on_lookup is not None:
            on_lookup()
        return _download(url, stop_requested)

    try:
        if technology:
            return _technology_update(
                download(NASA_TECHNOLOGY), now=datetime.now().astimezone(),
                today=_TODAY.search(question) is not None, german=german,
            )
        if news:
            if on_lookup is not None:
                on_lookup()
            return _federal_news(_TODAY.search(question) is not None, german, stop_requested)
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
                    return _population(download(url), country, german, year)
        elif exchange:
            if pair:
                base, target = (code.upper() for code in pair.groups())
                if base in _CURRENCIES and target in _CURRENCIES:
                    if _YEAR.search(question) or re.search(r"\b(?:yesterday|gestern)\b", question, re.IGNORECASE):
                        return KnowledgeAnswer(
                            "Die Online-Abfrage unterstützt den jüngsten EZB-Referenzkurs."
                            if german else "Online lookup supports the latest published ECB reference rate."
                        )
                    return _exchange_rate(download(ECB_RATES), base, target, german)
            return KnowledgeAnswer(
                "Nenne zwei Währungscodes, zum Beispiel EUR/CHF."
                if german else "Include two currency codes, such as EUR/CHF."
            )
        elif _PYTHON.search(question) and _RELEASE.search(question):
            return _python_release(download(PYTHON_DOWNLOADS), german)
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
    # Other current questions go to the general web lookup.
    return None
