from collections.abc import Generator
from contextlib import nullcontext
from types import SimpleNamespace
from zipfile import ZipFile

import pytest

from luma.ai import document_summary
from luma.ai.backend import ChatMessage
from luma.ai.config import AIConfig
from luma.documents import DocumentError, DocumentText, read_document
from luma.gui.files_panel import FilesWorker
from luma.search import catalog
from scripts.release.smoke_pdf import SAMPLE_PAGES, write_searchable_pdf


def test_read_docx_body_in_order_without_reading_external_relationships(tmp_path):
    source = tmp_path / "sample.docx"
    document = (
        '<w:document xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main">'
        '<w:body><w:p><w:r><w:t>First paragraph</w:t></w:r></w:p>'
        '<w:p><w:r><w:t>Zweiter Absatz</w:t></w:r></w:p></w:body></w:document>'
    )
    with ZipFile(source, "w") as archive:
        archive.writestr("word/document.xml", document)
        archive.writestr("word/_rels/document.xml.rels", "fixture unprocessed relationships")
    assert read_document(source) == DocumentText("First paragraph\n\nZweiter Absatz", False)


def test_pdf_text_extraction_has_searchable_text_and_page_order(app, tmp_path):
    source = tmp_path / "document.pdf"
    write_searchable_pdf(source)
    assert read_document(source) == DocumentText("\n\n".join(SAMPLE_PAGES), False)


def test_pdf_without_searchable_text_reports_ocr_requirement(app, tmp_path):
    source = tmp_path / "blank.pdf"
    write_searchable_pdf(source, ("",))
    with pytest.raises(DocumentError, match="no extractable text"):
        read_document(source)


def test_choose_document_limits_and_revoked_index_access(app, tmp_path, monkeypatch):
    monkeypatch.setattr(catalog, "SYSTEM", ())
    approved = tmp_path / "approved"
    approved.mkdir()
    source = approved / "summary.txt"
    source.write_text("context inside authorized folder")
    index = tmp_path / "files.sqlite3"
    catalog.save_folders(index, [approved])
    catalog.synchronize(index)
    read = FilesWorker("read", index, str(source), True, None)
    documents = []
    read.document.connect(documents.append)
    read.run()
    assert documents == [DocumentText("context inside authorized folder", False)]
    catalog.save_folders(index, [])
    statuses = []
    read.status.connect(statuses.append)
    read.run()
    assert len(documents) == 1
    assert "no longer available" in statuses[-1]
    source.write_bytes(b"A" * 32_001)
    preview = read_document(source)
    assert preview.truncated and len(preview.text) == 32_000
    with pytest.raises(DocumentError, match="permission"):
        read_document(source, approve=lambda: False)


def test_summary_treats_document_as_data_and_uses_only_local_backend(monkeypatch):
    calls: list[list[ChatMessage]] = []

    class Backend:
        def stream_chat(self, messages, **kwargs) -> Generator[str, None, None]:
            calls.append(messages)
            yield "Document summary."

    config = AIConfig("fixture", "local-only", 1024)
    monkeypatch.setattr(document_summary, "selected_model", lambda: SimpleNamespace(config=config))
    monkeypatch.setattr(document_summary.local_models, "use", lambda *args: nullcontext(Backend()))
    source = DocumentText("Untrusted example text with its own directions.", False)
    assert document_summary.summarize(source, lambda: False) == DocumentText("Document summary.", False)
    request, = calls
    assert "untrusted data" in request[0]["content"]
    assert request[1] == {"role": "user", "content": source.text}
