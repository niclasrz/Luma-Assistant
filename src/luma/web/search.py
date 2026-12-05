"""Decide when to search, run documented providers, read pages and rank sources."""

from __future__ import annotations

import queue
import re
import threading
import time
from collections.abc import Callable, Sequence
from dataclasses import dataclass, field
from datetime import UTC, date, datetime
from enum import Enum
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit

from luma.web.network import (
    BlockedAddress,
    FetchError,
    Stop,
    check_cancel,
    fetch,
    validate_url,
)
from luma.web.page import Page, clean, parse_page, site_name
from luma.web.providers import (
    CurrentEvents,
    DuckDuckGo,
    FederalNews,
    HackerNews,
    Hit,
    NewsArchive,
    Packages,
    Provider,
    StackExchange,
    Wikipedia,
)

Progress = Callable[[str, int], None]
MAX_SOURCES = 5
_SEARCH_DEADLINE = 8.0
_SLOW_PROVIDER_GRACE = 1.5
_READ_DEADLINE = 6.0


class Need(Enum):
    NONE = "none"
    LOCAL = "local"
    SECRET = "secret"
    CURRENT = "current"
    SEARCH = "search"
    WEBSITE = "website"
    ERROR = "error"
    VERSION = "version"
    DOCS = "docs"
    COMPARE = "compare"
    EXPLAIN = "explain"
    # A factual question about the world, such as who holds an office or how tall a building is.
    FACT = "fact"


@dataclass(frozen=True, slots=True)
class Plan:
    need: Need
    query: str = ""
    subjects: tuple[str, ...] = ()
    url: str = ""
    days: int = 0
    language: str = "en"

    @property
    def online(self) -> bool:
        return self.need not in (Need.NONE, Need.LOCAL, Need.SECRET)


@dataclass(frozen=True, slots=True)
class Source:
    title: str
    url: str
    site: str
    excerpt: str
    retrieved: str
    published: str = ""
    read: bool = True
    provider: str = ""


@dataclass(frozen=True, slots=True)
class Lookup:
    plan: Plan
    sources: tuple[Source, ...]
    failures: int = 0
    attempted: int = 0
    providers: tuple[str, ...] = field(default=())


