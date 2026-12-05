"""Documented search APIs that need no account, plus optional configured web search.

Every provider receives only the short search query. Responses are untrusted:
fields are type-checked and bounded before use.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from html import unescape
from typing import Protocol
from urllib.parse import parse_qsl, quote, urlencode, urlsplit
from xml.etree import ElementTree

from luma.web.network import FEED_TYPES, FetchError, Stop, fetch, fetch_json
from luma.web.page import clean, publication_date

_TAGS = re.compile(r"<[^>]{0,400}>")
_PACKAGE = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]{0,99}")
_REPOSITORY = re.compile(r"https://github\.com/([A-Za-z0-9-]{1,39})/([A-Za-z0-9._-]{1,100})")
_STABLE = re.compile(r"[0-9]+(?:\.[0-9]+){0,4}(?:\.post[0-9]+)?")
_SWISS = re.compile(r"\b(?:switzerland|swiss|schweiz\w*|suisse|svizzera|federal council|bundesrat|bern)\b", re.IGNORECASE)


@dataclass(frozen=True, slots=True)
class Hit:
    title: str
    url: str
    snippet: str
    provider: str
    published: str = ""
    # Text the provider returned for this item. Hits without content need a page fetch.
    content: tuple[str, ...] = ()
    official: bool = False


class Provider(Protocol):
    name: str

    def search(self, query: str, stop: Stop) -> list[Hit]: ...


def _text(value: object, limit: int = 400) -> str:
    return clean(unescape(_TAGS.sub(" ", value)), limit) if isinstance(value, str) else ""


def _https(value: object) -> str:
    if isinstance(value, str) and value.startswith("http://"):
        value = "https://" + value.removeprefix("http://")
    if isinstance(value, str) and value.startswith("https://") and len(value) <= 2048 and urlsplit(value).hostname:
        return value
    return ""


class Wikipedia:
    name = "Wikipedia"

    def __init__(self, language: str = "en") -> None:
        self.language = language if language in ("en", "de") else "en"

    def search(self, query: str, stop: Stop) -> list[Hit]:
        api = f"https://{self.language}.wikipedia.org/w/api.php?"
        found = fetch_json(api + urlencode({
            "action": "query", "list": "search", "srsearch": query, "srlimit": 4, "srprop": "snippet",
            "format": "json", "formatversion": 2, "utf8": 1,
        }), stop=stop, follow=False)
        results = found.get("query", {}).get("search", []) if isinstance(found, dict) else []
        titles = [item["title"] for item in results if isinstance(item, dict) and isinstance(item.get("title"), str)][:3]
        if not titles:
            return []
        details = fetch_json(api + urlencode({
            "action": "query", "prop": "extracts|info", "inprop": "url", "exintro": 1, "explaintext": 1,
            "exlimit": len(titles), "titles": "|".join(titles), "format": "json", "formatversion": 2, "redirects": 1,
        }), stop=stop, follow=False)
        pages = details.get("query", {}).get("pages", []) if isinstance(details, dict) else []
        hits = []
        for page in pages if isinstance(pages, list) else []:
            if not isinstance(page, dict) or page.get("missing"):
                continue
            url, extract = _https(page.get("fullurl")), page.get("extract")
            if not url or not isinstance(extract, str) or urlsplit(url).hostname != f"{self.language}.wikipedia.org":
                continue
            paragraphs = tuple(text for part in extract.split("\n") if len(text := clean(part, 1_200)) >= 40)
            if paragraphs:
                hits.append(Hit(_text(page.get("title"), 200), url, paragraphs[0][:300], self.name, content=paragraphs))
        order = {title: index for index, title in enumerate(titles)}
        return sorted(hits, key=lambda hit: order.get(hit.title, len(order)))


class NewsArchive:
    """GDELT DOC 2.0 lists recent news articles. The articles themselves are fetched separately."""

    name = "GDELT"

    def __init__(self, days: int = 3) -> None:
        self.days = max(1, min(days, 30))

    def search(self, query: str, stop: Stop) -> list[Hit]:
        words = " ".join(word for word in re.findall(r"[\w'-]{3,}", query)[:8])
        if not words:
            return []
        # GDELT's TLS handshake regularly takes several seconds.
        payload = fetch_json("https://api.gdeltproject.org/api/v2/doc/doc?" + urlencode({
            "query": f"{words} sourcelang:english", "mode": "artlist", "format": "json", "maxrecords": 20,
            "sort": "datedesc", "timespan": f"{self.days}d",
        }), stop=stop, follow=False, timeout=14)
        articles = payload.get("articles", []) if isinstance(payload, dict) else []
        hits = []
        for article in articles[:20] if isinstance(articles, list) else []:
            if not isinstance(article, dict):
                continue
            url, title = _https(article.get("url")), _text(article.get("title"), 240)
            if url and title:
                hits.append(Hit(title, url, "", self.name, publication_date(str(article.get("seendate", "")))))
        return hits


class CurrentEvents:
    """Wikipedia's daily Current events portal, filtered to the topic."""

    name = "Wikipedia Current events"

    def __init__(self, days: int = 2, *, today: datetime | None = None) -> None:
        self.days = max(1, min(days, 3))
        self.today = today

    def search(self, query: str, stop: Stop) -> list[Hit]:
        terms = {word.casefold() for word in re.findall(r"\w{3,}", query)}
        if not terms:
            return []
        day = (self.today or datetime.now(UTC)).date()
        hits = []
        for offset in range(self.days):
            current = day - timedelta(days=offset)
            title = f"Portal:Current_events/{current.year}_{current.strftime('%B')}_{current.day}"
            data = fetch_json("https://en.wikipedia.org/w/api.php?" + urlencode({
                "action": "parse", "page": title, "prop": "text", "format": "json", "formatversion": 2,
                "disableeditsection": 1,
            }), stop=stop, follow=False)
            html = data.get("parse", {}).get("text", "") if isinstance(data, dict) else ""
            items = [_text(item, 600) for item in re.findall(r"<li>(.*?)</li>", html[:400_000], re.DOTALL)[:200]]
            matches = tuple(item for item in items if len(item) >= 60 and terms & {word.casefold() for word in re.findall(r"\w{3,}", item)})
            if matches:
                url = f"https://en.wikipedia.org/wiki/{quote(title)}"
                hits.append(Hit(f"Current events · {current.day} {current.strftime('%B %Y')}", url, matches[0][:300],
                                self.name, current.isoformat(), matches[:4]))
        return hits


