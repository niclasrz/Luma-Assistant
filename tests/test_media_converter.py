import subprocess
import wave
from pathlib import Path

import pytest

from luma.converter import media
from luma.converter.images import ConversionError
from luma.converter.media import MediaOptions


@pytest.fixture
def ffmpeg() -> Path:
    try:
        return media.ffmpeg_path()
    except ConversionError as error:
        pytest.skip(str(error))


def test_format_listing_requires_both_audio_and_video_encoders(monkeypatch):
    stdout = {
        "-encoders": " V....D libx264  H.264\n A....D flac  FLAC\n",
        "-muxers": "  E  flac  FLAC\n  E  mp4  MP4\n",
    }
    monkeypatch.setattr(media, "_run_listing", lambda executable, option: stdout[option])
    assert [fmt.muxer for fmt in media.supported_formats(Path("ffmpeg"))] == ["flac"]


def test_real_audio_conversion_keeps_original_and_collision(ffmpeg, tmp_path):
    source = tmp_path / "test & speech.wav"
    with wave.open(str(source), "wb") as stream:
        stream.setparams((1, 2, 22050, 0, "NONE", ""))
        stream.writeframes(b"\x00\x00" * 22050)
    original = source.read_bytes()
    existing = tmp_path / "test & speech-converted.wav"
    existing.write_bytes(b"preserve me")
    format_wav = next(fmt for fmt in media.supported_formats(ffmpeg) if fmt.muxer == "wav")
    result = media.convert_media(ffmpeg, source, tmp_path, MediaOptions(format_wav, sample_rate=48000, channels=2))
    with wave.open(str(result.output), "rb") as output:
        assert output.getframerate() == 48000
        assert output.getnchannels() == 2
        assert output.getnframes() == 48000
    assert result.output_bytes == result.output.stat().st_size
    assert result.output.name == "test & speech-converted-2.wav"
    assert existing.read_bytes() == b"preserve me"
    assert source.read_bytes() == original


def test_real_video_conversion_preserves_decodable_frames(ffmpeg, tmp_path):
    formats = media.supported_formats(ffmpeg)
    video = next((fmt for fmt in formats if fmt.muxer == "mp4"), None)
    if video is None:
        pytest.skip("FFmpeg lacks libx264 or AAC")
    source = tmp_path / "sample.mp4"
    subprocess.run([
        str(ffmpeg), "-v", "error", "-f", "lavfi", "-i", "testsrc2=size=800x600:rate=8:duration=1",
        "-c:v", "libx264", str(source),
    ], check=True, timeout=15)
    result = media.convert_media(ffmpeg, source, tmp_path, MediaOptions(video, max_height=480))
    validation = subprocess.run([
        str(ffmpeg), "-v", "error", "-i", str(result.output), "-f", "rawvideo", "-pix_fmt", "yuv420p", "-",
    ], check=True, capture_output=True, timeout=15)
    assert len(validation.stdout) == 640 * 480 * 3 // 2 * 8


def test_malformed_input_does_not_create_output(ffmpeg, tmp_path):
    path = tmp_path / "broken.mp4"
    path.write_text("invalid container")
    with pytest.raises(ConversionError, match="could not convert"):
        media.convert_media(ffmpeg, path, tmp_path, MediaOptions(media.FORMATS[0]))
    assert list(tmp_path.iterdir()) == [path]


def test_cancel_before_launch_leaves_original(tmp_path):
    path = tmp_path / "source.wav"
    path.write_bytes(b"unchanged")
    with pytest.raises(InterruptedError):
        media.convert_media(
            Path("never-executed"), path, tmp_path, MediaOptions(media.FORMATS[0]), stop_requested=lambda: True,
        )
    assert path.read_bytes() == b"unchanged"
    assert list(tmp_path.iterdir()) == [path]
