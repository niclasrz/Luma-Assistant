"""Bounded plain-text extraction from explicitly selected local documents."""

import os
import stat
import zipfile
from collections.abc import Callable, Iterator
from dataclasses import dataclass
from io import BytesIO
from pathlib import Path
from xml.etree import ElementTree

SUPPORTED_DOCUMENTS = (".txt", ".md", ".csv", ".json", ".docx", ".pdf")
MAX_DOCUMENT_BYTES = 16_000_000
MAX_TEXT_LENGTH = 32_000
_WORD = "{http://schemas.openxmlformats.org/wordprocessingml/2006/main}"


class DocumentError(ValueError):
    """The selected document could not be read safely."""


@dataclass(frozen=True, slots=True)
class DocumentText:
    text: str
    truncated: bool


def _check_stop(stop: Callable[[], bool] | None) -> None:
    if stop is not None and stop():
        raise InterruptedError("Document reading cancelled.")


def _docx_paragraphs(data: bytes) -> Iterator[str]:
    try:
        with zipfile.ZipFile(BytesIO(data)) as doc:
            member = doc.getinfo("word/document.xml")
            if member.file_size > 4_000_000:
                raise DocumentError("The document body exceeds the 4 MB extraction limit.")
            with doc.open(member) as xml:
                source = xml.read(4_000_001).decode("utf-8-sig")
        if "<!DOCTYPE" in source or "<!ENTITY" in source:
            raise DocumentError("Document type declarations are unsupported.")
        root = ElementTree.fromstring(source)
    except (KeyError, zipfile.BadZipFile, ElementTree.ParseError, UnicodeError, RuntimeError, OSError) as error:
        raise DocumentError("Could not read the DOCX document body.") from error
    for paragraph in root.iter(f"{_WORD}p"):
        yield "".join(item.text or "" for item in paragraph.iter(f"{_WORD}t"))


def _pdf_pages(data: bytes) -> Iterator[str | None]:
    from PySide6.QtCore import QBuffer, QByteArray, QIODevice

    try:
        from PySide6.QtPdf import QPdfDocument
    except ImportError as error:
        raise DocumentError("This build does not include the PDF reader.") from error

    content = QByteArray(data)
    device = QBuffer(content)
    if not device.open(QIODevice.OpenModeFlag.ReadOnly):
        raise DocumentError("Could not open the PDF.")
    document = QPdfDocument()
    try:
        document.load(device)
        if document.status() != QPdfDocument.Status.Ready or document.pageCount() == 0:
            raise DocumentError("Choose a readable, unlocked PDF.")
        for page in range(min(document.pageCount(), 100)):
            yield document.getAllText(page).text()
        if document.pageCount() > 100:
            yield None
    finally:
        document.close()
        device.close()


def read_document(
    path: Path, *, approve: Callable[[], bool] | None = None,
    stop_requested: Callable[[], bool] | None = None,
) -> DocumentText:
    _check_stop(stop_requested)
    suffix = path.suffix.casefold()
    if suffix not in SUPPORTED_DOCUMENTS:
        raise DocumentError("Choose PDF, DOCX, text, Markdown, CSV or JSON.")
    flags = os.O_RDONLY | getattr(os, "O_BINARY", 0) | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0)
    fd = os.open(path, flags)
    with os.fdopen(fd, "rb") as stream:
        info = os.fstat(stream.fileno())
        if (
            not stat.S_ISREG(info.st_mode) or not os.path.samestat(info, path.stat(follow_symlinks=False))
            or (approve is not None and not approve())
        ):
            raise DocumentError("Choose an available file that Luma has permission to read.")
        if info.st_size > MAX_DOCUMENT_BYTES:
            raise DocumentError("Choose a document up to 16 MB.")
        data = stream.read(MAX_DOCUMENT_BYTES + 1)
    _check_stop(stop_requested)
    if len(data) > MAX_DOCUMENT_BYTES:
        raise DocumentError("Choose a document up to 16 MB.")
    if suffix == ".docx":
        parts = _docx_paragraphs(data)
    elif suffix == ".pdf":
        parts = _pdf_pages(data)
    else:
        try:
            encoding = "utf-16" if data.startswith((b"\xff\xfe", b"\xfe\xff")) else "utf-8-sig"
            parts = iter((data.decode(encoding),))
        except UnicodeError as error:
            raise DocumentError("Save this text file as UTF-8 or UTF-16 and try again.") from error
    extracted, remaining, truncated = [], MAX_TEXT_LENGTH, False
    for part in parts:
        _check_stop(stop_requested)
        if part is None:
            truncated = True
            break
        text = part.strip()
        if text:
            extracted.append(text[:remaining])
            if len(text) + 2 > remaining:
                truncated = True
                break
            remaining -= len(text) + 2
    text = "\n\n".join(extracted)
    if not text:
        raise DocumentError("This document contains no extractable text. Scans require OCR.")
    return DocumentText(text, truncated)