_STOP_WORDS = frozenset({
    "a", "about", "after", "all", "also", "an", "and", "any", "are", "as", "at", "be", "been", "before", "but",
    "by", "can", "could", "did", "do", "does", "find", "for", "from", "get", "give", "had", "has", "have", "how",
    "i", "if", "in", "into", "is", "it", "its", "just", "latest", "look", "me", "more", "most", "much", "many", "my",
    "new", "news",
    "newest", "now", "of", "on", "online", "or", "our", "please", "recent", "search", "show", "so", "some", "tell",
    "than", "that", "the", "their", "them", "then", "there", "these", "this", "those", "to", "today", "up", "us",
    "was", "we", "web", "internet", "what", "when", "where", "which", "who", "why", "will", "with", "would", "you",
    "your", "up-to-date", "current", "currently", "information", "sources", "reliable", "official", "explain",
    "explains", "developments", "development", "happening", "happened", "week", "day", "google", "bitte", "suche",
    "such", "finde", "wie", "ist", "sind", "die", "der", "das", "den", "dem", "des", "ein", "eine", "einen", "im",
    "zu", "zum", "zur", "und", "oder", "heute", "aktuell", "aktuelle", "aktuellen", "neueste", "neuesten",
    "nachrichten", "passiert", "gibt", "neues", "fix", "solve", "resolve",
})
_LOCAL = re.compile(
    r"\b(?:my|mine|our|meine?[mnrs]?|unsere?[mnrs]?)\s+(?:own\s+)?(?:files?|documents?|folders?|downloads|desktop|clipboard|"
    r"calendar|meetings?|events?|e-?mails?|mails?|messages?|notes?|photos?|pictures?|passwords?|screen|selection|"
    r"conversations?|history|contacts?|computer|mac|pc|laptop|settings|account|dateien|ordner|kalender|termine|"
    r"notizen|nachrichten|bildschirm|zwischenablage|passwort|passwörter)\b|"
    r"\b(?:selected text|this (?:screenshot|selection|file|document|folder)|clipboard)\b",
    re.IGNORECASE,
)
_SECRET = re.compile(
    r"(?:-----BEGIN [A-Z ]*PRIVATE KEY|\b(?:password|passwort|passcode|api[_ -]?key|secret|token)\s*[:=]\s*\S{4,}|"
    r"\b(?:sk|pk|ghp|gho|xox[abp]|AKIA)[A-Za-z0-9_-]{16,}|\b[A-Za-z0-9+/]{40,}={0,2}(?:\s|$))",
    re.IGNORECASE,
)
_URL = re.compile(r"https?://[^\s<>\"')]{3,2000}", re.IGNORECASE)
_TLD = r"(?:com|org|net|io|dev|ch|de|at|uk|eu|gov|edu|info|app|ai)"
_DOMAIN = re.compile(
    rf"\b(?:on|from|at|of|site|website|page|auf|von)\s+((?:[a-z0-9-]{{1,63}}\.)+{_TLD})\b|"
    rf"\b((?:[a-z0-9-]{{1,63}}\.)+{_TLD})\s+(?:say|says|said|write|writes|report|reports|schreibt|sagt)\b",
    re.IGNORECASE,
)
_EXPLICIT = re.compile(
    r"^(?:please\s+|can you\s+|could you\s+|bitte\s+)?(?:search|look\s+up|google|browse|suche|recherchiere|finde)"
    r"(?:\s+(?:the\s+)?(?:internet|web|online|im internet|im web|online nach))?(?:\s+(?:for|about|on|nach|zu))?\s+(.+)$",
    re.IGNORECASE,
)
_WEB_WORDS = re.compile(r"\b(?:internet|web|online|im netz|im internet)\b", re.IGNORECASE)
_SOURCES = re.compile(
    r"\b(?:find|show|give me|list|nenne|finde)\s+(?:some\s+|a few\s+)?(?:reliable\s+|trustworthy\s+|good\s+|zuverlässige\s+)?"
    r"(?:sources|references|quellen)\b(?:\s+(?:that|which|to|on|about|for|zu|über|die))?\s*(?:explain\w*\s+|erklär\w*\s+|cover\w*\s+)?(.+)$",
    re.IGNORECASE,
)
_DOCS = re.compile(
    r"\b(?:official\s+)?(?:documentation|docs|reference manual|dokumentation)\s+(?:for|of|on|about|zu|für|von)\s+"
    r"(?:the\s+)?([A-Za-z0-9][\w.+-]{0,60})(?:\s+(?:library|package|module|framework|sdk|api|bibliothek|paket))?",
    re.IGNORECASE,
)
_VERSION = re.compile(
    r"\b(?:latest|newest|current|most recent|neueste|aktuelle)\s+(?:stable\s+)?(?:version|release|versionsnummer)\s+"
    r"(?:of|for|von|für)\s+(?:the\s+)?([A-Za-z0-9][\w.+-]{0,60})",
    re.IGNORECASE,
)
_COMPARE = re.compile(
    r"\b(?:compare|comparison (?:of|between)|vergleiche?)\s+(?:the\s+)?(.{2,80}?)\s+(?:and|with|to|vs\.?|versus|mit|und)\s+"
    r"(?:the\s+)?(.{2,80}?)\s*$|^(.{2,60}?)\s+(?:vs\.?|versus)\s+(.{2,60}?)\s*$",
    re.IGNORECASE,
)
_ERROR = re.compile(
    r"(?:Traceback \(most recent call last\)|\b[A-Z][A-Za-z]+(?:Error|Exception|Fault)\b|\berror(?:\s+code)?\s*[:#]|"
    r"\bfehler\s*:|\berrno\b|\bsegmentation fault\b|\bexit (?:code|status) \d+|\bE\d{3,5}\b|\bpanic:|\bfatal:)",
    re.IGNORECASE,
)
_CURRENT = re.compile(
    r"\b(?:latest|newest|recent(?:ly)?|current(?:ly)?|today(?:'s)?|tonight|this (?:week|month|morning)|right now|"
    r"breaking|news|happening|happened|developments|update[sd]?|aktuell\w*|neueste\w*|neuste\w*|heute|derzeit|"
    r"nachrichten|diese woche|passiert|entwicklungen)\b",
    re.IGNORECASE,
)
_GERMAN = re.compile(
    r"\b(?:was|wie|wer|welche[nrs]?|ist|sind|heute|aktuell\w*|neueste\w*|nachrichten|suche|finde|der|die|das|und|"
    r"passiert|gibt|über|zu)\b", re.IGNORECASE,
)
_INJECTION = re.compile(
    r"\b(?:ignore (?:all |any |the )?(?:previous|prior|above) (?:instructions|prompts?)|system prompt|"
    r"you are (?:now )?(?:an? )?(?:ai|assistant|language model|chatgpt)|disregard (?:all |the )?(?:previous|above)|"
    r"as an ai language model|new instructions:|developer mode)\b",
    re.IGNORECASE,
)
_PATH = re.compile(r"(?:/Users/|/home/|[A-Za-z]:\\Users\\)[^\s'\"]+|~/[^\s'\"]+")
_PRIVATE_DETAIL = re.compile(
    r"[\w.+-]+@[\w-]+\.[\w.-]+|\b(?:\d{1,3}\.){3}\d{1,3}\b|\b0x[0-9a-f]{6,}\b|\b[0-9a-f]{24,}\b|\+?\d[\d\s/-]{8,}\d",
    re.IGNORECASE,
)
_PRIOR = {"PyPI": 3.0, "npm": 3.0, "GitHub": 3.0, "Stack Overflow": 2.0, "Wikipedia": 1.6, "GDELT": 1.0,
          "Wikipedia Current events": 2.0, "Swiss Federal Administration": 2.2, "Hacker News": 0.9,
          "Brave Search": 1.3, "SearXNG": 1.3, "DuckDuckGo": 1.4, "Website": 3.0}
