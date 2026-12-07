
import importlib.util
import json
import sqlite3
import sys
from pathlib import Path
from unittest.mock import Mock

import pytest

if sys.platform == "win32":
    pytest.skip("macOS signing and release tests", allow_module_level=True)

from luma import models, paths


def _load_release_module():
    path = (
        Path(__file__).resolve().parents[1]
        / "scripts"
        / "release"
        / "release.py"
    )

    spec = importlib.util.spec_from_file_location(
        "release", path
    )

    if spec is None:
        raise ImportError(
            f"Could not create module spec for {path}"
        )

    loader = spec.loader

    if loader is None:
        raise ImportError(
            f"Could not load module from {path}"
        )

    module = importlib.util.module_from_spec(spec)
    loader.exec_module(module)

    return module


@pytest.fixture
def user_data(tmp_path):
    return tmp_path / "Luma-Assistant"


def test_user_data_ignores_working_directory(
    user_data, monkeypatch, tmp_path
):
    monkeypatch.chdir(tmp_path)
    assert paths.data_directory() == user_data
    assert user_data.is_dir()


def test_frozen_resources_are_package_relative(monkeypatch):
    monkeypatch.setattr(
        sys, "frozen", True, raising=False
    )

    assert paths.resource_path(
        "assets", "luma_icon.png"
    ).is_file()
    assert paths.resource_path(
        "audio", "keywords.txt"
    ).is_file()


def test_release_verifier_rejects_dependency_above_bundle_minimum(tmp_path, monkeypatch):
    import plistlib

    release = _load_release_module()
    bundle = tmp_path / "LumaAssistant.app"
    contents = bundle / "Contents"
    executable = contents / "MacOS/LumaAssistant"
    executable.parent.mkdir(parents=True)
    executable.write_bytes(bytes.fromhex("cffaedfe"))
    (contents / "Info.plist").write_bytes(plistlib.dumps({
        "CFBundleIdentifier": "com.niclasrz.lumaassistant",
        "CFBundleShortVersionString": "0.1.3",
        "CFBundleVersion": "5",
        "LSMinimumSystemVersion": "14.0",
    }))

    def inspect_binary(command, *args, capture=False):
        if command == "lipo":
            return "arm64"
        assert command == "vtool" and capture
        return "cmd LC_BUILD_VERSION\nplatform MACOS\nminos 26.2\nsdk 26.5"

    monkeypatch.setattr(release, "APP", bundle)
    monkeypatch.setattr(release, "run", inspect_binary)
    with pytest.raises(RuntimeError, match="requires macOS 26.2"):
        release.verify(distribution=False)


def test_v2_database_is_not_migrated_from_old_project(user_data, tmp_path, monkeypatch):
    legacy = tmp_path / "original-project"
    (legacy / "data").mkdir(parents=True)
    source = legacy / "data" / "luma.db"

    with sqlite3.connect(source) as db:
        db.execute("CREATE TABLE files (name TEXT)")
        db.execute("INSERT INTO files VALUES ('original')")

    monkeypatch.chdir(legacy)
    destination = paths.database_path()
    assert destination == user_data / "luma.db"
    assert not destination.exists()

    with sqlite3.connect(source) as db:
        assert db.execute("SELECT name FROM files").fetchone() == ("original",)


def test_missing_model_never_downloads(
    user_data, monkeypatch
):
    calls = []

    def missing(repo, **kwargs):
        calls.append(kwargs)
        raise FileNotFoundError()

    monkeypatch.setattr(
        "huggingface_hub.snapshot_download", missing
    )

    with pytest.raises(
        FileNotFoundError, match="Model Setup"
    ):
        models.installed_model(models.WHISPER)

    assert calls
    assert all(
        call["local_files_only"] for call in calls
    )
    assert all(
        call["revision"] == models.REVISIONS[models.WHISPER]
        for call in calls
    )


def test_v2_database_path_is_separate_and_not_created_until_needed(user_data):
    destination = paths.database_path()
    assert destination == user_data / "luma.db"
    assert not destination.exists()


