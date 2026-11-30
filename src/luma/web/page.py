"""Extract readable text and metadata from untrusted web pages."""

from __future__ import annotations

import json
import re
from dataclasses import dataclass
from datetime import UTC, date, datetime, timedelta
from html.parser import HTMLParser
from urllib.parse import urlsplit

from luma.web.network import Response

_SKIP = frozenset({
    "script", "style", "noscript", "svg", "template", "iframe", "nav", "footer", "header", "aside", "form",
    "button", "select", "textarea", "canvas", "dialog", "menu", "object", "video", "audio", "picture",
})
_BLOCKS = frozenset({
    "p", "li", "h1", "h2", "h3", "h4", "h5", "h6", "td", "th", "blockquote", "pre", "dd", "dt", "figcaption",
    "section", "article", "div", "br", "tr", "summary", "caption",
})
_VOID = frozenset({"br", "img", "meta", "link", "input", "hr", "source", "wbr", "area", "base", "col", "embed", "track"})
_DATE_KEYS = frozenset({
    "article:published_time", "og:published_time", "datepublished", "date", "dc.date", "dc.date.issued",
    "publish-date", "pubdate", "sailthru.date", "parsely-pub-date", "article.published",
})
_HIDDEN = re.compile("[\x00-\x08\x0b\x0c\x0e-\x1f\x7f\u200b-\u200f\u2028-\u202e\u2060-\u2064\ufeff]")
_SPACE = re.compile(r"\s+")
MAX_TEXT = 60_000
MAX_BLOCKS = 600


@dataclass(frozen=True, slots=True)
class Page:
    url: str
    title: str
    site: str
    description: str
    published: str
    language: str
    blocks: tuple[str, ...]

    @property
    def text(self) -> str:
        return "\n".join(self.blocks)


def clean(text: str, limit: int = 2_000) -> str:
    """Remove control and invisible formatting characters and collapse whitespace."""
    return _SPACE.sub(" ", _HIDDEN.sub(" ", text)).strip()[:limit]


def site_name(url: str) -> str:
    host = (urlsplit(url).hostname or "").casefold()
    return host.removeprefix("www.")


def publication_date(value: str, *, now: datetime | None = None) -> str:
    """Return an ISO date for plausible timestamps, or an empty string."""
    text = value.strip()[:40]
    if not text:
        return ""
    now = now or datetime.now(UTC)
    candidates = (text, text.replace("Z", "+00:00"), text[:10])
    for candidate in candidates:
        try:
            parsed = datetime.fromisoformat(candidate)
        except ValueError:
            continue
        day = parsed.date() if isinstance(parsed, datetime) else parsed
        if date(1995, 1, 1) <= day <= (now + timedelta(days=1)).date():
            return day.isoformat()
        return ""
    compact = re.fullmatch(r"(\d{4})(\d{2})(\d{2})(?:T\d{6}Z?)?", text)
    if compact:
        try:
            day = date(int(compact[1]), int(compact[2]), int(compact[3]))
        except ValueError:
            return ""
        if date(1995, 1, 1) <= day <= (now + timedelta(days=1)).date():
            return day.isoformat()
    return ""


class _Reader(HTMLParser):
    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.title = ""
        self.meta: dict[str, str] = {}
        self.language = ""
        self.canonical = ""
        self.times: list[str] = []
        self.blocks: list[str] = []
        self.linked_data: list[str] = []
        self._skip = 0
        self._title = False
        self._json = False
        self._buffer: list[str] = []
        self._characters = 0

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        attributes = {name.casefold(): value or "" for name, value in attrs}
        if tag == "html" and attributes.get("lang"):
            self.language = attributes["lang"][:12]
        elif tag == "meta":
            key = (attributes.get("property") or attributes.get("name") or attributes.get("itemprop") or "").casefold()
            if key and attributes.get("content") and key not in self.meta:
                self.meta[key] = attributes["content"][:500]
        elif tag == "link" and "canonical" in attributes.get("rel", "").casefold().split():
            self.canonical = attributes.get("href", "")[:2048]
        elif tag == "time" and attributes.get("datetime") and len(self.times) < 8:
            self.times.append(attributes["datetime"])
        if tag == "script" and attributes.get("type", "").casefold() == "application/ld+json":
            self._json = True
            self._buffer.clear()
        if tag in _SKIP and tag not in _VOID:
            self._skip += 1
            return
        if tag == "title":
            self._title = True
        if tag in _BLOCKS:
            self._flush()

    def handle_endtag(self, tag: str) -> None:
        if tag == "script" and self._json:
            self._json = False
            if len(self.linked_data) < 4:
                self.linked_data.append("".join(self._buffer)[:100_000])
            self._buffer.clear()
        if tag in _SKIP:
            self._skip = max(0, self._skip - 1)
            return
        if tag == "title":
            self._title = False
        if tag in _BLOCKS:
            self._flush()

    def handle_data(self, data: str) -> None:
        if self._json:
            self._buffer.append(data)
            return
        if self._title:
            self.title += data
            return
        if self._skip or self._characters > MAX_TEXT:
            return
        self._buffer.append(data)

    def _flush(self) -> None:
        if self._json:
            return
        text = clean("".join(self._buffer), 1_200)
        self._buffer.clear()
        if len(text) >= 40 and len(self.blocks) < MAX_BLOCKS and text not in self.blocks[-3:]:
            self.blocks.append(text)
            self._characters += len(text)

    def close(self) -> None:
        super().close()
        self._flush()


def _linked_date(documents: list[str]) -> str:
    for document in documents:
        try:
            payload = json.loads(document)
        except (ValueError, RecursionError):
            continue
        stack = [payload]
        visited = 0
        while stack and visited < 200:
            visited += 1
            item = stack.pop()
            if isinstance(item, dict):
                value = item.get("datePublished") or item.get("dateCreated")
                if isinstance(value, str) and (published := publication_date(value)):
                    return published
                stack.extend(child for child in item.values() if isinstance(child, (dict, list)))
            elif isinstance(item, list):
                stack.extend(item[:50])
    return ""


def parse_page(response: Response) -> Page:
    text = response.text()
    if response.content_type == "text/plain":
        blocks = tuple(
            block for paragraph in re.split(r"\n\s*\n", text[:MAX_TEXT])
            if len(block := clean(paragraph, 1_200)) >= 40
        )[:MAX_BLOCKS]
        return Page(response.url, site_name(response.url), site_name(response.url), "", "", "", blocks)
    reader = _Reader()
    try:
        reader.feed(text)
        reader.close()
    except (AssertionError, ValueError):
        pass  # Keep what was read from malformed markup.
    meta = reader.meta
    title = clean(meta.get("og:title") or reader.title, 240)
    published = ""
    for key in _DATE_KEYS:
        if key in meta and (published := publication_date(meta[key])):
            break
    if not published:
        published = _linked_date(reader.linked_data)
    if not published:
        published = next((value for stamp in reader.times if (value := publication_date(stamp))), "")
    return Page(
        response.url, title or site_name(response.url), clean(meta.get("og:site_name", ""), 120) or site_name(response.url),
        clean(meta.get("description") or meta.get("og:description", ""), 400), published, reader.language,
        tuple(reader.blocks),
    )