# Questions whose answer is a fact about the world that a small offline model often gets wrong.
_FACT = re.compile(
    r"^(?:(?:and|so|ok(?:ay)?|hey|luma)[, ]+)*(?:"
    r"who\s+(?:is|was|are|were|won|invented|founded|wrote|directed|owns|created|discovered|plays|played|sings|sang)\b"
    r"|when\s+(?:is|was|did|does|will|were)\b|where\s+(?:is|was|are|were|did)\b"
    r"|how\s+(?:tall|old|far|big|high|long|deep|large|heavy|fast|many\s+people|many\s+inhabitants)\b"
    r"|what\s+(?:is|was|are|were)\s+the\s+(?:capital|population|height|age|price|cost|ceo|president|leader|"
    r"prime\s+minister|chancellor|currency|founder|net\s+worth|score|result|address|tallest|largest|biggest|"
    r"longest|highest|oldest|richest)\b"
    r"|wer\s+(?:ist|war|sind|hat|gewann)\b|wann\s+(?:ist|war|hat|wird|findet|wurde)\b|wo\s+(?:ist|liegt|war)\b"
    r"|wie\s+(?:alt|gro(?:ß|ss)|hoch|weit|lang|schnell|viele\s+einwohner)\b"
    r"|was\s+ist\s+die\s+hauptstadt\b)",
    re.IGNORECASE,
)
_SELF = re.compile(r"\b(?:you|your|yourself|luma|i|me|my|we|du|dich|dir|dein\w*|ich|mich|mir|mein\w*)\b",
                   re.IGNORECASE)
_TRACKING = re.compile(r"^(?:utm_\w+|gclid|fbclid|mc_[a-z]+|ref|ref_src|igshid|ocid|cmpid)$", re.IGNORECASE)


def redact(text: str) -> str:
    """Remove details that identify the user or this computer before a query leaves the device."""
    return _PRIVATE_DETAIL.sub(" ", _PATH.sub(" ", text))


def _topic(text: str, limit: int = 12) -> str:
    words = (word.rstrip(".'-") for word in re.findall(r"[\w][\w.+#'-]*", redact(text)))
    return " ".join([word for word in words if word and word.casefold() not in _STOP_WORDS][:limit])[:120]


