"""Inspection and immutable previews. None of these operations modifies files."""

from __future__ import annotations

import hashlib
import os
import time
from collections import defaultdict
from dataclasses import dataclass
from pathlib import Path
from threading import Lock
from uuid import uuid4

from luma.maintenance import MaintenanceError, Mode
from luma.maintenance.native import (
    DirectoryId,
    Relative,
    directory_id,
    file_id,
    read_file,
)
from luma.maintenance.scope import (
    RECOVERY,
    Cancel,
    Entry,
    Identity,
    Scope,
    check_cancel,
    entries,
    key,
    safe_name,
    validate_relative,
)

MAX_MOVES = 50
HASH_BYTES = 256 * 1024 * 1024
HASH_SECONDS = 5.0
EXPIRY_SECONDS = 300


@dataclass(frozen=True, slots=True)
class Snapshot:
    scope: Scope
    mode: Mode
    entries: tuple[Entry, ...]
    duplicates: tuple[tuple[str, ...], ...]
    skipped: int
    incomplete: bool


def inspect(scope: Scope, mode: Mode, cancelled: Cancel, now: float | None = None) -> Snapshot:
    inventory = entries(scope, cancelled, now)
    if mode != "duplicates":
        return Snapshot(scope, mode, inventory.entries, (), inventory.skipped, inventory.incomplete)
    by_size = defaultdict(list)
    for entry in inventory.entries:
        if entry.movable:
            by_size[entry.identity.size].append(entry)
    deadline = time.monotonic() + HASH_SECONDS
    remaining = HASH_BYTES
    hashes: dict[tuple[int, bytes], list[str]] = defaultdict(list)
    incomplete, skipped = inventory.incomplete, inventory.skipped
    for group in by_size.values():
        if len(group) < 2:
            continue
        for entry in group:
            check_cancel(cancelled)
            if entry.identity.size > remaining or time.monotonic() >= deadline:
                incomplete = True
                continue
            try:
                verified_digest = None
                with read_file(scope, (entry.name,), entry.identity) as stream:
                    digest = hashlib.sha256()
                    count = 0
                    while (chunk := stream.read(256 * 1024)):
                        check_cancel(cancelled)
                        count += len(chunk)
                        remaining -= len(chunk)
                        if count > entry.identity.size or remaining < 0 or time.monotonic() >= deadline:
                            incomplete = True
                            break
                        digest.update(chunk)
                    else:
                        if count == entry.identity.size:
                            verified_digest = digest.digest()
                if verified_digest is not None:
                    hashes[(count, verified_digest)].append(entry.name)
            except InterruptedError:
                raise
            except (OSError, MaintenanceError):
                skipped += 1
    scope.check()
    groups = tuple(tuple(names) for names in hashes.values() if len(names) > 1)
    verified = {name for group in groups for name in group}
    return Snapshot(scope, mode, tuple(item for item in inventory.entries if item.name in verified),
                    groups, skipped, incomplete)


@dataclass(frozen=True, slots=True)
class Step:
    source: Relative
    destination: Relative
    identity: Identity
    retained: tuple[str, Identity] | None = None
    restores: str = ""


@dataclass(frozen=True, slots=True)
class Plan:
    identifier: str
    scope: Scope
    steps: tuple[Step, ...]
    directories: tuple[tuple[str, DirectoryId | None], ...]
    action: str
    expires: float


class Approval:
    """A UI-minted, one-use approval bound to the immutable plan."""

    def __init__(self, plan: Plan) -> None:
        self._plan: Plan | None = plan
        self._lock = Lock()

    def take(self, plan: Plan) -> None:
        with self._lock:
            approved, self._plan = self._plan, None
        if approved != plan or time.monotonic() >= plan.expires:
            raise MaintenanceError("Review and approve a fresh preview.")


def _listing(path: Path) -> set[str]:
    names = set()
    with os.scandir(path) as iterator:
        for index, entry in enumerate(iterator):
            if index >= 4096:
                raise MaintenanceError("The destination folder contains too many names to preview safely.")
            names.add(key(entry.name))
    return names


def unique(occupied: set[str], name: str) -> str:
    if key(name) not in occupied:
        occupied.add(key(name))
        return name
    path = Path(name)
    suffix = "".join(path.suffixes[-2:]) if name.casefold().endswith((".tar.gz", ".tar.bz2", ".tar.xz")) else path.suffix
    stem = name[:-len(suffix)] if suffix else name
    for index in range(2, 102):
        added = f" ({index}){suffix}"
        clipped = stem.encode("utf-8")[:240 - len(added.encode("utf-8"))].decode("utf-8", errors="ignore")
        candidate = clipped.rstrip(". ") + added
        if safe_name(candidate) and key(candidate) not in occupied:
            occupied.add(key(candidate))
            return candidate
    raise MaintenanceError("Too many conflicting names. Choose fewer files or move existing items first.")


def parent_snapshot(scope: Scope, labels: set[str]) -> dict[str, DirectoryId | None]:
    result = {}
    for label in sorted(labels):
        validate_relative((label, "entry"))
        try:
            result[label] = directory_id(scope, scope.path / label)
        except FileNotFoundError:
            result[label] = None
    return result


def preview(snapshot: Snapshot, names: tuple[str, ...], cancelled: Cancel) -> Plan:
    check_cancel(cancelled)
    scope = snapshot.scope
    scope.check()
    if not 1 <= len(set(names)) == len(names) <= MAX_MOVES:
        raise MaintenanceError("Select between 1 and 50 different files.")
    indexed = {entry.name: entry for entry in snapshot.entries if entry.movable}
    if not set(names) <= indexed.keys():
        raise MaintenanceError("Some selected files are no longer eligible.")
    retained: dict[str, tuple[str, Identity]] = {}
    chosen = set(names)
    for group in snapshot.duplicates:
        affected = chosen.intersection(group)
        if affected:
            keep = next((name for name in group if name not in chosen), None)
            if keep is None:
                raise MaintenanceError("Leave at least one verified copy unselected in each duplicate group.")
            for name in affected:
                retained[name] = (keep, indexed[keep].identity)
    identifier = uuid4().hex
    organize = snapshot.mode in ("downloads", "desktop")
    parents = {name: indexed[name].category if organize else RECOVERY + identifier for name in names}
    directories = parent_snapshot(scope, set(parents.values()))
    if not organize and any(value is not None for value in directories.values()):
        raise MaintenanceError("A recovery folder already exists. Preview a new batch.")
    reserved = {label: _listing(scope.path / label) if identity is not None else set()
                for label, identity in directories.items()}
    steps = []
    for name in names:
        check_cancel(cancelled)
        entry = indexed[name]
        if file_id(scope, (name,)) != entry.identity:
            raise MaintenanceError("A selected file changed. Scan the folder again.")
        label = parents[name]
        target = unique(reserved[label], name)
        steps.append(Step((name,), (label, target), entry.identity, retained.get(name)))
    return Plan(identifier, scope, tuple(steps), tuple(directories.items()), "organize" if organize else "quarantine",
                time.monotonic() + EXPIRY_SECONDS)
