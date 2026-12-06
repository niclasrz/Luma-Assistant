import hashlib
import json
from zipfile import ZipFile

import pytest
from PySide6.QtCore import QSettings

from luma.gui.update_settings import Updates
from luma.integrations import luma_updates as updates


def release(version, *, channel="preview", architectures=("arm64",), minimum="26.2"):
    tag = f"v{version}"
    filename = f"LumaAssistant-{version}-macOS-arm64.zip"
    checksum = "1" * 64
    manifest = json.dumps({"version": version, "channel": channel, "platforms": {"macos": {
        "file": filename, "format": "zip", "architectures": architectures,
        "min_os": minimum, "size": 300, "sha256": checksum,
    }}}).encode()

    def asset(name, size, digest):
        return {"name": name, "size": size, "digest": f"sha256:{digest}", "state": "uploaded",
                "browser_download_url": f"{updates.DOWNLOAD}{tag}/{name}"}

    info = {"tag_name": tag, "published_at": "2026-12-07", "draft": False, "prerelease": channel != "stable",
            "body": "Notes", "assets": [asset(updates.MANIFEST, len(manifest), hashlib.sha256(manifest).hexdigest()),
                                      asset(filename, 300, checksum)]}
    return info, manifest


def test_only_approved_matching_release_is_selected():
    compatible, manifest = release("0.2.0-preview.1")
    incompatible, wrong = release("0.3.0-preview.1", architectures=("x64",))
    incompatible_os, newer = release("0.4.0-preview.1", minimum="50")
    draft = dict(compatible, draft=True)

    def read(url, _count):
        return next(blob for item, blob in ((compatible, manifest), (incompatible, wrong), (incompatible_os, newer))
                    if f"/{item['tag_name']}/" in url)

    results = updates._select([compatible, incompatible, incompatible_os, draft], read, installed="0.1.2-preview.1",
                              channel="preview", system="macos", architecture="arm64", os_version="27.2")
    assert results and results.version == "0.2.0-preview.1"
    assert updates._select([compatible], read, installed="0.2.0-preview.1", channel="stable",
                           system="macos", architecture="arm64", os_version="27.2") is None


def test_tampered_publication_manifest_fails():
    info, manifest = release("0.2.0-preview.1")
    with pytest.raises(updates.UpdateError, match="checksum"):
        updates._select([info], lambda _url, _size: manifest + b" ", installed="0.1.2-preview.1",
                        channel="preview", system="macos", architecture="arm64", os_version="27.2")


def test_failed_or_interrupted_staging_preserves_application_data(tmp_path, monkeypatch):
    marker = tmp_path / "settings.ini"
    marker.write_text("user data")
    downloads = tmp_path / "updates"
    portable = tmp_path / "test.zip"
    with ZipFile(portable, "w") as archive:
        archive.writestr("LumaAssistant.exe", b"controlled fixture")
    data = portable.read_bytes()
    package = updates.Release("0.2.0", "stable", "", "LumaAssistant-0.2.0-Windows-x64.zip",
                              len(data), hashlib.sha256(data).hexdigest(), "windows")
    monkeypatch.setattr(updates, "_chunks", lambda *_args, **_kwargs: iter([b"corrupted"]))
    with pytest.raises(updates.UpdateError, match="SHA-256"):
        updates.stage(package, downloads, lambda: False, lambda _: None)
    assert list(downloads.iterdir()) == []

    def interrupted(*_args, **_kwargs):
        yield data[:21]
        raise InterruptedError()

    monkeypatch.setattr(updates, "_chunks", interrupted)
    with pytest.raises(InterruptedError):
        updates.stage(package, downloads, lambda: False, lambda _: None)
    assert list(downloads.iterdir()) == []
    assert marker.read_text() == "user data"


def test_disabled_automatic_checks_and_persisted_notifications(app, tmp_path, monkeypatch):
    settings = QSettings(str(tmp_path / "update-test.ini"), QSettings.Format.IniFormat)
    controller = Updates(settings, app)
    calls = []
    monkeypatch.setattr(controller, "check", lambda: calls.append("checked"))
    controller.enable("automatic", False)
    controller._auto_check()
    assert calls == []
    controller.latest = updates.Release("0.2.0", "stable", "", "package.zip", 1, "1" * 64, "macos")
    controller._consider_notification()
    assert controller.take_notice() == "0.2.0"
    controller._consider_notification()
    assert controller.take_notice() == ""
    restarted = Updates(settings, app)
    restarted.latest = controller.latest
    restarted._consider_notification()
    assert restarted.take_notice() == ""
    controller.shutdown()
    restarted.shutdown()
