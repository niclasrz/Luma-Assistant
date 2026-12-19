"""Run recorded audio through the packaged voice worker and command router."""

import importlib.util
import json
import re
import wave
from pathlib import Path

import numpy as np
from PySide6.QtCore import QCoreApplication, QEventLoop, QTimer

from luma.gui.voice_worker import VoiceWorker


def voice_replay(output: str) -> None:
    report = Path(output)
    fixtures = json.loads(report.with_name("voice-replay-input.json").read_text(encoding="utf-8"))
    app = QCoreApplication([])
    results = []
    imports_safe = all(importlib.util.find_spec(name) is None for name in ("numba", "llvmlite"))
    for fixture in fixtures:
        path = report.with_name(fixture["file"])
        with wave.open(str(path), "rb") as recording:
            if (recording.getnchannels(), recording.getsampwidth(), recording.getframerate()) != (1, 2, 16000):
                raise ValueError("Expected a mono 16 kHz PCM speech fixture.")
            samples = np.frombuffer(recording.readframes(recording.getnframes()), dtype="<i2")
        worker = VoiceWorker(audio=samples.astype(np.float32) / 32768.0, language=fixture["language"])
        loop = QEventLoop()
        transcript: list[str] = []
        answers: list[str] = []
        errors: list[str] = []
        worker.transcript_ready.connect(transcript.append)
        worker.result_ready.connect(answers.append)
        worker.error_occurred.connect(errors.append)
        worker.finished.connect(loop.quit)
        timer = QTimer()
        timer.setSingleShot(True)
        timer.timeout.connect(loop.quit)
        timer.start(45_000)
        worker.start()
        loop.exec()
        timer.stop()
        if not worker.wait(1000):
            worker.requestInterruption()
            report.write_text(json.dumps({"timed_out": fixture, "completed": results}, indent=2), encoding="utf-8")
            if not worker.wait(5000):
                # A blocked native call can outlive the QThread wrapper.
                # Exit the disposable probe without destroying that wrapper.
                import os

                os._exit(1)
            raise SystemExit(1)
        result = {
            "file": fixture["file"],
            "transcript": transcript,
            "answers": answers,
            "errors": errors,
            "passed": bool(transcript and len(answers) == 1 and re.search(fixture["answer"], answers[0]) and not errors),
        }
        results.append(result)
        report.write_text(json.dumps({
            "input": "recorded audio replay",
            "jit_dependencies_excluded": imports_safe,
            "requests": results,
        }, indent=2), encoding="utf-8")
    app.shutdown()
    if not imports_safe or not results or not all(result["passed"] for result in results):
        raise SystemExit(1)
