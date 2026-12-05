"""Apply authorized calendar changes off the GUI thread."""

from __future__ import annotations

import json
import re
from collections.abc import Callable
from dataclasses import dataclass
from time import monotonic

from PySide6.QtCore import QObject, QThread, QTimer, Signal

from luma.agenda import sources
from luma.agenda.request import EventDraft
from luma.integrations.credentials import CredentialError
from luma.integrations.google_calendar import CalendarError
from luma.integrations.google_oauth import GoogleAuthError
from luma.integrations.http import NetworkError

# An unanswered proposal is dropped after this long.
PROPOSAL_MS = 5 * 60 * 1000
REPEATED_COMMAND_SECONDS = 30


@dataclass(frozen=True, slots=True)
class Proposal:
    draft: EventDraft
    target: sources.Target
    request_id: str = ""
    direct: bool = False


def proposal_from(payload: dict) -> Proposal:
    target = payload.get("target")
    draft = payload.get("draft")
    if not isinstance(target, dict) or not isinstance(draft, dict):
        raise TypeError("Invalid calendar proposal.")
    kind, name = target.get("kind"), target.get("name")
    if kind not in ("google", "mac", "browser") or not isinstance(name, str):
        raise ValueError("Invalid calendar target.")
    identifier, account = target.get("calendar_id", ""), target.get("account_id", "")
    request_id = payload.get("request_id", "")
    if not isinstance(identifier, str) or not isinstance(account, str) or not isinstance(request_id, str):
        raise TypeError("Invalid calendar request.")
    if request_id and not re.fullmatch(r"[0-9a-f]{32}", request_id):
        raise ValueError("Invalid calendar request identifier.")
    return Proposal(EventDraft.from_json(json.dumps(draft)), sources.Target(kind, name[:120], identifier, account),
                    request_id, payload.get("direct") is True)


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
            self.failed.emit("Calendar request cancelled. Check your calendar before trying again.")
        except NetworkError:
            self.failed.emit("Couldn't reach your calendar to verify the change. Check your calendar before trying again.")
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
        self._requests: dict[str, float] = {}
        self._recent: dict[tuple, float] = {}
        self._expiry = QTimer(self)
        self._expiry.setSingleShot(True)
        self._expiry.timeout.connect(self._expire)

    @property
    def busy(self) -> bool:
        return self._job is not None

    @staticmethod
    def _event_key(proposal: Proposal) -> tuple:
        draft, target = proposal.draft, proposal.target
        return (target, draft.title.casefold(), draft.day, draft.start, draft.end, draft.repeat)

    def propose(self, proposal: Proposal) -> bool:
        now = monotonic()
        self._requests = {key: until for key, until in self._requests.items() if until > now}
        self._recent = {key: until for key, until in self._recent.items() if until > now}
        if proposal.request_id in self._requests or (proposal.direct and self._event_key(proposal) in self._recent):
            return False
        if proposal.request_id:
            self._requests[proposal.request_id] = now + PROPOSAL_MS / 1000
        self.pending = proposal
        self._expiry.start(PROPOSAL_MS)
        return True

    def discard(self) -> None:
        self.pending = None
        self._expiry.stop()

    def approve(self) -> bool:
        """Save the pending event. False when there is none or another change is running."""
        proposal = self.pending
        if proposal is None or self.busy or proposal.target.kind == "browser":
            return False
        self.discard()
        self._recent[self._event_key(proposal)] = monotonic() + REPEATED_COMMAND_SECONDS
        self._start(lambda stop: self._add(proposal.draft, stop, kind=proposal.target.kind,
                                          target=proposal.target, request_id=proposal.request_id),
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

        self._start(remove, self._removed)
        return True

    def cancel(self) -> None:
        if self._job is not None:
            self._job.requestInterruption()

    def _added(self, proposal: Proposal, saved: sources.Saved) -> None:
        self._recent[self._event_key(proposal)] = monotonic() + REPEATED_COMMAND_SECONDS
        self.last = (proposal, saved)
        self.added.emit(proposal, saved)

    def _removed(self, proposal: Proposal) -> None:
        self._recent.pop(self._event_key(proposal), None)
        self.removed.emit(proposal)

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
