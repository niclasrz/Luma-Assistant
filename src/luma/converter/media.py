"""Local audio and video conversion with an installed FFmpeg binary."""

import os
import re
import subprocess
import sys
import time
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from tempfile import TemporaryDirectory

from luma.converter.executables import installed_executable
from luma.converter.images import ConversionError, publish_unique

INPUT_FORMATS = {
    ".aac": "aac", ".aif": "aiff", ".aiff": "aiff", ".avi": "avi", ".flac": "flac",
    ".m4a": "mov", ".m4v": "mov", ".mkv": "matroska", ".mov": "mov", ".mp3": "mp3",
    ".mp4": "mov", ".ogg": "ogg", ".opus": "ogg", ".wav": "wav", ".webm": "matroska",
}
MAX_SOURCE_BYTES = 2_000_000_000
MAX_CONVERSION_SECONDS = 1800


@dataclass(frozen=True, slots=True)
class MediaFormat:
    label: str
    extension: str
    muxer: str
    audio_encoder: str
    video_encoder: str = ""


FORMATS = (
    MediaFormat("WAV · PCM", ".wav", "wav", "pcm_s16le"),
    MediaFormat("FLAC", ".flac", "flac", "flac"),
    MediaFormat("MP3", ".mp3", "mp3", "libmp3lame"),
    MediaFormat("M4A · AAC", ".m4a", "ipod", "aac"),
    MediaFormat("Opus", ".opus", "opus", "libopus"),
    MediaFormat("MP4 · H.264 + AAC", ".mp4", "mp4", "aac", "libx264"),
    MediaFormat("WebM · VP9 + Opus", ".webm", "webm", "libopus", "libvpx-vp9"),
)


@dataclass(frozen=True, slots=True)
class MediaOptions:
    format: MediaFormat
    audio_kbps: int = 128
    sample_rate: int = 0
    channels: int = 0
    video_kbps: int = 1800
    max_height: int = 0


@dataclass(frozen=True, slots=True)
class MediaResult:
    output: Path
    source_bytes: int
    output_bytes: int


def ffmpeg_path() -> Path:
    executable = installed_executable("ffmpeg")
    if executable is None:
        raise ConversionError("Install FFmpeg and add it to PATH to convert audio or video.")
    return executable


def _environment() -> dict[str, str]:
    env = dict(os.environ)
    env.pop("FFREPORT", None)
    return env


def _run_listing(executable: Path, option: str) -> str:
    try:
        result = subprocess.run(
            [str(executable), "-hide_banner", option], stdin=subprocess.DEVNULL, capture_output=True,
            text=True, encoding="utf-8", errors="replace", check=True, timeout=5, env=_environment(),
            creationflags=subprocess.CREATE_NO_WINDOW if sys.platform == "win32" else 0,
        )
    except (OSError, subprocess.SubprocessError) as error:
        raise ConversionError("FFmpeg could not start. Check the installed copy.") from error
    return result.stdout


def supported_formats(executable: Path) -> tuple[MediaFormat, ...]:
    encoders = set(re.findall(r"^ [VAS][A-Z.]{5}\s+(\S+)", _run_listing(executable, "-encoders"), re.MULTILINE))
    muxers = set(re.findall(r"^\s*E\s+(\S+)", _run_listing(executable, "-muxers"), re.MULTILINE))
    return tuple(
        fmt for fmt in FORMATS if fmt.muxer in muxers and fmt.audio_encoder in encoders
        and (not fmt.video_encoder or fmt.video_encoder in encoders)
    )


def _check_cancel(stop_requested: Callable[[], bool] | None) -> None:
    if stop_requested is not None and stop_requested():
        raise InterruptedError("Media conversion cancelled.")


def source_demuxer(source: Path) -> str | None:
    """The allowlisted demuxer for the file's content, falling back to its extension."""
    from luma.converter.detect import UnsupportedFile, detect

    try:
        kind = detect(source)
    except UnsupportedFile:
        return INPUT_FORMATS.get(source.suffix.casefold())
    if kind.category != "media":
        return None
    return kind.demuxer if kind.demuxer in INPUT_FORMATS.values() else None


def media_duration(executable: Path, source: Path, demuxer: str) -> float | None:
    """Read the container duration so progress can be shown as a fraction."""
    try:
        result = subprocess.run(
            [str(executable), "-hide_banner", "-nostdin", "-protocol_whitelist", "file", "-f", demuxer,
             *(["-enable_drefs", "0"] if demuxer == "mov" else []), "-i", str(source)],
            stdin=subprocess.DEVNULL, capture_output=True, text=True, encoding="utf-8", errors="replace",
            timeout=5, env=_environment(), check=False,
            creationflags=subprocess.CREATE_NO_WINDOW if sys.platform == "win32" else 0,
        )
    except (OSError, subprocess.TimeoutExpired):
        return None
    match = re.search(r"Duration: (\d+):(\d\d):(\d\d(?:\.\d+)?)", result.stderr)
    if match is None:
        return None
    seconds = int(match[1]) * 3600 + int(match[2]) * 60 + float(match[3])
    return seconds if seconds > 0 else None


