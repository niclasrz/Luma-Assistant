"""Record audio and process spoken commands outside the GUI thread."""

import logging
import re
import sqlite3
from pathlib import Path
from threading import Event

import numpy as np
from PySide6.QtCore import QObject, QThread, Signal

from luma.ai.chat import local_chat_reply
from luma.audio.microphone import record_audio
from luma.audio.speech_to_text import transcribe_audio
from luma.core.command import Intent
from luma.core.controller import process_command
from luma.core.presentation import ResultCard
from luma.knowledge import Citation, current_answer
from luma.nlu.router import route_command
from luma.paths import application_settings, database_path
from luma.search.matcher import AmbiguousFiles, can_open_indexed
from luma.web.search import Need, plan_lookup, refers_back


def _strip_wake_prefix(text: str) -> str:
    return re.sub(r"^(?:hey )?luma(?:[,.!:]\s*|\s+)", "", text, flags=re.IGNORECASE).strip()


def _german_hint(text: str) -> bool:
    words = set(text.casefold().split())
    return bool(words & {"bitte", "datei", "wie", "ist", "das", "wetter", "rechne", "öffne", "draussen"})


def _is_question(text: str) -> bool:
    return text.endswith("?") or re.match(
        r"^(?:what|who|when|where|why|how|which|give me|tell me|wer|was|wann|wo|wie|warum|welche[rns]?)\b",
        text, re.IGNORECASE,
    ) is not None


class VoiceWorker(QThread):
    files_ready = Signal(object)
    file_opened = Signal(object, object)
    tool_requested = Signal(str)
    selection_ready = Signal(object, str)
    processing_started = Signal()
    transcript_ready = Signal(str)
    progress = Signal(str, int)
    result_ready = Signal(str)
    error_occurred = Signal(str)

    def __init__(
        self, microphone_name: str | None = None, *,
        selection_context: object | None = None, audio: np.ndarray | None = None,
        push_to_talk: bool = False, language: str | None = None,
    ) -> None:
        super().__init__()
        self.microphone_name = microphone_name
        self.selection_context = selection_context
        self.audio = audio
        self.language = language
        self.citation: Citation | None = None
        self.result_card: ResultCard | None = None
        self.public_preview = False
        self.sources: tuple[Citation, ...] = ()
        self._released = Event() if push_to_talk else None

    def finish_recording(self) -> None:
        if self._released is not None:
            self._released.set()

    def _remember_source(self, citation: Citation) -> None:
        self.citation = citation

    def _remember_sources(self, sources: tuple[Citation, ...]) -> None:
        self.sources = sources
        if sources and self.citation is None:
            self.citation = sources[0]

    def _set_result_card(self, card: ResultCard) -> None:
        self.result_card = card

    def run(self) -> None:
        try:
            audio = self.audio if self.audio is not None else record_audio(
                device_name=self.microphone_name,
                stop_requested=self.isInterruptionRequested,
                finish_requested=self._released.is_set if self._released is not None else None,
            )
            if self.isInterruptionRequested():
                return
            self.processing_started.emit()

            used_german = self.language == "de"
            if self.language is not None:
                transcript = transcribe_audio(audio, language=self.language)
            else:
                try:
                    transcript = transcribe_audio(audio)
                except ValueError:
                    used_german = True
                    transcript = transcribe_audio(audio, language="de")

            if self.isInterruptionRequested():
                return

            if self.audio is not None:
                transcript = _strip_wake_prefix(transcript)
                if not transcript or transcript.casefold().rstrip(".!?") == "luma":
                    self.error_occurred.emit("No command detected after the wake word.")
                    return
            if self.selection_context is not None:
                self.selection_ready.emit(self.selection_context, transcript)
                return

            if (self.language is None and not used_german and route_command(transcript).intent is Intent.UNKNOWN
                    and _german_hint(transcript)):
                # A second transcription pass is an optional improvement.
                # An error on the second pass must not discard a valid first result.
                try:
                    german_transcript = transcribe_audio(audio, language="de")
                except Exception:
                    logging.getLogger(__name__).debug("Optional German transcription failed", exc_info=True)
                else:
                    if self.audio is not None:
                        german_transcript = _strip_wake_prefix(german_transcript)
                    if route_command(german_transcript).intent is not Intent.UNKNOWN:
                        transcript = german_transcript

            if self.isInterruptionRequested():
                return
            self.transcript_ready.emit(transcript)
            outcome: list[bool] = []
            online = application_settings().value("online_knowledge_enabled", False, type=bool) is True
            intent = route_command(transcript).intent
            plan = plan_lookup(transcript)
            public = plan.need not in (Need.LOCAL, Need.SECRET)
            if intent is Intent.WEATHER:
                self.progress.emit("weather", 0)
            if intent is Intent.UNKNOWN and public:
                lookup = current_answer(transcript, enabled=online, stop_requested=self.isInterruptionRequested)
                if lookup is not None:
                    if not self.isInterruptionRequested():
                        self.citation = lookup.citation
                        self.public_preview = lookup.citation is not None
                        self.result_ready.emit(lookup.text)
                    return
            response = process_command(
                transcript, source="voice", on_file_opened=self.file_opened.emit,
                on_tool_opened=self.tool_requested.emit, stop_requested=self.isInterruptionRequested,
                on_outcome=outcome.append, on_card=self._set_result_card, on_source=self._remember_source,
            )
            if outcome == [False] and response == "Unknown command." and (
                _is_question(transcript) or plan.online or refers_back(transcript)
            ):
                response = local_chat_reply(
                    transcript, (), online=online, stop_requested=self.isInterruptionRequested,
                    on_citation=self._remember_source, on_sources=self._remember_sources,
                    on_progress=self.progress.emit,
                )
                self.public_preview = public and bool(self.citation or self.sources)
                outcome[0] = True
            if self.isInterruptionRequested():
                return
            if intent in {Intent.WINDOW, Intent.DIAGNOSTICS, Intent.SELECTED_SUMMARY} and outcome == [True]:
                return
            (self.error_occurred if outcome == [False] else self.result_ready).emit(response)
        except AmbiguousFiles as error:
            if not self.isInterruptionRequested():
                self.files_ready.emit(error.search)
        except InterruptedError:
            return
        except Exception as error:
            logging.getLogger(__name__).debug("Voice processing failed", exc_info=True)
            if not self.isInterruptionRequested():
                self.error_occurred.emit(str(error))


class FileOpenWorker(QThread):
    result_ready = Signal(str)

    opened = Signal(object)

    def __init__(self, path: Path, parent: QObject | None = None, *, db_path: Path | None = None):
        super().__init__(parent)
        self.path = path
        self.db_path = db_path

    def run(self) -> None:
        from luma.actions.files import open_file_error
        try:
            db = self.db_path if self.db_path is not None else database_path()
            error = (open_file_error(self.path) if can_open_indexed(self.path, db)
                     else f"File is no longer available in the approved index: {self.path}")
        except (OSError, sqlite3.Error) as exc:
            error = str(exc)
        if error is None:
            self.opened.emit(self.path)
        self.result_ready.emit(error or f"Opened file: {self.path}")
