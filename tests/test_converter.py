"""Local image-converter behavior and safety constraints."""

from pathlib import Path

import pytest
from PIL import Image

from luma.converter.images import (
    ConversionError,
    TargetSizeError,
    convert_image,
)


@pytest.fixture
def png(tmp_path: Path) -> Path:
    source = tmp_path / "source.png"
    Image.new("RGBA", (128, 96), (200, 60, 80, 128)).save(source)
    return source


def test_converts_locally_and_keeps_original(png: Path, tmp_path: Path):
    before = png.read_bytes()
    result = convert_image(png, tmp_path, "JPEG")
    assert result.source == png
    assert result.output.exists()
    assert result.output != png
    assert result.output_format == "JPEG"
    assert result.output.suffix == ".jpg"
    assert png.read_bytes() == before
    with Image.open(result.output) as image:
        assert image.size == (128, 96)
        assert image.mode == "RGB"


def test_same_format_never_overwrites_original(png: Path, tmp_path: Path):
    original = png.read_bytes()
    first = convert_image(png, tmp_path, "PNG")
    second = convert_image(png, tmp_path, "PNG")
    assert first.output != second.output
    assert png.read_bytes() == original


def test_size_ceiling_is_opt_in(png: Path, tmp_path: Path):
    result = convert_image(png, tmp_path, "PNG")
    assert result.output_bytes > 100
    with pytest.raises(TargetSizeError):
        convert_image(png, tmp_path, "PNG", max_mb=0.0001)


def test_requested_decimal_megabyte_limit(png: Path, tmp_path: Path):
    result = convert_image(png, tmp_path, "JPEG", max_mb=0.02)
    assert result.output.stat().st_size <= 20_000


def test_invalid_target_size_is_rejected(png: Path, tmp_path: Path):
    for limit in (0.0, -2.0, float("nan"), float("inf")):
        with pytest.raises(ValueError):
            convert_image(png, tmp_path, "PNG", max_mb=limit)


def test_animated_image_not_silently_flattened(tmp_path: Path):
    path = tmp_path / "moving.gif"
    frames = [Image.new("RGB", (16, 16), color) for color in ("red", "blue")]
    frames[0].save(path, save_all=True, append_images=frames[1:], duration=100, loop=0)
    with pytest.raises(ConversionError, match="Animated"):
        convert_image(path, tmp_path, "PNG")


def test_symlinks_rejected(png: Path, tmp_path: Path):
    link = tmp_path / "link.png"
    try:
        link.symlink_to(png)
    except (OSError, NotImplementedError):
        pytest.skip("Symbolic link creation unavailable")
    with pytest.raises(ConversionError, match="symbolic link"):
        convert_image(link, tmp_path, "PNG")


def test_unsupported_encoder_reports_error(png: Path, tmp_path: Path):
    with pytest.raises(ConversionError, match="Encoder unavailable"):
        convert_image(png, tmp_path, "SVG")
