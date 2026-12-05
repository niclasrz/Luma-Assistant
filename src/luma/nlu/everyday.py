"""Deterministic phrasing for everyday requests in English and German.

Each parser returns a typed command only when the request is unambiguous, so the
same validated actions run for typed and spoken input without a model.
"""

from __future__ import annotations

import re

from luma.core.command import Command, Intent

FORMATS = {
    "heic": "HEIC", "heif": "HEIF", "jpeg": "JPEG", "jpg": "JPEG", "png": "PNG", "webp": "WEBP", "tiff": "TIFF",
    "tif": "TIFF", "bmp": "BMP", "gif": "GIF", "avif": "AVIF", "pdf": "PDF", "mp3": "MP3", "wav": "WAV",
    "flac": "FLAC", "m4a": "M4A", "aac": "AAC", "opus": "OPUS", "ogg": "OGG", "mp4": "MP4", "webm": "WEBM",
    "text": "TXT", "txt": "TXT", "plain text": "TXT", "a pdf": "PDF", "an mp3": "MP3", "an mp4": "MP4",
}
MEDIA_FORMATS = frozenset({"MP3", "WAV", "FLAC", "M4A", "AAC", "OPUS", "OGG", "MP4", "WEBM"})
_IMAGE_WORDS = r"images?|photos?|pictures?|screenshots?|pics?|bild(?:er)?|fotos?|grafik"
_KINDS = (
    ("pdf", re.compile(r"\bpdfs?\b")),
    ("media", re.compile(r"\b(?:videos?|movies?|clips?|films?|audio|songs?|recordings?|sound|music|musik|"
                         r"aufnahmen?|voice memos?|sprachmemos?)\b")),
    ("image", re.compile(rf"\b(?:{_IMAGE_WORDS})\b")),
    ("document", re.compile(r"\b(?:documents?|dokumente?|word files?)\b")),
)
_EXTENSION_KINDS = {
    **dict.fromkeys(("heic", "heif", "jpg", "jpeg", "png", "webp", "tif", "tiff", "bmp", "gif", "avif", "svg"), "image"),
    "pdf": "pdf",
    **dict.fromkeys(("mp3", "wav", "flac", "m4a", "aac", "ogg", "opus", "mp4", "mov", "m4v", "mkv", "webm",
                     "avi", "aif", "aiff"), "media"),
    **dict.fromkeys(("docx", "txt", "md", "csv", "json"), "document"),
}
_CONVERT = re.compile(
    r"(?:please\s+|can you\s+|could you\s+)?(?:convert|turn|change|export|save)\s+(?P<source>.+?)\s+"
    r"(?:to|into|as|in)\s+(?:an?\s+)?(?P<format>[a-z0-9]+(?: text)?)"
    r"(?:\s+(?:images?|files?|pictures?|photos?|pages?|format|audio|video))?",
)
_CONVERT_DE = re.compile(
    r"(?:bitte\s+)?(?:wandle|konvertiere|verwandle|exportiere|speichere)\s+(?P<source>.+?)\s+(?:in|zu|nach|als)\s+"
    r"(?:eine?n?\s+)?(?P<format>[a-z0-9]+)(?:[ -](?:bilder?|dateien?|datei|format|seiten))?(?:\s+um)?",
)
_FILLER = re.compile(
    rf"\b(?:this|that|these|those|the|my|a|an|it|one|file|files|dieses?n?|diese[mr]?|das|den|die|meine?[mnrs]?|"
    rf"eine?[mnrs]?|datei|dateien|{_IMAGE_WORDS}|pdfs?|videos?|movies?|clips?|audio|songs?|recordings?|"
    r"documents?|dokumente?|named|called|namens)\b",
)
_COPIED = re.compile(r"\b(?:copied|clipboard|kopierte\w*|zwischenablage)\b")


def _source_kind(source: str) -> str | None:
    extension = re.search(r"\.([a-z0-9]{2,5})\b", source)
    if extension and (kind := _EXTENSION_KINDS.get(extension[1])):
        return kind
    return next((kind for kind, pattern in _KINDS if pattern.search(source)), None)