def _conversion_args(source: Path, demuxer: str, output: Path, options: MediaOptions) -> list[str]:
    fmt = options.format
    args = [
        "-hide_banner", "-nostdin", "-loglevel", "error", "-xerror", "-n",
        "-filter_threads", "2", "-max_alloc", "67108864",
        "-protocol_whitelist", "file", "-threads", "2", "-max_pixels", "16777216",
        "-f", demuxer,
    ]
    if demuxer == "mov":
        args += ["-enable_drefs", "0"]
    args += ["-i", str(source), "-map_metadata", "-1", "-map_chapters", "-1"]
    if fmt.video_encoder:
        scale = "scale=trunc(iw/2)*2:trunc(ih/2)*2"
        if options.max_height:
            scale = f"scale=-2:trunc(min(ih\\,{options.max_height})/2)*2"
        args += [
            "-map", "0:V:0", "-map", "0:a:0?", "-vf", scale,
            "-c:v", fmt.video_encoder, "-b:v", f"{options.video_kbps}k",
            "-pix_fmt", "yuv420p", "-threads:v", "2",
        ]
    else:
        args += ["-map", "0:a:0", "-vn"]
    args += ["-c:a", fmt.audio_encoder, "-sn", "-dn"]
    if fmt.audio_encoder not in {"pcm_s16le", "flac"}:
        args += ["-b:a", f"{options.audio_kbps}k"]
    if options.sample_rate:
        args += ["-ar", str(options.sample_rate)]
    if options.channels:
        args += ["-ac", str(options.channels)]
    return [*args, "-f", fmt.muxer, str(output)]


def convert_media(
    executable: Path, source: Path, directory: Path, options: MediaOptions, *,
    stop_requested: Callable[[], bool] | None = None,
    on_progress: Callable[[int], None] | None = None,
) -> MediaResult:
    _check_cancel(stop_requested)
    source = source.absolute()
    demuxer = source_demuxer(source)
    if demuxer is None or source.is_symlink() or not source.is_file():
        raise ConversionError("Choose an existing audio or video file in a supported format.")
    size = source.stat().st_size
    if not 0 < size <= MAX_SOURCE_BYTES:
        raise ConversionError("Choose a non-empty source file up to 2 GB.")
    if (
        options.format not in FORMATS or not 32 <= options.audio_kbps <= 320
        or options.sample_rate not in (0, 22050, 32000, 44100, 48000)
        or options.channels not in (0, 1, 2)
        or not 250 <= options.video_kbps <= 20000
        or options.max_height not in (0, 480, 720, 1080, 1440, 2160)
    ):
        raise ConversionError("Choose a supported output format and valid encoding options.")
    directory = directory.absolute()
    with TemporaryDirectory(prefix=".luma-media-", dir=directory) as temp:
        staged = Path(temp) / f"output{options.format.extension}"
        progress = Path(temp) / "progress"
        args = [
            str(executable), "-progress", str(progress), "-nostats",
            *_conversion_args(source, demuxer, staged, options),
        ]
        deadline = time.monotonic() + MAX_CONVERSION_SECONDS
        with subprocess.Popen(
            args, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
            env=_environment(), creationflags=subprocess.CREATE_NO_WINDOW if sys.platform == "win32" else 0,
        ) as process:
            seconds = -1
            try:
                while process.poll() is None:
                    _check_cancel(stop_requested)
                    if time.monotonic() >= deadline:
                        raise ConversionError("The conversion exceeded 30 minutes.")
                    if on_progress is not None and progress.is_file():
                        with progress.open("rb") as stream:
                            stream.seek(max(0, progress.stat().st_size - 4096))
                            times = re.findall(rb"out_time_us=(\d+)\r?\n", stream.read(8192))
                        if times:
                            value = int(times[-1]) // 1_000_000
                            if value > seconds:
                                seconds = value
                                on_progress(value)
                    try:
                        process.wait(timeout=0.2)
                    except subprocess.TimeoutExpired:
                        continue
            finally:
                if process.poll() is None:
                    process.kill()
                    process.wait()
            _check_cancel(stop_requested)
            if process.returncode or not staged.is_file() or staged.stat().st_size == 0:
                raise ConversionError(
                    "FFmpeg could not convert this file. Check that it contains a compatible audio or video stream."
                )
        output = publish_unique(staged, directory, source.stem, options.format.extension, stop_requested)
        return MediaResult(output, size, output.stat().st_size)