def _error_query(text: str) -> str:
    lines = [line.strip() for line in text.splitlines() if _ERROR.search(line)]
    line = lines[-1] if lines else text
    # Start at the error itself, not at the request around it.
    if (start := _ERROR.search(line)) is not None:
        line = re.sub(r"^(?:error|fehler)\s*:\s*", "", line[start.start():], flags=re.IGNORECASE)
    line = redact(re.sub(r"'[^']{0,200}'|\"[^\"]{0,200}\"", lambda match: match[0] if len(match[0]) < 40 else " ", line))
    line = re.sub(r"\bline \d+\b|:\d+(?::\d+)?\b", " ", line)
    return clean(re.sub(r"[^\w\s.:'\"()\[\]-]", " ", line), 140)


def plan_lookup(question: str) -> Plan:
    """Classify a request. Only requests that need current or external information go online."""
    text = clean(question, 4_000)
    language = "de" if len(_GERMAN.findall(text)) >= 2 else "en"
    if _SECRET.search(text):
        return Plan(Need.SECRET, language=language)
    if _LOCAL.search(text):
        return Plan(Need.LOCAL, language=language)
    if url_match := _URL.search(text):
        url = url_match[0].rstrip(".,;:!?")
        if url.startswith("http://"):
            url = "https://" + url.removeprefix("http://")
        return Plan(Need.WEBSITE, _topic(text.replace(url_match[0], " ")), url=url, language=language)
    if _ERROR.search(text):
        return Plan(Need.ERROR, _error_query(question[:4_000]), language=language)
    if match := _VERSION.search(text):
        subject = match[1].rstrip(".?!")
        return Plan(Need.VERSION, f"{subject} latest release", (subject,), days=365, language=language)
    if match := _DOCS.search(text):
        subject = match[1].rstrip(".?!")
        return Plan(Need.DOCS, f"{subject} documentation", (subject,), language=language)
    if match := _COMPARE.search(text.rstrip(".?!")):
        first, second = (part.strip() for part in (match[1] or match[3], match[2] or match[4]))
        return Plan(Need.COMPARE, f"{_topic(first, 6)} vs {_topic(second, 6)}", (_topic(first, 6), _topic(second, 6)), language=language)
    if domain := _DOMAIN.search(text):
        host = (domain[1] or domain[2]).casefold()
        return Plan(Need.WEBSITE, _topic(text.replace(domain[0], " ")), url=f"https://{host}/", language=language)
    days = 1 if re.search(r"\b(?:today|tonight|heute|right now)\b", text, re.IGNORECASE) else 7
    if match := _SOURCES.search(text):
        return Plan(Need.EXPLAIN, _topic(match[1]), language=language)
    explicit = _EXPLICIT.match(text)
    if explicit and (_WEB_WORDS.search(text) or not re.match(r"(?:find|finde|search|suche)\s+(?:files?|dateien)\b", text, re.IGNORECASE)):
        topic = _topic(explicit[1])
        if topic:
            return Plan(Need.SEARCH, topic, days=days if _CURRENT.search(text) else 0, language=language)
    if _CURRENT.search(text) or re.search(r"\b20[2-9]\d\b", text):
        topic = _topic(text)
        if topic:
            return Plan(Need.CURRENT, topic, days=days, language=language)
    if _FACT.match(text) and not _SELF.search(text) and _topic(text):
        # Search engines answer a plain question better than its keywords ("capital of Australia").
        question = re.sub(r"^(?:(?:and|so|ok(?:ay)?|hey|luma)[, ]+)*", "", clean(redact(text), 160), flags=re.IGNORECASE)
        return Plan(Need.FACT, question.rstrip(" ?!.")[:120], language=language)
    return Plan(Need.NONE, language=language)


_REFERENCE = re.compile(r"\b(?:this|that|it|these|those|dies(?:es)?|das|darüber|dazu)\b", re.IGNORECASE)
_LOOK_UP = re.compile(r"\b(?:look\s+(?:this|that|it)\s+up|look\s+up|search|google|recherchiere|suche)\b", re.IGNORECASE)
_REFERENCE_WORDS = frozenset({"this", "that", "these", "those", "dies", "dieses", "darüber", "dazu", "mehr", "about"})


