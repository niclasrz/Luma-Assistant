"""Local image-converter behavior and safety constraints."""

from pathlib import Path

import pytest
from PIL import Image, ImageCms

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
    assert result.notices == ("Transparent areas were composited on white.",)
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


def test_explicit_dimensions_preserve_aspect_ratio_and_alpha(png: Path, tmp_path: Path):
    result = convert_image(png, tmp_path, "PNG", max_edge=64)
    assert (result.width, result.height) == (64, 48)
    with Image.open(result.output) as image:
        assert image.mode == "RGBA"
        pixel = image.getpixel((0, 0))
        assert isinstance(pixel, tuple) and pixel[3] == 128


def test_exif_is_opt_in_and_compatible_icc_profile_survives(tmp_path: Path):
    source = tmp_path / "camera.jpg"
    profile = ImageCms.ImageCmsProfile(ImageCms.createProfile("sRGB")).tobytes()
    exif = Image.Exif()
    exif[270] = "Private camera description"
    exif[274] = 6
    Image.new("RGB", (32, 20), "purple").save(source, exif=exif, icc_profile=profile)

    default = convert_image(source, tmp_path, "PNG")
    explicit = convert_image(source, tmp_path, "PNG", preserve_exif=True)
    for path, has_description in ((default.output, False), (explicit.output, True)):
        with Image.open(path) as image:
            assert image.size == (20, 32)
            assert image.info["icc_profile"] == profile
            assert image.getexif().get(274) is None
            assert (image.getexif().get(270) == "Private camera description") == has_description


def test_cancelled_encoding_leaves_no_output_and_preserves_existing_files(png, tmp_path, monkeypatch):
    from luma.converter import images

    prior = tmp_path / "source-converted.png"
    prior.write_bytes(b"previous")
    original = png.read_bytes()
    cancelled = False
    encode = images._encode

    def cancel_after_encoding(*args):
        nonlocal cancelled
        encode(*args)
        cancelled = True

    monkeypatch.setattr(images, "_encode", cancel_after_encoding)
    with pytest.raises(InterruptedError):
        convert_image(png, tmp_path, "PNG", stop_requested=lambda: cancelled)
    assert sorted(path.name for path in tmp_path.iterdir()) == [prior.name, png.name]
    assert prior.read_bytes() == b"previous"
    assert png.read_bytes() == original
def test_static_svg_import_preserves_transparency(app, tmp_path):
    source = tmp_path / "drawing.svg"
    source.write_text(
        '<svg xmlns="http://www.w3.org/2000/svg" width="64" height="48">'
        '<rect width="18" height="18" fill="#f00000"/></svg>'
    )
    result = convert_image(source, tmp_path, "PNG")
    with Image.open(result.output) as exported:
        assert exported.size == (64, 48)
        assert exported.getpixel((4, 4)) == (240, 0, 0, 255)
        assert exported.getpixel((45, 40)) == (0, 0, 0, 0)


def test_svg_import_rejects_external_images_and_animation(app, tmp_path):
    source = tmp_path / "unsupported.svg"
    for element in ('<image href="reference.png" />', '<animate attributeName="width" />'):
        source.write_text(
            '<svg xmlns="http://www.w3.org/2000/svg" width="64" height="48">'
            + element + '</svg>'
        )
        with pytest.raises(ConversionError, match="unsupported"):
            convert_image(source, tmp_path, "PNG")


def test_installed_heic_codec_converts_single_image(app, tmp_path):
    from PySide6.QtGui import QImage, QImageWriter

    if b"heic" not in {bytes(item.data()) for item in QImageWriter.supportedImageFormats()}:
        pytest.skip("No local HEIC writer to generate a fixture")
    source = tmp_path / "local.heic"
    sample = QImage(64, 48, QImage.Format.Format_RGB32)
    sample.fill(0xFF0044FF)
    assert sample.save(str(source))
    result = convert_image(source, tmp_path, "PNG")
    with Image.open(result.output) as exported:
        assert exported.size == (64, 48)
