"""Save an approved calendar event off the main thread, and remove it again on Undo.

The writer holds one proposal at a time. Nothing is saved until the user approves it in the
Dynamic Island or the confirmation dialog, and a proposal left unanswered expires.
"""

from __future__ import annotations

import json
from collections.abc import Callable
from dataclasses import dataclass

from PySide6.QtCore import QObject, QThread, QTimer, Signal

from luma.agenda import sources
from luma.agenda.request import EventDraft
from luma.integrations.credentials import CredentialError
from luma.integrations.google_calendar import CalendarError
from luma.integrations.google_oauth import GoogleAuthError
from luma.integrations.http import NetworkError

# An unanswered proposal is dropped after this long.
PROPOSAL_MS = 5 * 60 * 1000


@dataclass(frozen=True, slots=True)
class Proposal:
    draft: EventDraft
    target: sources.Target


def proposal_from(payload: dict) -> Proposal:
    target = payload.get("target")
    draft = payload.get("draft")
    if not isinstance(target, dict) or not isinstance(draft, dict):
        raise TypeError("Invalid calendar proposal.")
    kind, name = target.get("kind"), target.get("name")
    if kind not in ("google", "mac", "browser") or not isinstance(name, str):
        raise ValueError("Invalid calendar target.")
    return Proposal(EventDraft.from_json(json.dumps(draft)), sources.Target(kind, name[:120]))


class _Job(QThread):
    done = Signal(object)
    failed = Signal(str)

    def __init__(self, work: Callable[[Callable[[], bool]], object], parent: QObject) -> None:
        super().__init__(parent)
        self._work = work

    def run(self) -> None:
        try:
            self.done.emit(self._work(self.isInterruptionRequested))
        except InterruptedError:
            self.failed.emit("Cancelled. Nothing changed in your calendar.")
        except NetworkError:
            self.failed.emit("Couldn't reach your calendar. Check your internet connection; nothing was added.")
        except (CalendarError, CredentialError, GoogleAuthError, OSError) as error:
            self.failed.emit(str(error) or "Calendar did not accept the change.")


class AgendaWriter(QObject):
    added = Signal(object, object)  # Proposal, sources.Saved
    removed = Signal(object)  # Proposal
    failed = Signal(str)
    expired = Signal()

    def __init__(self, parent: QObject | None = None, *,
                 add: Callable[..., sources.Saved] = sources.add,
                 undo: Callable[..., None] = sources.undo) -> None:
        super().__init__(parent)
        self._add = add
        self._undo = undo
        self._job: _Job | None = None
        self.pending: Proposal | None = None
        self.last: tuple[Proposal, sources.Saved] | None = None
        self._expiry = QTimer(self)
        self._expiry.setSingleShot(True)
        self._expiry.timeout.connect(self._expire)

    @property
    def busy(self) -> bool:
        return self._job is not None

    def propose(self, proposal: Proposal) -> None:
        self.pending = proposal
        self._expiry.start(PROPOSAL_MS)

    def discard(self) -> None:
        self.pending = None
        self._expiry.stop()

    def approve(self) -> bool:
        """Save the pending event. False when there is none or another change is running."""
        proposal = self.pending
        if proposal is None or self.busy or proposal.target.kind == "browser":
            return False
        self.discard()
        kind = proposal.target.kind
        self._start(lambda stop: self._add(proposal.draft, stop, kind=kind),
                    lambda saved: self._added(proposal, saved))
        return True

    def undo(self) -> bool:
        if self.last is None or self.busy:
            return False
        proposal, saved = self.last
        self.last = None

        def remove(stop: Callable[[], bool]) -> Proposal:
            self._undo(saved, proposal.draft.title, stop)
            return proposal

        self._start(remove, self.removed.emit)
        return True

    def cancel(self) -> None:
        if self._job is not None:
            self._job.requestInterruption()

    def _added(self, proposal: Proposal, saved: sources.Saved) -> None:
        self.last = (proposal, saved)
        self.added.emit(proposal, saved)

    def _start(self, work: Callable[[Callable[[], bool]], object], finished: Callable[..., None]) -> None:
        job = _Job(work, self)
        self._job = job
        # Free the writer before announcing the result, so Undo works the moment it is offered.
        job.done.connect(self._release)
        job.done.connect(finished)
        job.failed.connect(self.failed)
        job.finished.connect(self._release)
        job.finished.connect(job.deleteLater)
        job.start()

    def _release(self, _result: object = None) -> None:
        # A job still winding down must not free the writer from the job that followed it.
        if self.sender() is self._job:
            self._job = None

    def _expire(self) -> None:
        if self.pending is not None:
            self.pending = None
            self.expired.emit()
