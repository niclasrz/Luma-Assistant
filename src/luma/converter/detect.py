"""Recognize a file from its content before choosing a converter.

Extensions are only a tiebreaker for container formats that share a signature
(DOCX is a ZIP archive, text has none). Media files map to the same FFmpeg
demuxer allowlist the converter already enforces.
"""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import Literal

from luma.converter.images import ConversionError

Category = Literal["image", "pdf", "media", "document"]
CATEGORY_NAMES: dict[Category, str] = {
    "image": "Images", "pdf": "PDF", "media": "Audio and video", "document": "Files and documents",
}
_HEIF_BRANDS = frozenset({b"heic", b"heix", b"hevc", b"hevx", b"heim", b"heis", b"mif1", b"msf1"})
_AUDIO_BRANDS = frozenset({b"M4A ", b"M4B ", b"M4P ", b"F4A "})
_TEXT_SUFFIXES = frozenset({".txt", ".md", ".csv", ".json"})
UNSUPPORTED = "Choose an image, PDF, audio or video file, or a DOCX or text document."


class UnsupportedFile(ConversionError):
    """The file exists but no local converter accepts its content."""


@dataclass(frozen=True, slots=True)
class FileType:
    category: Category
    name: str
    demuxer: str = ""
    video: bool = False
    heif: bool = False
    svg: bool = False


def _iso_media(head: bytes) -> FileType | None:
    if head[4:8] != b"ftyp":
        return None
    size = int.from_bytes(head[:4], "big")
    brands = {head[8:12]} | {head[index:index + 4] for index in range(16, min(max(size, 16), len(head)), 4)}
    if brands & {b"avif", b"avis"}:
        return FileType("image", "AVIF image")
    if brands & _HEIF_BRANDS:
        return FileType("image", "HEIC image", heif=True)
    if head[8:12] in _AUDIO_BRANDS:
        return FileType("media", "M4A audio", "mov")
    return FileType("media", "QuickTime video" if head[8:12] == b"qt  " else "MP4 video", "mov", video=True)


def _signature(head: bytes) -> FileType | None:
    if b"%PDF-" in head[:1024]:
        return FileType("pdf", "PDF document")
    if head.startswith(b"\x89PNG\r\n\x1a\n"):
        return FileType("image", "PNG image")
    if head.startswith(b"\xff\xd8\xff"):
        return FileType("image", "JPEG image")
    if head[:6] in (b"GIF87a", b"GIF89a"):
        return FileType("image", "GIF image")
    if head[:4] in (b"II*\x00", b"MM\x00*"):
        return FileType("image", "TIFF image")
    if head.startswith(b"RIFF"):
        return {
            b"WEBP": FileType("image", "WebP image"),
            b"WAVE": FileType("media", "WAV audio", "wav"),
            b"AVI ": FileType("media", "AVI video", "avi", video=True),
        }.get(head[8:12])
    if head.startswith(b"FORM") and head[8:12] in (b"AIFF", b"AIFC"):
        return FileType("media", "AIFF audio", "aiff")
    if head.startswith(b"fLaC"):
        return FileType("media", "FLAC audio", "flac")
    if head.startswith(b"OggS"):
        return FileType("media", "Ogg audio", "ogg")
    if head.startswith(b"\x1a\x45\xdf\xa3"):
        webm = b"webm" in head[:64]
        return FileType("media", "WebM video" if webm else "Matroska video", "matroska", video=True)
    if head.startswith(b"ID3"):
        return FileType("media", "MP3 audio", "mp3")
    if len(head) > 1 and head[0] == 0xFF and head[1] & 0xE0 == 0xE0:
        # MPEG audio frame sync; layer bits 00 mark an ADTS AAC stream.
        if head[1] & 0x06 == 0:
            return FileType("media", "AAC audio", "aac")
        return FileType("media", "MP3 audio", "mp3")
    return _iso_media(head)


def _text(head: bytes) -> str | None:
    if b"\x00" in head:
        return None
    try:
        return head.decode("utf-8")
    except UnicodeDecodeError:
        # The sample may end inside a multi-byte character.
        try:
            return head[:-3].decode("utf-8")
        except UnicodeDecodeError:
            return None


def detect(path: Path) -> FileType:
    """Identify the converter category for an existing regular file."""
    path = Path(path)
    name = path.name or str(path)
    if path.is_symlink() or not path.is_file():
        raise UnsupportedFile(f"{name} is not a regular file. Choose the file itself, not a folder or alias.")
    try:
        with path.open("rb") as stream:
            head = stream.read(4096)
    except OSError as error:
        raise UnsupportedFile(f"Luma cannot read {name}. Check its permissions.") from error
    if not head:
        raise UnsupportedFile(f"{name} is empty.")
    suffix = path.suffix.casefold()
    if (found := _signature(head)) is not None:
        return found
    text = _text(head)
    if text is not None and "<svg" in text[:1024] and text.lstrip("﻿ \t\r\n").startswith(("<?xml", "<svg", "<!--")):
        return FileType("image", "SVG image", svg=True)
    if head.startswith(b"PK\x03\x04") and suffix == ".docx":
        return FileType("document", "Word document")
    if text is not None and suffix in _TEXT_SUFFIXES:
        return FileType("document", f"{suffix[1:].upper()} text")
    from PIL import Image, UnidentifiedImageError

    try:
        with Image.open(path) as image:
            kind = image.format
    except (UnidentifiedImageError, OSError, SyntaxError, ValueError, Image.DecompressionBombError):
        kind = None
    if kind:
        return FileType("image", f"{kind} image")
    raise UnsupportedFile(f"Luma can't convert {name}: its content is not a supported format. {UNSUPPORTED}")


def image_suffixes() -> tuple[str, ...]:
    """Extensions of every image type the loaders accept, for file dialogs."""
    from PIL import Image

    Image.init()
    readable = {suffix for suffix, kind in Image.registered_extensions().items() if kind in Image.OPEN}
    return tuple(sorted(readable | {".heic", ".heif", ".svg"}))


def dialog_filter(label: str, suffixes: tuple[str, ...] | list[str]) -> str:
    patterns = " ".join(f"*{suffix}" for suffix in suffixes)
    return f"{label} ({patterns});;All files (*)"