class FederalNews:
    """Press releases from the Swiss Federal Administration's documented news API."""

    name = "Swiss Federal Administration"

    def __init__(self, language: str = "en", days: int = 2) -> None:
        self.language = language if language in ("en", "de") else "en"
        self.days = max(1, min(days, 7))

    def search(self, query: str, stop: Stop) -> list[Hit]:
        if not _SWISS.search(query):
            return []
        end = datetime.now(UTC).replace(microsecond=0)
        payload = fetch_json("https://www.newsd.admin.ch/v1/search?" + urlencode({
            "start_date": (end - timedelta(days=self.days)).isoformat().replace("+00:00", "Z"),
            "end_date": end.isoformat().replace("+00:00", "Z"), "languages": self.language,
            "newsCategoryIDs": "medienmitteilung", "limit": 8, "offset": 0,
        }), stop=stop, follow=False)
        items = payload.get("items", []) if isinstance(payload, dict) else []
        hits = []
        for item in items[:8] if isinstance(items, list) else []:
            match item:
                case {"publishDate": str(posted), "content": {"metadata": {
                    "title": str(title), "language": {"groupId": str(identifier)}, **metadata}}} if re.fullmatch(
                        r"[a-zA-Z0-9_-]{8,80}", identifier):
                    summary = _text(metadata.get("description"), 800)
                    url = f"https://www.admin.ch/{self.language}/newnsb/{identifier}"
                    hits.append(Hit(_text(title, 240), url, summary[:300], self.name, publication_date(posted),
                                    (summary,) if len(summary) >= 40 else (), True))
        return hits