def conversion(text: str) -> Command | None:
    """`convert this image to HEIC` → CONVERT with `category:FORMAT:file name`."""
    match = _CONVERT.fullmatch(text) or _CONVERT_DE.fullmatch(text)
    if match is None:
        return None
    output = FORMATS.get(match["format"])
    if output is None:
        return None
    source = match["source"]
    kind = _source_kind(source)
    if _COPIED.search(source):
        if output == "HEIC":
            return Command(Intent.CLIPBOARD_HEIC)
        return Command(Intent.CONVERT, f"image:{output}:")
    if output == "TXT" or kind == "document":
        category = "document"
    elif kind == "pdf" and output != "PDF":
        category = "pdf"
    elif kind == "media" or (kind is None and output in MEDIA_FORMATS):
        category = "media"
    else:
        category = "image"
    name = " ".join(word for word in _FILLER.sub(" ", source).split() if word not in _EXTENSION_KINDS)
    # A file name the user said or typed is looked up later in the approved index only.
    return Command(Intent.CONVERT, f"{category}:{output}:{name[:120]}")


_SELECTION_SUMMARY = re.compile(
    r"(?:summari[sz]e|sum up|give me a summary of)\s+(?:the\s+|this\s+|my\s+|what\s+)?(?:"
    r"(?:text|paragraph|passage)\s+(?:i(?:'ve| have)?\s+)?(?:just\s+)?(?:selected|highlighted|marked)|"
    r"(?:selected|highlighted|marked)\s+(?:text|paragraph|passage)|selection|i(?:'ve| have)?\s+(?:just\s+)?selected)|"
    r"fasse\s+(?:die\s+auswahl|den\s+(?:ausgewählten|markierten)\s+(?:text|absatz)|das\s+markierte)\s+zusammen",
)
_SCREEN = (
    (re.compile(r"(?:explain|what does)\s+(?:the\s+)?(?:text\s+)?(?:on|in)\s+(?:my|the)\s+screen(?:\s+(?:say|mean))?|"
                r"explain\s+what(?:'s| is)\s+on\s+(?:my|the)\s+screen|"
                r"erkläre?\s+(?:den\s+text\s+auf\s+meinem\s+bildschirm|was\s+auf\s+meinem\s+bildschirm\s+ist)"), "visual"),
    (re.compile(r"summari[sz]e\s+(?:the\s+text\s+on\s+)?(?:my|the)\s+screen|"
                r"fasse\s+(?:den\s+text\s+auf\s+)?meine[mn]?\s+bildschirm\s+zusammen"), "summarize"),
    (re.compile(r"(?:extract|copy|read)\s+(?:the\s+)?text\s+(?:from|on)\s+(?:my|the)\s+screen|"
                r"text\s+vom\s+bildschirm\s+(?:extrahieren|kopieren)"), "extract"),
)
_FILE_SEARCH = (
    re.compile(r"(?:search|look)\s+for\s+(?:this|that)\s+(?:document|file|pdf)"),
    re.compile(r"(?:search|look)\s+for\s+(?:the|a|my)\s+(?:document|file|pdf)s?\s+(?:called|named)\s+(?P<query>.+)"),
    re.compile(r"(?:search|look)\s+for\s+(?:the\s+|a\s+|my\s+)?(?P<query>.+?)\s+(?:document|file|pdf)s?"),
    re.compile(r"(?:search|look)\s+(?:my\s+)?files\s+for\s+(?P<query>.+)"),
    re.compile(r"find\s+(?:the\s+|my\s+)?(?:document|file|pdf)s?\s+(?:called|named\s+)?(?P<query>.+)"),
    re.compile(r"find\s+(?:the\s+|my\s+)?(?P<query>.+?)\s+(?:document|file|pdf)s?"),
    re.compile(r"(?:suche|finde)\s+(?:nach\s+)?(?:dem\s+|der\s+|das\s+|meine[mnr]?\s+)?(?:dokument|datei|pdf)"
               r"(?:\s+(?:namens\s+)?(?P<query>.+))?"),
    # `Find my CV`, `Suche meine Präsentation`: a possessive keeps web questions out.
    re.compile(r"(?:find|search\s+for|look\s+for|locate)\s+(?P<query>my\s+.+)"),
    re.compile(r"(?:suche|such|finde)\s+(?:nach\s+)?(?P<query>(?:meine[mnrs]?|meinem)\s+.+)"),
)
_INDEX = re.compile(
    r"(?:please\s+|can you\s+|could you\s+)?(?:"
    r"(?P<verb>re-?index|index|scan)\s+(?:all\s+)?(?:my|the)\s+(?:files|documents|folders)(?:\s+again)?|"
    r"(?P<verb2>update|refresh|rebuild|rescan|re-?create)\s+(?:my|the)\s+(?:file\s+|search\s+)?index|"
    r"(?P<verb3>update|refresh|rebuild)\s+index|rebuild\s+file\s+index|reindex)"
    r"|(?:bitte\s+)?(?:"
    r"(?:indiziere|indexiere|scanne)\s+(?:bitte\s+)?(?:alle\s+)?(?:meine|die)\s+(?:dateien|dokumente|ordner)(?:\s+neu)?|"
    r"(?P<verb_de>aktualisiere|erneuere|baue)\s+(?:bitte\s+)?(?:meinen|den)\s+(?:datei|such)?index(?:\s+neu(?:\s+auf)?)?|"
    r"(?:datei|such)?index\s+(?P<verb_de2>aktualisieren|erneuern|neu\s+aufbauen)|"
    r"(?:dateien|meine\s+dateien)\s+(?:neu\s+)?indizieren)"
)
_DEICTIC = frozenset({"this", "that", "it", "dieses", "dies", "das"})
_CALENDAR = re.compile(
    r"(?:what(?:'s| is)|show(?: me)?|read)\s+(?:on\s+)?my\s+(?:calendar|schedule|agenda)(?:\s+for)?(?:\s+(?P<when>today|tomorrow))?|"
    r"what(?:'s| is)\s+on\s+my\s+(?:calendar|schedule|agenda)(?:\s+for)?(?:\s+(?P<when2>today|tomorrow))?|"
    r"(?:what|which)\s+(?:meetings|events|appointments)\s+do\s+i\s+have\s+(?P<when3>today|tomorrow)|"
    r"was\s+steht\s+(?P<wann>heute|morgen)\s+(?:in|auf)\s+meinem\s+kalender|"
    r"was\s+steht\s+(?:in|auf)\s+meinem\s+kalender(?:\s+(?:für\s+)?(?P<wann2>heute|morgen))?|"
    r"(?:welche\s+termine\s+habe\s+ich|zeige?\s+meine\s+termine(?:\s+für)?)\s+(?P<wann3>heute|morgen)",
)


