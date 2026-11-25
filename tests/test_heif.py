"""Exercise real local HEIF codecs without downloading fixture images."""

import os
from io import BytesIO

import pytest
from PIL import Image, ImageCms

from luma.converter import heif
from luma.converter.images import (
    ConversionError,
    available_output_formats,
    convert_image,
    load_static_image,
)
from luma.gui.converter import ImageConversionWorker


@pytest.fixture
def require_encoder(app, monkeypatch):
    optional = os.getenv("LUMA_TEST_OPTIONAL_HEIF") == "1"
    if optional:
        monkeypatch.setattr(heif, "_qt_encoder", lambda _format: False)
    if not set(heif.HEIF_FORMATS).issubset(available_output_formats()):
        if optional:
            pytest.fail("The optional HEIF wheel did not encode both output names.")
        pytest.skip("No working HEIC/HEIF codec discovered")


@pytest.mark.parametrize("output", ["HEIC", "HEIF"])
def test_heif_alpha_color_profile_and_raster_roundtrip(require_encoder, tmp_path, output):
    source = tmp_path / "transparent.png"
    profile = ImageCms.ImageCmsProfile(ImageCms.createProfile("sRGB")).tobytes()
    raster = Image.new("RGBA", (64, 48), (30, 100, 200, 96))
    raster.save(source, icc_profile=profile)
    encoded = convert_image(source, tmp_path, output, max_mb=1.0)
    assert encoded.output.suffix == f".{output.lower()}"
    assert 0 < encoded.output.stat().st_size == encoded.output_bytes <= 1_000_000
    assert encoded.output.read_bytes()[4:8] == b"ftyp"
    frame, _bytes = load_static_image(encoded.output)
    pixel = frame.convert("RGBA").getpixel((32, 24))
    assert isinstance(pixel, tuple) and pixel[3] in range(91, 101)
    profile = frame.info.get("icc_profile")
    assert isinstance(profile, bytes)
    assert "srgb" in ImageCms.getProfileName(ImageCms.ImageCmsProfile(BytesIO(profile))).casefold()
    for target in ("JPEG", "PNG", "WEBP"):
        result = convert_image(encoded.output, tmp_path, target)
        with Image.open(result.output) as decoded:
            assert decoded.size == raster.size


def test_jpeg_orientation_and_exif_policy(require_encoder, tmp_path):
    source = tmp_path / "portrait.jpg"
    exif = Image.Exif()
    exif[274] = 6
    exif[270] = "Local fixture"
    Image.new("RGB", (72, 40), "#587ace").save(source, exif=exif)
    original = source.read_bytes()
    default = convert_image(source, tmp_path, "HEIC")
    selected = convert_image(source, tmp_path, "HEIC", preserve_exif=True)
    decoded, _ = load_static_image(default.output)
    assert decoded.size == (40, 72) and not decoded.getexif()
    assert source.read_bytes() == original
    if heif.heif_encoder("HEIC") == "pillow":
        decoded, _ = load_static_image(selected.output)
        assert decoded.size == (40, 72)
        assert decoded.getexif().get(270) == "Local fixture"
    else:
        assert any("EXIF" in notice for notice in selected.notices)


def test_batch_raster_inputs_export_to_heic_without_overwriting(require_encoder, tmp_path):
    sources = tuple(tmp_path / f"patch.{extension}" for extension in ("png", "jpg", "webp"))
    for path in sources:
        Image.new("RGB", (50, 40), "#2d85b2").save(path)
    log = []
    worker = ImageConversionWorker(sources, tmp_path, "HEIC", 1.0, False)
    worker.progress.connect(log.append)
    worker.run()
    exported = sorted(tmp_path.glob("patch-converted*.heic"))
    assert len(exported) == len(log) == 3
    for path in exported:
        assert load_static_image(path)[0].size == (50, 40)
        assert 0 < path.stat().st_size <= 1_000_000
    assert all(path.is_file() for path in sources)


def test_unavailable_codec_is_not_listed_or_used(tmp_path, monkeypatch):
    monkeypatch.setattr(heif, "_qt_encoder", lambda _format: False)
    monkeypatch.setattr(heif, "_pillow_encoder", lambda: False)
    assert not set(heif.HEIF_FORMATS).intersection(available_output_formats())
    source = tmp_path / "source.png"
    Image.new("RGB", (32, 32)).save(source)
    with pytest.raises(ConversionError, match="Encoder unavailable"):
        convert_image(source, tmp_path, "HEIC")