class HackerNews:
    """Recent technology stories through the Hacker News search API. Linked articles are fetched separately."""

    name = "Hacker News"

    def __init__(self, days: int = 7) -> None:
        self.days = max(1, min(days, 30))

    def search(self, query: str, stop: Stop) -> list[Hit]:
        since = int((datetime.now(UTC) - timedelta(days=self.days)).timestamp())
        data = fetch_json("https://hn.algolia.com/api/v1/search?" + urlencode({
            "query": query, "tags": "story", "hitsPerPage": 8, "numericFilters": f"created_at_i>{since},points>20",
        }), stop=stop, follow=False)
        results = data.get("hits", []) if isinstance(data, dict) else []
        hits = []
        for item in results[:8] if isinstance(results, list) else []:
            if isinstance(item, dict) and (url := _https(item.get("url"))) and (title := _text(item.get("title"), 240)):
                hits.append(Hit(title, url, "", self.name, publication_date(str(item.get("created_at", "")))))
        return hits


class StackExchange:
    name = "Stack Overflow"

    def search(self, query: str, stop: Stop) -> list[Hit]:
        base = "https://api.stackexchange.com/2.3/"
        found = fetch_json(base + "search/advanced?" + urlencode({
            "order": "desc", "sort": "relevance", "q": query[:140], "site": "stackoverflow", "pagesize": 5,
            "answers": 1,
        }), stop=stop, follow=False)
        items = found.get("items", []) if isinstance(found, dict) else []
        questions = [
            item for item in items[:5] if isinstance(item, dict) and isinstance(item.get("question_id"), int)
            and _https(item.get("link")).startswith("https://stackoverflow.com/")
        ][:3]
        if not questions:
            return []
        identifiers = ";".join(str(item["question_id"]) for item in questions)
        answered = fetch_json(base + f"questions/{identifiers}/answers?" + urlencode({
            "order": "desc", "sort": "votes", "site": "stackoverflow", "filter": "withbody", "pagesize": 9,
        }), stop=stop, follow=False)
        bodies: dict[int, list[str]] = {}
        for answer in answered.get("items", []) if isinstance(answered, dict) else []:
            if isinstance(answer, dict) and isinstance(answer.get("question_id"), int) and len(bodies.get(answer["question_id"], [])) < 2:
                text = _text(answer.get("body"), 1_200)
                if len(text) >= 40:
                    bodies.setdefault(answer["question_id"], []).append(text)
        hits = []
        for item in questions:
            published = ""
            if isinstance(stamp := item.get("last_activity_date"), int):
                from datetime import UTC, datetime

                published = datetime.fromtimestamp(stamp, UTC).date().isoformat()
            content = tuple(bodies.get(item["question_id"], ()))
            hits.append(Hit(_text(item.get("title"), 240), _https(item.get("link")), content[0][:300] if content else "",
                            self.name, published, content))
        return [hit for hit in hits if hit.content]