def selection_summary(text: str) -> bool:
    return _SELECTION_SUMMARY.fullmatch(text) is not None


def screen_mode(text: str) -> str | None:
    return next((mode for pattern, mode in _SCREEN if pattern.fullmatch(text)), None)


def file_search(text: str) -> Command | None:
    for pattern in _FILE_SEARCH:
        if match := pattern.fullmatch(text):
            query = (match.groupdict().get("query") or "").strip(" .?!\"'")
            query = re.sub(r"^(?:my|meine[mnrs]?|meinem)\s+", "", query)
            words = query.split()
            if words and words[0] in _DEICTIC:
                query = " ".join(words[1:])
            if query in _DEICTIC or re.fullmatch(r"(?:large|duplicate|big)", query):
                query = ""
            return Command(Intent.SEARCH_FILES, query[:200])
    return None


def calendar_day(text: str) -> Command | None:
    match = _CALENDAR.fullmatch(text)
    if match is None:
        return None
    when = next((value for value in match.groupdict().values() if value), "today")
    return Command(Intent.OPEN_CALENDAR, {"heute": "today", "morgen": "tomorrow"}.get(when, when))


def index_request(text: str) -> str | None:
    """`Index my files` → `update`; `Rebuild my file index` → `rebuild`."""
    match = _INDEX.fullmatch(text)
    if match is None:
        return None
    rebuild = (match["verb2"] in {"rebuild", "recreate", "re-create"} or match["verb3"] == "rebuild"
               or text.startswith("rebuild") or match["verb_de"] == "baue" or match["verb_de2"] == "neu aufbauen"
               or text.endswith(" neu auf"))
    return "rebuild" if rebuild else "update"