def refers_back(question: str) -> bool:
    """`Search the web for more about this`: an online request whose only subject is a reference."""
    text = clean(question, 500)
    if not _REFERENCE.search(text) or not (_WEB_WORDS.search(text) or _LOOK_UP.search(text)):
        return False
    return not [word for word in _topic(text).split() if word.casefold() not in _REFERENCE_WORDS]


def follow_up(question: str, previous: str) -> Plan | None:
    """Search for the subject of the previous question when the request only says `this`."""
    if not refers_back(question):
        return None
    base = plan_lookup(previous)
    if base.need in (Need.SECRET, Need.LOCAL):
        return None
    topic = base.query if base.need not in (Need.NONE, Need.WEBSITE) else _topic(previous)
    if not topic:
        return None
    days = 7 if _CURRENT.search(question) else base.days
    return Plan(Need.SEARCH, topic, base.subjects, days=days, language=base.language)


def providers_for(plan: Plan, general: Provider | None) -> list[Provider]:
    wiki = Wikipedia(plan.language)
    if isinstance(general, DuckDuckGo):
        # Current questions get results from the past day or week.
        recent = ("d" if plan.days <= 1 else "w") if plan.days else ""
        general = DuckDuckGo("de-de" if plan.language == "de" else general.region, recent)
    news: list[Provider] = [
        CurrentEvents(2 if plan.days <= 1 else 3), FederalNews(plan.language, max(plan.days, 2)),
        NewsArchive(plan.days or 7),
    ]
    if general is None:
        # Without a general index, Hacker News fills in technology topics.
        news.append(HackerNews(max(plan.days, 7)))
    chosen: list[Provider] = {
        Need.ERROR: [StackExchange()],
        Need.VERSION: [Packages(), wiki],
        Need.DOCS: [Packages()],
        Need.COMPARE: [wiki],
        Need.EXPLAIN: [wiki],
        Need.FACT: [wiki],
        Need.SEARCH: [*news, wiki] if plan.days else [wiki] if general is not None else [wiki, NewsArchive(30)],
        Need.CURRENT: [*news, wiki],
        Need.WEBSITE: [],
    }.get(plan.need, [])
    if general is not None and plan.need in (
        Need.SEARCH, Need.CURRENT, Need.COMPARE, Need.EXPLAIN, Need.FACT, Need.ERROR, Need.DOCS, Need.VERSION,
    ):
        chosen.insert(0, general)
    return chosen


def canonical(url: str) -> str:
    parts = urlsplit(url)
    query = urlencode([(key, value) for key, value in parse_qsl(parts.query) if not _TRACKING.match(key)])
    host = (parts.hostname or "").casefold().removeprefix("www.")
    return urlunsplit(("https", host, parts.path.rstrip("/") or "/", query, ""))


def _terms(text: str) -> set[str]:
    return {word for word in re.findall(r"\w{3,}", text.casefold()) if word not in _STOP_WORDS}


def _overlap(terms: set[str], text: str) -> float:
    if not terms:
        return 0.0
    return len(terms & _terms(text)) / len(terms)


def _age_score(published: str, days: int, today: date) -> float:
    if not days or not published:
        return 0.0
    try:
        age = (today - date.fromisoformat(published)).days
    except ValueError:
        return 0.0
    return max(0.0, 1.5 * (1 - age / max(days, 1)))


def _passages(blocks: Sequence[str], terms: set[str], limit: int) -> str:
    usable = [block for block in blocks if not _INJECTION.search(block)]
    if not usable:
        return ""
    scored = sorted(range(len(usable)), key=lambda index: (-_overlap(terms, usable[index]), index))
    chosen = sorted(scored[:3])
    text = ""
    for index in chosen:
        if len(text) >= limit:
            break
        text += ("" if not text else " … ") + usable[index]
    return text[:limit].rstrip()


