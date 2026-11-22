import subprocess
import sys

import pytest

pytestmark = pytest.mark.skipif(sys.platform == "win32", reason="macOS Launch Services tests")

from luma.actions.files import open_file


def test_existing_file_is_opened(tmp_path, monkeypatch):
    test_file = tmp_path / "Laser.pdf"
    test_file.write_text("This is a test file.")

    calls = []

    def fake_run(args, **kwargs):
        calls.append(args)
        return subprocess.CompletedProcess(args, 0, stderr="")

    monkeypatch.setattr(subprocess, "run", fake_run)

    result = open_file(test_file)

    assert result is True
    assert calls == [["/usr/bin/open", str(test_file)]]


def test_missing_file_is_not_opened(tmp_path, monkeypatch):
    missing_file = tmp_path / "Missing.pdf"

    calls = []

    def fake_run(args, **kwargs):
        calls.append(args)
        return subprocess.CompletedProcess(args, 0, stderr="")

    monkeypatch.setattr(subprocess, "run", fake_run)

    result = open_file(missing_file)

    assert result is False
    assert calls == []

def test_app_bundle_uses_launch_services_and_preserves_diagnostic(tmp_path, monkeypatch):
    from luma.actions.files import open_file_error

    bundle = tmp_path / "An App.app"
    bundle.mkdir()
    calls = []

    def run(args, **kwargs):
        calls.append(args)
        return subprocess.CompletedProcess(args, 1, stderr="The application is damaged.")

    monkeypatch.setattr(subprocess, "run", run)
    assert open_file_error(bundle) == f"macOS could not open {bundle}.\nThe application is damaged."
    assert calls == [["/usr/bin/open", str(bundle)]]


def test_rejects_directory_and_symlink_without_invoking_open(tmp_path, monkeypatch):
    from luma.actions.files import open_file_error

    document = tmp_path / "document.txt"
    document.touch()
    link = tmp_path / "link.txt"
    link.symlink_to(document)

    def unexpected(*args, **kwargs):
        raise AssertionError("Launch Services must not receive this path")

    monkeypatch.setattr(subprocess, "run", unexpected)
    for path, message in (
        (link, "original path"),
        (tmp_path, "original path"),
        (tmp_path / "missing.txt", "no longer exists"),
    ):
        error = open_file_error(path)
        assert error is not None
        assert message in error
