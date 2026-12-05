"""Deterministic English and German market quote requests."""

from __future__ import annotations

import re
from dataclasses import dataclass

from luma.markets.instruments import INDEX_NAMES, known

_INDEX = "|".join(re.escape(name) for name in INDEX_NAMES)
_STOCK = r"(?:stocks?|shares?|stock\s+price|share\s+price|stock\s+quote|share\s+quote|ticker)"
_TAIL = r"(?:\s+(?:price|quote|trading\s+at|doing|today|now|right\s+now|currently|at|worth))*"
_PATTERNS = (
    # "What's the stock price of Apple?", "price of TSLA stock"
    re.compile(rf"(?:(?:what(?:'s|\s+is)|show(?:\s+me)?|get|check)\s+)?(?:the\s+)?(?:current\s+|latest\s+)?"
               rf"(?:stock\s+|share\s+)?(?:price|quote)\s+(?:of|for)\s+(?P<q>.+?)(?:\s+{_STOCK})?{_TAIL}"),
    # English, the company or ticker before the stock word: "Tesla stock price", "What are Tesla stocks?"
    re.compile(rf"(?:(?:what(?:'s|\s+is|\s+are)|how(?:'s|\s+is|\s+are)|show(?:\s+me)?|get|check|tell\s+me)\s+)?"
               rf"(?:the\s+)?(?:current\s+|latest\s+)?(?P<q>.+?)(?:'s|s')?\s+{_STOCK}{_TAIL}"),
    # "How much is TSLA trading at?", "How much is Nvidia up today?"
    re.compile(r"how\s+much\s+is\s+(?P<q>.+?)\s+(?P<move>trading\s+at|trading\s+for|up|down|worth)"
               r"(?:\s+(?:today|now|right\s+now))?"),
    # "How much does an Apple share cost?"
    re.compile(r"how\s+much\s+(?:is|does|do)\s+(?:a|an|one)\s+(?P<q>.+?)\s+(?:stock|share)s?(?:\s+cost)?"),
    # "What's the S&P 500 at?", "How is the Dow doing today?"
    re.compile(rf"(?:what(?:'s|\s+is)|where(?:'s|\s+is)|how(?:'s|\s+is))\s+(?:the\s+)?(?P<q>{_INDEX})"
               r"(?:\s+(?:index|at|trading\s+at|doing|today|now|right\s+now|closing|up|down))*"),
    # German: "Wie steht die Tesla-Aktie?", "Was kostet eine Apple-Aktie?", "Aktienkurs von SAP"
    re.compile(r"(?:wie\s+steht|was\s+macht|was\s+kostet|wie\s*viel\s+kostet|wieviel\s+kostet)\s+"
               r"(?:die|eine|1|der|das)\s+(?P<q>.+?)[\s-]?aktie(?:\s+(?:heute|gerade|aktuell|jetzt))?"),
    re.compile(r"(?:(?:wie\s+ist|was\s+ist)\s+)?(?:der\s+)?(?:aktuelle\s+)?(?:aktienkurs|kurs)\s+(?:von|der|des)\s+"
               r"(?P<q>.+?)(?:[\s-]?aktie)?(?:\s+(?:heute|gerade|aktuell|jetzt))?"),
    re.compile(r"(?P<q>.+?)[\s-]?(?:aktie|aktienkurs|aktien)(?:\s+(?:heute|gerade|aktuell|jetzt))?"),
    re.compile(rf"(?:wie\s+steht|wo\s+steht|wie\s+läuft|was\s+macht)\s+(?:der|die|das)\s+(?P<q>{_INDEX})"
               r"(?:\s+(?:heute|gerade|aktuell|jetzt))?"),
)
TICKER = re.compile(r"[A-Z]{1,5}(?:\.[A-Z])?")


@dataclass(frozen=True)
class QuoteRequest:
    query: str
    # The text as typed, so an upper-case ticker such as "TSLA" can be recognized.
    spelled: str = ""
    move: bool = False
    german: bool = False


def parse(text: str) -> QuoteRequest | None:
    original = " ".join(text.strip().split()).rstrip("?!.")
    original = re.sub(r"^(?:hey\s+)?luma[,:]?\s+", "", original, flags=re.IGNORECASE)
    original = re.sub(r"^(?:please|bitte|can\s+you\s+tell\s+me|could\s+you\s+tell\s+me)\s+", "", original,
                      flags=re.IGNORECASE)
    folded = original.casefold().replace("’", "'")
    for pattern in _PATTERNS:
        match = pattern.fullmatch(folded)
        if match is None:
            continue
        query = re.sub(r"^(?:the|a|an|die|der|das|eine)\s+", "", match["q"].strip(" -")).strip()
        spelled = original[match.start("q"):match.end("q")].strip(" -")
        spelled = re.sub(r"(?i)^(?:the|a|an|die|der|das|eine)\s+", "", spelled)
        if not query or len(query) > 60 or not _plausible(query, spelled, match):
            continue
        move = "move" in match.groupdict() and match["move"] in {"up", "down"}
        german = bool(re.search(r"\b(?:aktie\w*|kurs|wie|steht|kostet|was|der|die)\b", folded))
        return QuoteRequest(query, spelled, move, german)
    return None


def _plausible(query: str, spelled: str, match: re.Match[str]) -> bool:
    """Only instruments: a known name, a ticker, or a name together with an explicit stock word."""
    if known(query) is not None or TICKER.fullmatch(spelled):
        return True
    text = match.string
    if re.search(r"\b(?:my|mein\w*|your|dein\w*|this|that)\b", query) or re.match(
        r"(?:what|how|which|who|where|are|is|was|price|quote|wie|was|welche)\b", query
    ):
        return False
    explicit = re.search(r"\b(?:stocks?|shares?|aktie\w*|aktienkurs|kurs)\b", text)
    # "How much is X up today?" without a stock word only for names Luma knows.
    return bool(explicit) and len(query.split()) <= 5 and not re.search(r"\d{3,}", query)