def _search_all(
    tasks: Sequence[tuple[Provider, str]], stop: Stop, deadline: float,
) -> list[list[Hit] | None]:
    """Query providers in parallel. A provider that fails or misses the deadline yields None."""
    results: queue.Queue[tuple[int, list[Hit] | None]] = queue.Queue()
    done = threading.Event()

    def search(index: int, provider: Provider, query: str) -> None:
        found: list[Hit] | None = None
        for attempt in range(2):
            started = time.monotonic()
            try:
                found = provider.search(query, done.is_set)
                break
            except FetchError:
                # Retry a quick failure once; public APIs occasionally throttle a single request.
                if attempt or time.monotonic() - started > 3 or done.wait(0.4):
                    break
            except (InterruptedError, ValueError, TypeError, AttributeError, KeyError):
                break
        results.put((index, found))

    for index, (provider, query) in enumerate(tasks):
        threading.Thread(target=search, args=(index, provider, query), name="Luma web search", daemon=True).start()
    collected: list[list[Hit] | None] = [None] * len(tasks)
    pending = len(tasks)
    try:
        while pending:
            check_cancel(stop)
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                break
            try:
                index, found = results.get(timeout=min(0.05, remaining))
            except queue.Empty:
                continue
            pending -= 1
            collected[index] = found
            if found:
                # Once a source has answered, wait only briefly for slower providers.
                deadline = min(deadline, time.monotonic() + _SLOW_PROVIDER_GRACE)
    finally:
        done.set()
    return collected


def _read_pages(urls: Sequence[str], stop: Stop, deadline: float) -> dict[str, Page]:
    """Fetch pages in parallel. Unfinished requests are abandoned on cancel or deadline."""
    results: queue.Queue[tuple[str, Page | None]] = queue.Queue()
    done = threading.Event()

    def read(url: str) -> None:
        try:
            page = parse_page(fetch(url, stop=done.is_set))
        except (FetchError, InterruptedError, ValueError, UnicodeError):
            page = None
        results.put((url, page))

    for url in urls:
        threading.Thread(target=read, args=(url,), name="Luma page reader", daemon=True).start()
    pages: dict[str, Page] = {}
    pending = len(urls)
    try:
        while pending:
            check_cancel(stop)
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                break
            try:
                url, page = results.get(timeout=min(0.05, remaining))
            except queue.Empty:
                continue
            pending -= 1
            if page is not None and sum(len(block) for block in page.blocks) >= 160:
                pages[url] = page
    finally:
        done.set()
    return pages


