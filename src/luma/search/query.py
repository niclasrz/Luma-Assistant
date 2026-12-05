"""Turn a spoken or typed file reference into a deterministic search query.

`Open my latest PDF`, `the file called Introduction` and `meine Steuererklärung`
reduce to a file name, optional file kinds, an optional newest/oldest order and
an optional day, so matching never depends on conversational filler.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import date, timedelta
from unicodedata import category, normalize

DOCUMENTS = frozenset({"pdf", "doc", "docx", "pages", "odt", "rtf", "txt", "md"})
PRESENTATIONS = frozenset({"key", "ppt", "pptx", "odp"})
SPREADSHEETS = frozenset({"xls", "xlsx", "numbers", "ods", "csv"})
IMAGES = frozenset({"jpg", "jpeg", "png", "heic", "heif", "gif", "webp", "tif", "tiff", "bmp", "avif", "svg"})
VIDEOS = frozenset({"mp4", "mov", "m4v", "mkv", "webm", "avi"})
AUDIO = frozenset({"mp3", "wav", "m4a", "aac", "flac", "ogg", "opus", "aif", "aiff"})

# Folded words that name a kind of file rather than a file.
KIND_WORDS: dict[str, frozenset[str]] = {
    **dict.fromkeys(("pdf", "pdfs"), frozenset({"pdf"})),
    **dict.fromkeys(("document", "documents", "dokument", "dokumente", "dokuments"), DOCUMENTS),
    **dict.fromkeys(("word", "docx"), frozenset({"doc", "docx"})),
    **dict.fromkeys(("presentation", "presentations", "prasentation", "prasentationen", "slides", "folien",
                     "keynote", "powerpoint"), PRESENTATIONS),
    **dict.fromkeys(("spreadsheet", "spreadsheets", "tabelle", "tabellen", "excel"), SPREADSHEETS),
    **dict.fromkeys(("image", "images", "photo", "photos", "picture", "pictures", "screenshot", "screenshots",
                     "bild", "bilder", "foto", "fotos"), IMAGES),
    **dict.fromkeys(("video", "videos", "movie", "movies", "film", "filme"), VIDEOS),
    **dict.fromkeys(("audio", "recording", "recordings", "song", "songs", "aufnahme", "aufnahmen"), AUDIO),
}
# Words that only describe the request. A lone word is kept as the name.
_FILLER = frozenset({
    "my", "the", "a", "an", "this", "that", "please", "file", "files", "for", "me", "up",
    "mein", "meine", "meinen", "meinem", "meiner", "meines", "die", "der", "das", "den", "dem", "des",
    "ein", "eine", "einen", "einem", "bitte", "datei", "dateien", "mir",
})
_NEWEST = frozenset({"newest", "latest", "recent", "last", "neueste", "neuesten", "neuester", "neuestes",
                     "letzte", "letzten", "letzter", "letztes", "aktuellste", "aktuellsten", "jungste",
                     "jungsten", "neuste", "neusten"})
_OLDEST = frozenset({"oldest", "alteste", "altesten", "altester", "altestes"})
_NAMED = re.compile(
    r"^(?:.*?\b)?(?:called|named|titled|namens|mit dem namen|genannt)\s+(?P<name>.+)$", re.IGNORECASE)
_DAY = re.compile(r"\s+(?:from|von)\s+(?P<day>today|yesterday|heute|gestern)$", re.IGNORECASE)
_EXTENSION = re.compile(r"\.[A-Za-z0-9]{1,8}$")


def fold(text: str) -> str:
    """Case- and accent-insensitive form: `Präsentation` and `prasentation` compare equal."""
    if text.isascii():
        return text.lower()
    decomposed = normalize("NFKD", text.casefold().replace("ß", "ss"))
    return normalize("NFC", "".join(char for char in decomposed if category(char) != "Mn"))


def words(text: str) -> list[str]:
    """Folded words of a file name, splitting camelCase, digits and separators."""
    spaced = re.sub(r"(?<=[a-zà-ÿ])(?=[A-ZÀ-Þ])|(?<=[^\W\d_])(?=\d)|(?<=\d)(?=[^\W\d_])", " ", text)
    return [word for word in re.split(r"[\W_]+", fold(spaced)) if word]


@dataclass(frozen=True)
class FileQuery:
    name: str
    kinds: frozenset[str] = frozenset()
    order: str | None = None
    day: date | None = None
    # A kind word that was also the only name, such as `Präsentation`.
    kind_name: bool = False

    @property
    def explicit_extension(self) -> bool:
        return _EXTENSION.search(self.name) is not None and " " not in self.name.rsplit(".", 1)[-1]


def parse_file_query(text: str, *, today: date | None = None) -> FileQuery:
    raw = text.strip().strip("\"'“”„‘’«»").rstrip("?!,").strip()
    if raw.endswith(".") and not _EXTENSION.search(raw[:-1].rstrip()):
        raw = raw[:-1].rstrip()
    day = None
    if dated := _DAY.search(raw):
        offset = dated["day"].casefold() in {"yesterday", "gestern"}
        day = (today or date.today()) - timedelta(days=offset)
        raw = raw[:dated.start()]
    named = _NAMED.match(raw)
    if named:
        # Everything after `called` is the literal name, apart from surrounding quotes.
        name = named["name"].strip().strip("\"'“”„‘’«»")
        before = [fold(word) for word in raw[:named.start("name")].split()]
        order = _order(before)
        kinds = next((KIND_WORDS[word] for word in before if word in KIND_WORDS), frozenset())
        return FileQuery(name, kinds, order, day)
    tokens = raw.split()
    order = _order([fold(token) for token in tokens])
    kept: list[str] = []
    kinds: frozenset[str] = frozenset()
    kind_tokens: list[str] = []
    for token in tokens:
        key = fold(token.strip(".,"))
        for suffix in ("-dateien", "-datei", "-files", "-file"):
            if key.endswith(suffix) and key.removesuffix(suffix) in KIND_WORDS:
                key = key.removesuffix(suffix)
                token = token[:len(key)]
        if key in _NEWEST or key in _OLDEST or key in {"most", "the"} and order:
            continue
        if key in KIND_WORDS and not _EXTENSION.search(token):
            kinds = KIND_WORDS[key] if not kinds else kinds & KIND_WORDS[key] or KIND_WORDS[key]
            kind_tokens.append(token)
            continue
        if key in _FILLER:
            continue
        kept.append(token)
    if kept:
        return FileQuery(" ".join(kept), kinds, order, day)
    if kind_tokens and order is None:
        # `Suche meine Präsentation`: search the word, fall back to every presentation.
        return FileQuery(" ".join(kind_tokens), kinds, order, day, kind_name=True)
    if kinds:
        return FileQuery("", kinds, order, day)
    # Nothing but filler, such as `open the file`: keep the text as typed.
    return FileQuery(raw, frozenset(), order, day)


def _order(folded: list[str]) -> str | None:
    if any(word in _OLDEST for word in folded):
        return "oldest"
    if any(word in _NEWEST for word in folded) or "most recent" in " ".join(folded):
        return "newest"
    return None