class Packages:
    """Official version and documentation metadata from PyPI, npm and GitHub."""

    name = "Package registries"

    def search(self, query: str, stop: Stop) -> list[Hit]:
        name = query.strip().split()[0].strip(".,;:!?\"'()") if query.strip() else ""
        if not _PACKAGE.fullmatch(name):
            return []
        found: list[list[Hit]] = []
        for lookup in (self._pypi, self._npm):
            try:
                found.append(lookup(name, stop))
            except FetchError:
                found.append([])
        # Unrelated packages often share a name across registries. Prefer the
        # registry whose official homepage is named after the package.
        named = [any(name.casefold() in (urlsplit(hit.url).hostname or "") for hit in group[1:]) for group in found]
        hits = [hit for group, owns in zip(found, named, strict=True) if owns or not any(named) for hit in group]
        repository = next((match.groups() for hit in hits if (match := _REPOSITORY.match(hit.url))), None)
        if repository is not None:
            try:
                owner, project = repository
                hits.extend(self._github(owner, project, stop))
            except FetchError:
                pass
        return hits

    def _pypi(self, name: str, stop: Stop) -> list[Hit]:
        # The full project JSON lists every release. The feed is small and newest first.
        feed = fetch(f"https://pypi.org/rss/project/{quote(name.casefold())}/releases.xml", stop=stop,
                     accept=FEED_TYPES, limit=200_000)
        if re.search(rb"<!\s*(?:DOCTYPE|ENTITY)", feed.body, re.IGNORECASE):
            raise FetchError("The registry returned an unsupported feed.")
        try:
            root = ElementTree.fromstring(feed.body)
        except ElementTree.ParseError as error:
            raise FetchError("The registry returned an unreadable feed.") from error
        versions = [title.strip() for title in (item.findtext("title") for item in root.iterfind("./channel/item"))
                    if title and _STABLE.fullmatch(title.strip())]
        if not versions:
            return []
        data = fetch_json(f"https://pypi.org/pypi/{quote(name)}/{quote(versions[0])}/json", stop=stop)
        info = data.get("info") if isinstance(data, dict) else None
        if not isinstance(info, dict) or not isinstance(version := info.get("version"), str):
            return []
        uploaded = ""
        files = data.get("urls") if isinstance(data, dict) else None
        if isinstance(files, list) and files and isinstance(files[0], dict):
            uploaded = publication_date(str(files[0].get("upload_time_iso_8601", "")))
        summary = _text(info.get("summary"), 300)
        page = f"https://pypi.org/project/{quote(name)}/"
        fact = f"PyPI lists {name} {version[:40]} as the latest release" + (f", uploaded on {uploaded}." if uploaded else ".")
        hits = [Hit(f"{name} · PyPI", page, summary, "PyPI", uploaded, (fact, summary) if summary else (fact,), True)]
        links = info.get("project_urls")
        for label, link in (links.items() if isinstance(links, dict) else ()):
            url = _https(link)
            if url and isinstance(label, str) and label.casefold() in {"documentation", "docs", "homepage", "home", "source", "repository"}:
                hits.append(Hit(f"{name} · {label.strip()[:40]}", url, "", "PyPI", official=True))
        return hits

    def _npm(self, name: str, stop: Stop) -> list[Hit]:
        data = fetch_json(f"https://registry.npmjs.org/{quote(name)}/latest", stop=stop)
        if not isinstance(data, dict) or not isinstance(version := data.get("version"), str):
            return []
        summary = _text(data.get("description"), 300)
        fact = f"The npm registry lists {name} {version[:40]} as the latest release."
        hits = [Hit(f"{name} · npm", f"https://www.npmjs.com/package/{quote(name)}", summary, "npm", "",
                    (fact, summary) if summary else (fact,), True)]
        if url := _https(data.get("homepage")):
            hits.append(Hit(f"{name} · Homepage", url.split("#")[0], "", "npm", official=True))
        repository = data.get("repository")
        link = repository.get("url") if isinstance(repository, dict) else repository
        if isinstance(link, str) and (match := re.search(r"github\.com[/:]([A-Za-z0-9-]{1,39})/([A-Za-z0-9._-]{1,100}?)(?:\.git)?$", link)):
            hits.append(Hit(f"{name} · Repository", f"https://github.com/{match[1]}/{match[2]}", "", "npm", official=True))
        return hits

    def _github(self, owner: str, repository: str, stop: Stop) -> list[Hit]:
        release = fetch_json(
            f"https://api.github.com/repos/{quote(owner)}/{quote(repository.removesuffix('.git'))}/releases/latest",
            stop=stop, headers={"Accept": "application/vnd.github+json"},
        )
        if not isinstance(release, dict) or not isinstance(tag := release.get("tag_name"), str):
            return []
        url = _https(release.get("html_url"))
        if not url.startswith("https://github.com/"):
            return []
        published = publication_date(str(release.get("published_at", "")))
        notes = tuple(text for part in str(release.get("body") or "").split("\n") if len(text := _text(part, 600)) >= 40)[:6]
        fact = f"GitHub lists release {tag[:60]} of {owner}/{repository}" + (f", published on {published}." if published else ".")
        return [Hit(f"{owner}/{repository} {tag[:60]} · GitHub", url, fact, "GitHub", published, (fact, *notes), True)]


