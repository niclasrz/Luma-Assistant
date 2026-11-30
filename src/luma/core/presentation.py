"""Supplementary result data from a verified action, independent of the UI."""

from dataclasses import dataclass


@dataclass(frozen=True, slots=True)
class ResultCard:
    title: str
    rows: tuple[str, ...]