def test_partial_model_is_unavailable(
    user_data, monkeypatch, tmp_path
):
    (tmp_path / "config.json").write_text("{}")

    monkeypatch.setattr(
        "huggingface_hub.snapshot_download",
        lambda *args, **kwargs: str(tmp_path),
    )

    with pytest.raises(FileNotFoundError):
        models.installed_model(models.WHISPER)


def test_malformed_model_shard_manifest_is_unavailable(tmp_path):
    (tmp_path / "config.json").write_text("{}")
    (tmp_path / "weights.safetensors").write_bytes(b"weights")
    (tmp_path / "model.safetensors.index.json").write_text('{"weight_map": []}')
    assert not models.model_complete(tmp_path, models.WHISPER)


def test_shared_model_cache_is_ignored(
    user_data, monkeypatch, tmp_path
):
    (tmp_path / "config.json").write_text("{}")
    (tmp_path / "weights.safetensors").write_bytes(
        b"weights"
    )

    def cache(repo, **kwargs):
        if kwargs["cache_dir"] is not None:
            raise FileNotFoundError()
        return str(tmp_path)

    monkeypatch.setattr(
        "huggingface_hub.snapshot_download", cache
    )

    with pytest.raises(FileNotFoundError, match="Model Setup"):
        models.installed_model(models.WHISPER)


def test_frozen_missing_wake_fails_before_native_initialization(
    user_data, monkeypatch
):
    import luma.audio.wake_word as wake

    monkeypatch.setattr(
        sys, "frozen", True, raising=False
    )

    monkeypatch.setitem(sys.modules, "sherpa_onnx", None)

    with pytest.raises(
        FileNotFoundError, match="Model Setup"
    ):
        wake.create_keyword_spotter()


def test_wake_model_uses_user_directory(
    user_data, monkeypatch
):
    directory = (
        user_data / "models" / models.WAKE_NAME
    )

    directory.mkdir(parents=True)

    for name in models.WAKE_FILES:
        (directory / name).write_bytes(b"data")

    assert models.wake_directory() == directory


def test_shutdown_waits_for_workers():
    from luma.gui.worker_manager import WorkerManager

    manager = WorkerManager()
    worker = Mock()
    manager.voice_worker = worker

    finished = []

    manager.shutdown_finished.connect(
        lambda: finished.append(True)
    )

    manager.request_shutdown()

    worker.requestInterruption.assert_called_once()
    assert not finished

    manager.voice_worker = None
    manager._finish_shutdown_if_possible()
    manager.request_shutdown()

    assert finished == [True]


def test_release_rejects_ad_hoc_signature(monkeypatch):
    release = _load_release_module()

    calls = []

    monkeypatch.setattr(
        release,
        "verify",
        lambda: (_ for _ in ()).throw(
            RuntimeError("Missing signing property")
        ),
    )

    monkeypatch.setattr(
        release,
        "notarize",
        lambda *args: calls.append(args),
    )

    with pytest.raises(RuntimeError):
        release.distribute()

    assert not calls


def test_notary_rejection_never_staples(
    monkeypatch, tmp_path
):
    release = _load_release_module()

    monkeypatch.setattr(
        release, "ROOT", tmp_path
    )

    calls = []

    def run(*args, **kwargs):
        calls.append(args)
        return json.dumps({
            "status": "Invalid",
            "id": "test-id",
        })

    monkeypatch.setattr(release, "run", run)

    with pytest.raises(
        RuntimeError, match="did not accept"
    ):
        release.notarize(tmp_path / "test.zip")

    assert calls[1][2] == "log"
    assert not any(
        "staple" in call for call in calls
    )


def test_npz_whisper_cache_is_supported(
    user_data, monkeypatch, tmp_path
):
    (tmp_path / "config.json").write_text("{}")
    (tmp_path / "weights.npz").write_bytes(
        b"weights"
    )

    monkeypatch.setattr(
        "huggingface_hub.snapshot_download",
        lambda *args, **kwargs: str(tmp_path),
    )

    assert models.installed_model(models.WHISPER) == tmp_path


