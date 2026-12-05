import pytest

from luma import paths
from luma.ai import model_storage
from luma.ai.model_catalog import LIGHT


def test_chat_storage_leaves_speech_storage_and_old_downloads_intact(tmp_path):
    original = paths.model_cache_directory()
    original.mkdir(parents=True)
    existing = original / "existing-weight"
    existing.write_bytes(b"existing")
    parent = tmp_path / "external"
    parent.mkdir()
    model_storage.change_chat_storage(parent)
    assert paths.model_cache_directory(chat=True) == parent.resolve() / "Luma-Assistant-Models/huggingface"
    assert paths.model_cache_directory() == original
    model_storage.change_chat_storage(None)
    assert paths.model_cache_directory(chat=True) == original
    assert existing.read_bytes() == b"existing"


def test_removes_only_selected_profile_and_rejects_unknown_repository():
    repo = LIGHT.variant.repo
    cache = paths.model_cache_directory(chat=True)
    directory = cache / ("models--" + repo.replace("/", "--"))
    directory.mkdir(parents=True)
    (directory / "weight").write_text("synthetic")
    neighboring = cache / "other"
    neighboring.write_text("keep")
    with pytest.raises(ValueError, match="supported chat profile"):
        model_storage.remove_chat_download("../../other")
    assert model_storage.remove_chat_download(repo)
    assert not directory.exists()
    assert neighboring.read_text() == "keep"


def test_refuses_to_remove_a_link_to_another_directory(tmp_path):
    repo = LIGHT.variant.repo
    cache = paths.model_cache_directory(chat=True)
    cache.mkdir(parents=True)
    external = tmp_path / "external"
    external.mkdir()
    marker = external / "untouched"
    marker.write_bytes(b"preserve")
    directory = cache / ("models--" + repo.replace("/", "--"))
    try:
        directory.symlink_to(external, target_is_directory=True)
    except OSError:
        pytest.skip("Directory symlinks are unavailable")
    with pytest.raises(ValueError, match="symbolic link"):
        model_storage.remove_chat_download(repo)
    assert marker.read_bytes() == b"preserve"


def test_changes_are_blocked_during_an_active_local_session(monkeypatch, tmp_path):
    from luma.ai import local_session

    class Backend:
        def close(self):
            pass

    monkeypatch.setattr(local_session, "create_backend", lambda config: Backend())
    session = local_session.LocalModelSession(idle_seconds=5)
    monkeypatch.setattr(model_storage, "local_models", session)
    config = LIGHT.config(LIGHT.default_context)
    try:
        with session.use(config), pytest.raises(RuntimeError, match="active local model"):
            model_storage.change_chat_storage(tmp_path)
    finally:
        with session.maintenance():
            pass
