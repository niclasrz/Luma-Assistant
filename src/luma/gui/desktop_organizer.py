"""Organize the Desktop once the user approves the exact plan.

The organizer inspects the Desktop off the main thread and holds one proposal until the user
approves, reviews or dismisses it, or until the plan expires. Approving moves only the files in
that plan, each move is journaled, and the last batch can be undone.
"""

from __future__ import annotations

import sys
import time
from collections.abc import Callable
from importlib import import_module
from math import ceil
from pathlib import Path

from PySide6.QtCore import QObject, Qt, QTimer, Signal

from luma.gui.maintenance_panel import MaintenanceJob, open_journal
from luma.maintenance.journal import Journal, Outcome
from luma.maintenance.organize import Proposal, propose
from luma.maintenance.plans import Approval, Plan
from luma.maintenance.scope import Cancel, Scope


def moved_summary(outcome: Outcome) -> tuple[str, ...]:
    """Short rows for the island and the reply, such as ("Moved 4 files", "Documents 2 · Audio 2")."""
    folders: dict[str, int] = {}
    for step in outcome.moved:
        folders[step.destination[0]] = folders.get(step.destination[0], 0) + 1
    moved = len(outcome.moved)
    rows = ["Moved 1 file" if moved == 1 else f"Moved {moved} files"]
    if folders:
        rows.append(" · ".join(f"{name} {count}" for name, count in sorted(folders.items(), key=lambda i: (-i[1], i[0]))))
    if outcome.skipped:
        rows.append(f"{len(outcome.skipped)} left in place because they changed")
    return tuple(rows)


class DesktopOrganizer(QObject):
    proposed = Signal(object)  # Proposal
    tidy = Signal()
    organized = Signal(object)  # Outcome
    restored = Signal(object)  # Outcome
    failed = Signal(str)
    # The proposal expired before the user answered; nothing moved.
    expired = Signal()

    def __init__(self, parent: QObject | None = None, *, journal: Callable[[], Journal] = open_journal,
                 home: Path | None = None) -> None:
        super().__init__(parent)
        self._journal = journal
        # Only tests pass a home; the app always organizes the signed-in user's Desktop.
        self._home = home
        self._worker: MaintenanceJob | None = None
        self.pending: Proposal | None = None
        # The scope of the last batch this organizer moved, for Undo.
        self.last_scope: Scope | None = None
        self._expiry = QTimer(self)
        self._expiry.setSingleShot(True)
        self._expiry.timeout.connect(self._expire)
        if sys.platform == "darwin":
            # The folder checks use Foundation; a first import inside the worker thread can stall.
            import_module("Foundation")

    @property
    def busy(self) -> bool:
        return self._worker is not None

    def start(self) -> bool:
        """Look at the Desktop and propose a plan. False while another step is running."""
        if self.busy:
            return False
        self.discard()
        home = self._home
        self._run(lambda cancelled: propose(cancelled, home=home), self._proposed)
        return True

    def approve(self) -> bool:
        """Move the files in the pending plan. The approval is spent by this move."""
        proposal = self.pending
        if proposal is None or self.busy:
            return False
        if time.monotonic() >= proposal.plan.expires:
            self._expire()
            return False
        self.discard()
        plan = proposal.plan
        approval = Approval(plan)
        self._run(lambda cancelled: self._apply(plan, approval, cancelled),
                  lambda value: self._organized(plan.scope, value))
        return True

    def undo(self) -> bool:
        """Put the last organized batch back where it was."""
        scope = self.last_scope
        if scope is None or self.busy:
            return False

        def restore(cancelled: Cancel) -> Outcome | None:
            plan = self._journal().restore_preview(scope, cancelled)
            return None if plan is None else self._apply(plan, Approval(plan), cancelled)

        self._run(restore, self._restored)
        return True

    def take(self) -> Plan | None:
        """Hand the pending plan to a full review, which asks for its own approval."""
        proposal = self.pending
        self.discard()
        return None if proposal is None else proposal.plan

    def discard(self) -> None:
        self.pending = None
        self._expiry.stop()

    def cancel(self) -> None:
        self.discard()
        if self._worker is not None:
            self._worker.requestInterruption()

    def _apply(self, plan: Plan, approval: Approval, cancelled: Cancel) -> Outcome:
        return self._journal().apply(plan, approval, cancelled)

    def _run(self, operation: Callable[[Cancel], object], complete: Callable[[object], None]) -> None:
        worker = self._worker = MaintenanceJob(operation, self)

        def result(value: object, error: str) -> None:
            if error:
                self.failed.emit(error)
            else:
                complete(value)

        worker.completed.connect(result, Qt.ConnectionType.QueuedConnection)
        worker.finished.connect(self._finished)
        worker.finished.connect(worker.deleteLater)
        worker.start()

    def _finished(self) -> None:
        self._worker = None

    def _proposed(self, value: object) -> None:
        if value is None:
            self.tidy.emit()
            return
        assert isinstance(value, Proposal)
        self.pending = value
        self._expiry.start(max(1, ceil((value.plan.expires - time.monotonic()) * 1000)))
        self.proposed.emit(value)

    def _organized(self, scope: Scope, value: object) -> None:
        assert isinstance(value, Outcome)
        if value.moved:
            self.last_scope = scope
        self.organized.emit(value)

    def _restored(self, value: object) -> None:
        if value is None:
            self.failed.emit("There is nothing to undo on your Desktop.")
            return
        assert isinstance(value, Outcome)
        self.last_scope = None
        self.restored.emit(value)

    def _expire(self) -> None:
        if self.pending is not None:
            self.discard()
            self.expired.emit()
