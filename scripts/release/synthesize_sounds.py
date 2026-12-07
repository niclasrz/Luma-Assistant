"""Rebuild Luma's lossless stereo interaction sound assets."""

import math
import wave
from array import array
from pathlib import Path
from sys import byteorder

SOUNDS = {
    "startup": ((261.63, 0, .37), (392, .053, .34), (523.25, .103, .35), (659.25, .168, .34)),
    "shutdown": ((440, 0, .19), (293.66, .08, .23)),
    "wake": ((392, 0, .13), (587.33, .037, .16)),
    "listening": ((493.88, 0, .12),),
    "accepted": ((349.23, 0, .12), (523.25, .033, .14)),
    "response": ((440, 0, .16), (554.37, .045, .18)),
    "task": ((392, 0, .16), (493.88, .047, .17), (587.33, .098, .21)),
    "attention": ((349.23, 0, .21), (523.25, .096, .25), (587.33, .131, .20)),
    "approved": ((329.63, 0, .13), (440, .047, .16), (659.25, .088, .21)),
    "cancelled": ((523.25, 0, .16), (392, .056, .22)),
    "error": ((349.23, 0, .17), (293.66, .075, .25)),
    "awake_start": ((329.63, 0, .19), (493.88, .064, .25)),
    "awake_end": ((493.88, 0, .16), (329.63, .074, .27)),
    "update": ((392, 0, .18), (587.33, .072, .20), (783.99, .14, .25)),
}
RATE = 48_000


def render(path: Path, notes: tuple[tuple[float, float, float], ...]) -> None:
    frames = round((max(start + length for _, start, length in notes) + .038) * RATE)
    stereo = [[0.0] * frames for _ in range(2)]
    for note, (pitch, start, length) in enumerate(notes):
        first = round(start * RATE)
        pan = (-1) ** note * .08
        for index in range(round(length * RATE)):
            t = index / RATE
            attack = math.sin(math.pi / 2 * min(1, t / .018)) ** 2
            release = math.sin(math.pi / 2 * min(1, (length - t) / .047)) ** 2
            phase = math.tau * pitch * t
            value = attack * release * (
                math.exp(-3.6 * t / length) * math.sin(phase)
                + .21 * math.exp(-6 * t / length) * math.sin(phase * 2)
                + .042 * math.exp(-8 * t / length) * math.sin(phase * 3)
            )
            for channel, signal in enumerate(stereo):
                sample = first + index
                signal[sample] += value * (1 + (2 * channel - 1) * pan)
                signal[sample + (1183 if channel else 1499)] += value * .065
    samples = [value for frame in zip(*stereo, strict=True) for value in frame]
    rms = math.sqrt(sum(v * v for v in samples) / len(samples))
    gain = min(.32 / max(map(abs, samples)), .085 / rms)
    pcm = array("h", (round(value * gain * 32767) for value in samples))
    if byteorder == "big":
        pcm.byteswap()
    with wave.open(str(path), "wb") as output:
        output.setparams((2, 2, RATE, frames, "NONE", "not compressed"))
        output.writeframes(pcm.tobytes())


if __name__ == "__main__":
    destination = Path(__file__).resolve().parents[2] / "src/luma/assets/sounds"
    for cue, score in SOUNDS.items():
        render(destination / f"{cue}.wav", score)
