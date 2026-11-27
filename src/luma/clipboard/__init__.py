"""Bounded clipboard payloads and lazy platform access."""

import sys
from collections.abc import Collection
from dataclasses import dataclass
from pathlib import PureWindowsPath
from typing import Literal
from urllib.parse import urlsplit

MAX_TEXT_BYTES = 64 * 1024
MAX_IMAGE_BYTES = 8 * 1024 * 1024
MAX_CLIPBOARD_PIXELS = 12_000_000
TTL_DAYS = (1, 7, 30)

Kind = Literal["text", "link", "image"]


class ClipboardError(ValueError):
    """A clipboard operation cannot safely proceed."""


@dataclass(frozen=True, slots=True)
class Item:
    kind: Kind
    data: bytes


def text_item(text: str) -> Item:
    try:
        data = text.encode("utf-8")
    except UnicodeError as error:
        raise ClipboardError("The clipboard contains invalid Unicode text.") from error
    if not text.strip() or "\0" in text or len(data) > MAX_TEXT_BYTES:
        raise ClipboardError("Copy nonempty text of at most 64 KiB.")
    address = text.strip()
    try:
        link = not any(c.isspace() for c in address) and urlsplit(address).scheme in ("http", "https") and bool(urlsplit(address).hostname)
    except ValueError:
        link = False
    return Item("link" if link else "text", data)


def excluded_app(identity: str, exclusions: Collection[str]) -> bool:
    identity = identity.casefold()
    return bool(identity) and (
        identity in exclusions or PureWindowsPath(identity).name in exclusions
    )


def read_current(
    exclusions: Collection[str], *, image_only: bool = False, explicit: bool = True,
    recording_apps: Collection[str] = (),
) -> Item:
    platform = sys.platform
    if platform == "win32":
        from luma.clipboard.windows import read_windows

        return read_windows(exclusions, image_only=image_only, recording_apps=recording_apps)
    if platform == "darwin":
        from luma.clipboard.macos import read_macos

        return read_macos(exclusions, image_only=image_only, explicit=explicit)
    raise ClipboardError("Clipboard import is unavailable on this platform.")


def verify_item(item: Item) -> Item:
    if item.kind == "image":
        from luma.converter.images import (
            ClipboardImage,
            ConversionError,
            load_clipboard_image,
        )

        try:
            frame = load_clipboard_image(ClipboardImage(item.data))
            frame.close()
        except ConversionError as error:
            raise ClipboardError(str(error)) from error
    else:
        try:
            return text_item(item.data.decode("utf-8"))
        except UnicodeError as error:
            raise ClipboardError("The clipboard contains invalid Unicode text.") from error
    return item
