"""Make PyAV an on-demand dependency in the Windows freezer environment."""

import hashlib
from importlib.metadata import distribution
from pathlib import Path


def main() -> None:
    speech = distribution("faster-whisper")
    audio = Path(str(speech.locate_file("faster_whisper/audio.py")))
    original = audio.read_bytes()
    if (
        speech.version != "1.2.1"
        or hashlib.sha256(original).hexdigest() != "60a1d8638f718cbf6d245aed3e5a5aa61c1f822a0b0fe9b48a7c928d47c23909"
    ):
        raise SystemExit("Review the installed faster-whisper audio source before freezing without PyAV.")

    # Luma supplies PCM arrays. These file-decoding functions retain their original behavior
    # in a source environment with PyAV and are never called by the portable application.
    modified = original.replace(b"\nimport av\n", b"\n", 1)
    for statement in (
        b"    resampler = av.audio.resampler.AudioResampler(",
        b"    iterator = iter(frames)",
        b"    fifo = av.audio.fifo.AudioFifo()",
    ):
        modified = modified.replace(statement, b"    import av\n\n" + statement, 1)
    compile(modified, str(audio), "exec")
    audio.write_bytes(modified)


if __name__ == "__main__":
    main()
