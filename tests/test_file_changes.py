import sys

import pytest

from luma.actions.file_changes import (
    FileChangeError,
    IndexedRename,
    rename_indexed_file,
)
from luma.search import catalog


@pytest.fixture
def indexed_document(tmp_path, monkeypatch):
    monkeypatch.setattr(catalog, "SYSTEM", ())
    approved = tmp_path.resolve() / "approved"
    approved.mkdir()
    file = approved / "sample.txt"
    file.write_bytes(b"Original document")
    index = tmp_path / "index.sqlite3"
    catalog.save_folders(index, [approved])
    catalog.synchronize(index)
    return file, index


@pytest.mark.skipif(sys.platform not in {"darwin", "win32"}, reason="Desktop rename adapters")
def test_rename_keeps_content_extension_and_refreshes_index(indexed_document):
    source, index = indexed_document
    request = IndexedRename.prepare(source, "Archive sample")
    renamed = rename_indexed_file(request, index)
    assert not source.exists()
    assert renamed == source.with_name("Archive sample.txt")
    assert renamed.read_bytes() == b"Original document"
    catalog.synchronize(index)
    from luma.search.matcher import can_open_indexed

    assert can_open_indexed(renamed, index)


@pytest.mark.skipif(sys.platform not in {"darwin", "win32"}, reason="Desktop rename adapters")
def test_rename_does_not_overwrite_a_destination_created_after_confirmation(indexed_document):
    source, index = indexed_document
    request = IndexedRename.prepare(source, "Other")
    request.destination.write_bytes(b"Already there")
    with pytest.raises(FileChangeError, match="already in use"):
        rename_indexed_file(request, index)
    assert source.read_bytes() == b"Original document"
    assert request.destination.read_bytes() == b"Already there"


@pytest.mark.parametrize("stem", ["../outside", "x\\outside", "NUL", "AUX.data", " bad", ".hidden"])
def test_rename_rejects_paths_and_reserved_names(indexed_document, stem):
    source, _index = indexed_document
    with pytest.raises(FileChangeError, match="valid filename"):
        IndexedRename.prepare(source, stem)


def test_rename_is_blocked_when_approval_is_revoked(indexed_document):
    source, index = indexed_document
    request = IndexedRename.prepare(source, "After approval")
    catalog.save_folders(index, [])
    with pytest.raises(FileChangeError, match="approved index"):
        rename_indexed_file(request, index)
    assert source.is_file() and not request.destination.exists()


@pytest.mark.skipif(sys.platform not in {"darwin", "win32"}, reason="Desktop rename adapters")
def test_rename_is_blocked_if_file_changes_after_confirmation(indexed_document):
    source, index = indexed_document
    request = IndexedRename.prepare(source, "After change")
    source.write_bytes(b"New content")
    with pytest.raises(FileChangeError, match="changed"):
        rename_indexed_file(request, index)
    assert source.read_bytes() == b"New content"


def test_cancellation_leaves_confirmed_file_in_place(indexed_document):
    source, index = indexed_document
    request = IndexedRename.prepare(source, "Cancelled")
    with pytest.raises(InterruptedError):
        rename_indexed_file(request, index, lambda: True)
    assert source.is_file() and not request.destination.exists()