class DuckDuckGo:
    """General web results from DuckDuckGo's HTML results page. Free and needs no account.

    Only the short search query is sent. Ads are skipped, and the instant-answer abstract,
    when DuckDuckGo shows one, becomes the first hit with its source page.
    """

    name = "DuckDuckGo"
    _RESULT = re.compile(r'<div class="result\b([^"]*)"(.*?)(?=<div class="result\b|<div class="nav-link|\Z)', re.DOTALL)
    _TITLE = re.compile(r'<a\b([^>]*\bclass="result__a"[^>]*)>(.*?)</a>', re.DOTALL)
    _SNIPPET = re.compile(r'<(?:a|div)\b[^>]*\bclass="result__snippet"[^>]*>(.*?)</(?:a|div)>', re.DOTALL)
    _HREF = re.compile(r'\bhref="([^"]{1,2400})"')
    _ABSTRACT = re.compile(
        r'<h1 class="zci__heading">\s*<a\b[^>]*href="([^"]{1,2400})"[^>]*>(.*?)</a>.*?'
        r'<div class="zci__result"[^>]*>(.*?)</div>', re.DOTALL,
    )

    def __init__(self, region: str = "wt-wt", recent: str = "") -> None:
        self.region = region
        # "d" or "w" limits results to the past day or week.
        self.recent = recent if recent in ("d", "w") else ""

    def search(self, query: str, stop: Stop) -> list[Hit]:
        # Current questions ask for news; the topic alone mostly finds shops and recipes.
        query = f"{query} news" if self.recent and "news" not in query.casefold() else query
        parameters = {"q": query, "kl": self.region} | ({"df": self.recent} if self.recent else {})
        response = fetch("https://html.duckduckgo.com/html/?" + urlencode(parameters), stop=stop, follow=False)
        return self.parse(response.body.decode(response.charset, errors="replace"))

    @classmethod
    def parse(cls, html: str) -> list[Hit]:
        hits: list[Hit] = []
        if abstract := cls._ABSTRACT.search(html):
            url, title = cls._target(abstract[1]), _text(abstract[2], 240)
            summary = _text(re.sub(r"<a\b[^>]*>\s*More at.*?</a>", " ", abstract[3], flags=re.DOTALL), 700)
            if url and title and len(summary) >= 40:
                hits.append(Hit(title, url, summary, cls.name, content=(summary,)))
        for match in cls._RESULT.finditer(html):
            classes, body = match[1], match[2]
            if "result--ad" in classes or "badge--ad" in body:
                continue
            link = cls._TITLE.search(body)
            href = cls._HREF.search(link[1]) if link else None
            url = cls._target(href[1]) if href else ""
            title = _text(link[2], 240) if link else ""
            if not url or not title or "duckduckgo.com" in (urlsplit(url).hostname or ""):
                continue
            snippet = cls._SNIPPET.search(body)
            hits.append(Hit(title, url, _text(snippet[1], 400) if snippet else "", cls.name))
            if len(hits) >= 9:
                break
        return hits

    @staticmethod
    def _target(href: str) -> str:
        href = unescape(href)
        if href.startswith("//"):
            href = "https:" + href
        parts = urlsplit(href)
        if (parts.hostname or "").endswith("duckduckgo.com") and parts.path.startswith("/l/"):
            href = dict(parse_qsl(parts.query)).get("uddg", "")
        return _https(href)


class BraveSearch:
    """Optional general web search with the user's own Brave Search API key."""

    name = "Brave Search"

    def __init__(self, key: str) -> None:
        self._key = key

    def search(self, query: str, stop: Stop) -> list[Hit]:
        data = fetch_json("https://api.search.brave.com/res/v1/web/search?" + urlencode({
            "q": query, "count": 8, "safesearch": "moderate", "text_decorations": 0,
        }), stop=stop, headers={"X-Subscription-Token": self._key}, follow=False)
        results = data.get("web", {}).get("results", []) if isinstance(data, dict) else []
        hits = []
        for item in results[:8] if isinstance(results, list) else []:
            if isinstance(item, dict) and (url := _https(item.get("url"))) and (title := _text(item.get("title"), 240)):
                hits.append(Hit(title, url, _text(item.get("description"), 400), self.name,
                                publication_date(str(item.get("page_age", "")))))
        return hits


class SearXNG:
    """Optional general web search through a SearXNG instance the user runs or trusts."""

    name = "SearXNG"

    def __init__(self, base: str) -> None:
        self._base = base.rstrip("/")

    def search(self, query: str, stop: Stop) -> list[Hit]:
        data = fetch_json(f"{self._base}/search?" + urlencode({"q": query, "format": "json", "safesearch": 1}),
                          stop=stop, allow_private=True, follow=False)
        results = data.get("results", []) if isinstance(data, dict) else []
        hits = []
        for item in results[:8] if isinstance(results, list) else []:
            if isinstance(item, dict) and (url := _https(item.get("url"))) and (title := _text(item.get("title"), 240)):
                hits.append(Hit(title, url, _text(item.get("content"), 400), self.name,
                                publication_date(str(item.get("publishedDate") or ""))))
        return hits
