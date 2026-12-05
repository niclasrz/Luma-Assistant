"""Organize the Desktop into category folders as one plan the user approves.

Only loose files of a known kind move: folders, apps, installers, links, lock files and anything
changed in the last minute stay where they are. Nothing moves until the user approves the exact
plan, and every move is journaled so it can be undone.
"""

from __future__ import annotations

from collections import Counter
from dataclasses import dataclass
from pathlib import Path

from luma.maintenance.plans import MAX_MOVES, Plan, inspect, preview
from luma.maintenance.scope import Cancel, Scope, key


@dataclass(frozen=True, slots=True)
class Proposal:
    plan: Plan
    # Destination folders with how many files each receives, largest first.
    folders: tuple[tuple[str, int], ...]
    # Eligible files left for a later round because one plan moves at most MAX_MOVES.
    remaining: int

    @property
    def count(self) -> int:
        return len(self.plan.steps)

    def summary(self) -> tuple[str, ...]:
        files = "1 file" if self.count == 1 else f"{self.count} files"
        folders = "1 folder" if len(self.folders) == 1 else f"{len(self.folders)} folders"
        rows = [f"Move {files} into {folders}", " · ".join(f"{name} {count}" for name, count in self.folders)]
        if self.remaining:
            rows.append(f"{self.remaining} more after this round")
        return tuple(rows)


def desktop_folder(home: Path | None = None) -> Path:
    return (home or Path.home()) / "Desktop"


def propose(cancelled: Cancel, folder: Path | None = None, home: Path | None = None) -> Proposal | None:
    """Plan moves for the Desktop's loose files, or None when nothing needs to move."""
    scope = Scope.grant(folder or desktop_folder(home), home)
    snapshot = inspect(scope, "desktop", cancelled)
    eligible = [entry for entry in snapshot.entries if entry.movable and entry.category != "Other"]
    if not eligible:
        return None
    chosen = sorted(eligible, key=lambda entry: (entry.category, key(entry.name)))[:MAX_MOVES]
    plan = preview(snapshot, tuple(entry.name for entry in chosen), cancelled)
    folders = Counter(step.destination[0] for step in plan.steps)
    ordered = tuple(sorted(folders.items(), key=lambda item: (-item[1], item[0])))
    return Proposal(plan, ordered, len(eligible) - len(chosen))