def test_release_metadata_and_entitlements():
    import plistlib

    root = Path(__file__).parents[1]

    entitlements = plistlib.loads(
        (
            root
            / "scripts/release/entitlements.plist"
        ).read_bytes()
    )

    assert entitlements == {
        "com.apple.security.device.audio-input": True,
        "com.apple.security.personal-information.calendars": True,
        "com.apple.security.automation.apple-events": True,
    }

    source = (
        root / "scripts/release/Luma.spec"
    ).read_text()

    assert '"CFBundleShortVersionString": "0.1.3"' in source
    assert '"CFBundleVersion": "5"' in source
    assert 'bundle_identifier="com.niclasrz.lumaassistant"' in source
    assert 'console=False' in source
    assert '"NSCalendarsFullAccessUsageDescription"' in source and '"EventKit"' in source
    assert '"NSAppleEventsUsageDescription"' in source
    assert 'target_arch="arm64"' in source


def test_entry_initializes_frozen_helpers_before_application(
    monkeypatch,
):
    import multiprocessing
    import runpy
    from types import SimpleNamespace

    calls = []

    monkeypatch.setattr(
        multiprocessing,
        "freeze_support",
        lambda: calls.append("helpers"),
    )

    monkeypatch.setattr(
        sys,
        "argv",
        ["Luma", "--release-smoke", "result.json"],
    )

    monkeypatch.setitem(
        sys.modules,
        "smoke",
        SimpleNamespace(
            smoke=lambda output: calls.append(output)
        ),
    )

    runpy.run_path(
        str(
            Path(__file__).parents[1]
            / "scripts/release/entry.py"
        ),
        run_name="__main__",
    )

    assert calls == [
        "helpers",
        "result.json",
    ]


def test_release_verifier_rejects_unused_qt_virtual_keyboard(tmp_path, monkeypatch):
    import plistlib

    release = _load_release_module()
    bundle = tmp_path / "LumaAssistant.app"
    contents = bundle / "Contents"
    contents.mkdir(parents=True)
    (contents / "Info.plist").write_bytes(plistlib.dumps({
        "CFBundleIdentifier": "com.niclasrz.lumaassistant",
        "CFBundleShortVersionString": "0.1.3",
        "CFBundleVersion": "5",
        "LSMinimumSystemVersion": "26.2",
    }))
    (contents / "QtVirtualKeyboard.framework").mkdir()
    monkeypatch.setattr(release, "APP", bundle)
    monkeypatch.setattr(release, "run", Mock(return_value="arm64"))
    with pytest.raises(RuntimeError, match="Unexpected Qt Virtual Keyboard component"):
        release.verify(distribution=False)


def test_packaged_whisper_avoids_numba_import_and_keeps_timestamp_algorithms(tmp_path, monkeypatch):
    import importlib.metadata
    import runpy

    source = tmp_path / "mlx_whisper"
    source.mkdir()
    timing = source / "timing.py"
    original = (
        "# Copyright © 2023 Apple Inc.\n"
        "import numba\n"
        "@numba.jit(nopython=True)\ndef backtrace(value):\n    return value + 1\n"
        "@numba.jit(nopython=True, parallel=True)\ndef dtw_cpu(value):\n    return backtrace(value * 2)\n"
    )
    timing.write_text(original, encoding="utf-8")
    package = Mock()
    package.locate_file.return_value = source
    monkeypatch.setattr(importlib.metadata, "distribution", lambda _name: package)
    script = Path(__file__).parents[1] / "scripts/release/prepare_macos_whisper.py"
    prepare = runpy.run_path(str(script))["prepare_whisper"]

    packaged = prepare(tmp_path / "overlay") / "mlx_whisper/timing.py"
    assert timing.read_text(encoding="utf-8") == original
    assert packaged.read_text(encoding="utf-8").startswith("# Copyright © 2023 Apple Inc.")
    assert "numba" not in packaged.read_text(encoding="utf-8")
    assert runpy.run_path(str(packaged))["dtw_cpu"](7) == 15

    timing.write_text(original + "numba.some_new_dependency()\n", encoding="utf-8")
    with pytest.raises(RuntimeError, match="Numba usage changed"):
        prepare(tmp_path / "overlay")