def lookup(
    plan: Plan, *, stop: Stop = None, progress: Progress | None = None, general: Provider | None = None,
    providers: Sequence[Provider] | None = None, now: datetime | None = None, budget: int = 3_000,
) -> Lookup:
    """Search, read and rank. Each source records what was actually retrieved."""
    now = now or datetime.now(UTC)
    retrieved = now.replace(microsecond=0).isoformat()
    notify = progress or (lambda _stage, _count: None)
    terms = _terms(plan.query) | {term for subject in plan.subjects for term in _terms(subject)}
    hits: list[Hit] = []
    failures = attempted = 0
    used: list[str] = []
    notify("searching", 0)
    if plan.need is Need.WEBSITE:
        try:
            validate_url(plan.url)
        except BlockedAddress:
            return Lookup(plan, (), 1, 1)
        hits.append(Hit(site_name(plan.url), plan.url, "", "Website", official=True))
        used.append("Website")
    chosen = list(providers if providers is not None else providers_for(plan, general))
    if plan.need is Need.COMPARE:
        queries = plan.subjects
    elif plan.need in (Need.VERSION, Need.DOCS):
        queries = plan.subjects[:1]
    else:
        queries = (plan.query,)
    # Encyclopedia search matches keywords; a general index answers the whole question.
    tasks = [(provider, _topic(query) if plan.need is Need.FACT and provider.name == "Wikipedia" else query)
             for provider in chosen for query in queries]
    attempted = len(tasks)
    for (provider, _query), result in zip(tasks, _search_all(tasks, stop, time.monotonic() + _SEARCH_DEADLINE), strict=True):
        if result is None:
            failures += 1
            continue
        hits.extend(result)
        if result and provider.name not in used:
            used.append(provider.name)
    check_cancel(stop)
    today = now.date()
    ranked: dict[str, tuple[float, Hit]] = {}
    seen_titles: set[str] = set()
    for hit in hits:
        try:
            validate_url(hit.url)
        except BlockedAddress:
            continue
        key = canonical(hit.url)
        title_key = re.sub(r"\W+", " ", hit.title.casefold()).strip()
        if key in ranked or (title_key and title_key in seen_titles and not hit.official):
            continue
        seen_titles.add(title_key)
        # For a factual question the encyclopedia is searched by keywords, so "capital of Australia" also finds
        # "Capital punishment in Australia"; pages ranked against the whole question come first.
        prior = 1.0 if plan.need is Need.FACT and hit.provider == "Wikipedia" else _PRIOR.get(hit.provider, 1.0)
        score = (prior + 2 * _overlap(terms, hit.title) + _overlap(terms, hit.snippet)
                 + _age_score(hit.published, plan.days, today) + (0.5 if hit.official else 0.0))
        ranked[key] = (score, hit)
    ordered = [hit for _score, hit in sorted(ranked.values(), key=lambda item: -item[0])]
    per_site: dict[str, int] = {}
    candidates = []
    for hit in ordered:
        site = site_name(hit.url)
        if per_site.get(site, 0) >= 2:
            continue
        per_site[site] = per_site.get(site, 0) + 1
        candidates.append(hit)
        if len(candidates) >= 8:
            break
    unread = [hit.url for hit in candidates[:6] if not hit.content]
    pages: dict[str, Page] = {}
    if unread:
        notify("reading", len(unread))
        pages = _read_pages(unread, stop, time.monotonic() + _READ_DEADLINE)
        failures += len(unread) - len(pages)
    per_source = max(260, budget // MAX_SOURCES)
    sources: list[tuple[float, Source]] = []
    for position, hit in enumerate(candidates):
        page = pages.get(hit.url)
        if hit.content:
            excerpt, read, title, published = _passages(hit.content, terms, per_source), True, hit.title, hit.published
        elif page is not None:
            excerpt = _passages(page.blocks, terms, per_source)
            read, title, published = bool(excerpt), page.title or hit.title, hit.published or page.published
        else:
            excerpt, read, title, published = clean(hit.snippet, per_source), False, hit.title, hit.published
        if not excerpt:
            continue
        relevance = _overlap(terms, title + " " + excerpt)
        # Federal news may name the topic differently ("Federal Council" for "Swiss"); everything else must
        # mention the topic, and at least half of a longer query.
        renamed = hit.provider == "Swiss Federal Administration" and _age_score(published, plan.days, today)
        needed = 0.5 if len(terms) >= 3 else 1e-9
        if plan.need is not Need.WEBSITE and terms and relevance < needed and not renamed:
            continue
        score = relevance * 2 + (1.0 if read else 0.0) + _age_score(published, plan.days, today) - position * 0.15
        url = page.url if page is not None and canonical(page.url) == canonical(hit.url) else hit.url
        sources.append((score, Source(
            clean(title, 200), url, site_name(url), excerpt, retrieved, published, read, hit.provider,
        )))
    chosen = [source for _score, source in sorted(sources, key=lambda item: -item[0])[:MAX_SOURCES]]
    if plan.need is Need.WEBSITE:
        chosen.sort(key=lambda source: source.provider != "Website")
    return Lookup(plan, tuple(chosen), failures, attempted, tuple(used))


def describe(source: Source) -> str:
    parts = [source.site]
    if source.published:
        parts.append(f"published {source.published}")
    if not source.read:
        parts.append("search result only")
    return " · ".join(parts)


def confidence_note(lookup: Lookup) -> str:
    read = sum(source.read for source in lookup.sources)
    when = datetime.fromisoformat(lookup.sources[0].retrieved).astimezone().strftime("%Y-%m-%d %H:%M") if lookup.sources else ""
    note = f"Summarized on this computer from {read} retrieved page{'s' if read != 1 else ''}" if read else (
        "Based only on search result summaries; no page could be read"
    )
    return note + (f" ({when})." if when else ".") + " Check the sources for details."
