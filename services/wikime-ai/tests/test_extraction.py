"""Unit and subprocess isolation tests for document extraction."""

from __future__ import annotations

import io
import sys
import zipfile
from pathlib import Path

import pytest
from docx import Document
from pypdf import PdfWriter
from pypdf.generic import DecodedStreamObject, DictionaryObject, NameObject

_SERVICE_ROOT = Path(__file__).resolve().parents[1]
if str(_SERVICE_ROOT) not in sys.path:
    sys.path.insert(0, str(_SERVICE_ROOT))

from app.extraction import (  # noqa: E402
    EXTRACTION_CHAR_LIMIT_EXCEEDED,
    EXTRACTION_CORRUPT_FILE,
    EXTRACTION_INVALID_ENCODING,
    EXTRACTION_PAGE_LIMIT_EXCEEDED,
    EXTRACTION_PASSWORD_PROTECTED,
    EXTRACTION_SCANNED_PDF,
    EXTRACTION_TIMEOUT,
    EXTRACTION_UNSUPPORTED_TYPE,
    EXTRACTION_ZIP_BOMB,
    MIME_DOCX,
    MIME_MARKDOWN,
    MIME_PDF,
    MIME_PLAIN,
    DocxExtractor,
    ExtractionError,
    ExtractorFactory,
    PdfExtractor,
    SubprocessExtractionRunner,
    TextMarkdownExtractor,
    enforce_submission_char_limit,
)


def _build_text_pdf(pages_text: list[str], *, password: str | None = None) -> bytes:
    """Create a valid PDF in memory with real extractable text per page."""
    writer = PdfWriter()
    font_dict = DictionaryObject(
        {
            NameObject("/Type"): NameObject("/Font"),
            NameObject("/Subtype"): NameObject("/Type1"),
            NameObject("/BaseFont"): NameObject("/Helvetica"),
        }
    )
    font_ref = writer._add_object(font_dict)

    for text in pages_text:
        page = writer.add_blank_page(width=612, height=792)
        if text:
            escaped = text.replace("\\", "\\\\").replace("(", "\\(").replace(")", "\\)")
            stream_bytes = f"BT /F1 12 Tf 72 720 Td ({escaped}) Tj ET".encode("latin-1")
            stream = DecodedStreamObject()
            stream.set_data(stream_bytes)
            stream_ref = writer._add_object(stream)
            page[NameObject("/Resources")] = DictionaryObject(
                {NameObject("/Font"): DictionaryObject({NameObject("/F1"): font_ref})}
            )
            page[NameObject("/Contents")] = stream_ref

    if password:
        writer.encrypt(password)

    buf = io.BytesIO()
    writer.write(buf)
    return buf.getvalue()


def _build_sample_docx() -> bytes:
    doc = Document()
    doc.add_heading("Architecture Overview", level=1)
    doc.add_paragraph("WikiMe stores personal notes with vector embeddings.")
    doc.add_heading("Storage Layer", level=2)
    doc.add_paragraph("PostgreSQL holds authoritative text and metadata.")
    table = doc.add_table(rows=2, cols=2)
    table.cell(0, 0).text = "Component"
    table.cell(0, 1).text = "Dimension"
    table.cell(1, 0).text = "Nemotron Embed"
    table.cell(1, 1).text = "2048"
    buf = io.BytesIO()
    doc.save(buf)
    return buf.getvalue()


def test_text_markdown_extractor_preserves_headings_and_offsets() -> None:
    md_bytes = (
        "\ufeff# First Section\n\n"
        "Paragraph one has https://example.com/do-not-fetch inside.\n\n"
        "Second Section\n"
        "--------------\n"
        "Paragraph two details.\n"
    ).encode("utf-8")

    extractor = TextMarkdownExtractor()
    result = extractor.extract(md_bytes, filename="notes.md", detected_mime=MIME_MARKDOWN)

    assert result.detected_mime == MIME_MARKDOWN
    assert result.char_count == len(result.text)
    assert len(result.blocks) == 4
    for block in result.blocks:
        assert result.text[block.char_start : block.char_end] == block.text
    assert result.blocks[0].is_heading is True
    assert result.blocks[1].section_heading == "First Section"
    assert result.blocks[2].is_heading is True
    assert result.blocks[3].section_heading == "Second Section"


def test_text_extractor_rejects_nul_binary_and_invalid_utf8() -> None:
    extractor = TextMarkdownExtractor()
    with pytest.raises(ExtractionError) as nul_exc:
        extractor.extract(b"hello\x00world", filename="bad.txt")
    assert nul_exc.value.code == EXTRACTION_INVALID_ENCODING

    with pytest.raises(ExtractionError) as utf_exc:
        extractor.extract(b"\xff\xfe\xfa\xfb", filename="bad.txt")
    assert utf_exc.value.code == EXTRACTION_INVALID_ENCODING


def test_factory_magic_byte_verification_blocks_spoofed_extensions() -> None:
    factory = ExtractorFactory()

    # Plain ZIP renamed to .docx without word/document.xml
    zip_buf = io.BytesIO()
    with zipfile.ZipFile(zip_buf, "w") as zf:
        zf.writestr("hello.txt", "just a zip")
    with pytest.raises(ExtractionError) as zip_exc:
        factory.detect_mime(zip_buf.getvalue(), filename="fake.docx", declared_mime=MIME_DOCX)
    assert zip_exc.value.code == EXTRACTION_UNSUPPORTED_TYPE

    # PNG magic disguised as .txt
    with pytest.raises(ExtractionError) as png_exc:
        factory.detect_mime(b"\x89PNG\r\n\x1a\nfake", filename="image.txt", declared_mime=MIME_PLAIN)
    assert png_exc.value.code == EXTRACTION_UNSUPPORTED_TYPE

    # PDF magic disguised as .txt still resolves to MIME_PDF
    pdf_bytes = _build_text_pdf(["Page one text"])
    assert factory.detect_mime(pdf_bytes, filename="misnamed.txt", declared_mime=MIME_PLAIN) == MIME_PDF


def test_pdf_extractor_pages_encryption_limit_and_scanned_detection() -> None:
    extractor = PdfExtractor()

    # Valid multi-page PDF
    pdf_bytes = _build_text_pdf(["First page content", "Second page content"])
    res = extractor.extract(pdf_bytes, filename="multi.pdf")
    assert res.detected_mime == MIME_PDF
    assert res.page_count == 2
    assert [b.page_number for b in res.blocks] == [1, 2]
    assert "First page content" in res.text
    assert "Second page content" in res.text

    # Encrypted PDF
    enc_bytes = _build_text_pdf(["Secret"], password="pw123")
    with pytest.raises(ExtractionError) as enc_exc:
        extractor.extract(enc_bytes, filename="locked.pdf")
    assert enc_exc.value.code == EXTRACTION_PASSWORD_PROTECTED

    # Page limit exceeded
    over_pages_bytes = _build_text_pdf(["p1", "p2", "p3", "p4"])
    with pytest.raises(ExtractionError) as limit_exc:
        extractor.extract(over_pages_bytes, filename="big.pdf", max_pdf_pages=3)
    assert limit_exc.value.code == EXTRACTION_PAGE_LIMIT_EXCEEDED

    # Scanned/empty PDF
    blank_pdf = _build_text_pdf(["", ""])
    with pytest.raises(ExtractionError) as scan_exc:
        extractor.extract(blank_pdf, filename="scan.pdf")
    assert scan_exc.value.code == EXTRACTION_SCANNED_PDF


def test_docx_extractor_headings_tables_and_zip_bomb_protection() -> None:
    extractor = DocxExtractor()
    docx_bytes = _build_sample_docx()
    res = extractor.extract(docx_bytes, filename="design.docx")

    assert res.detected_mime == MIME_DOCX
    assert "Architecture Overview" in res.text
    assert "Nemotron Embed | 2048" in res.text
    table_blocks = [b for b in res.blocks if "Nemotron Embed" in b.text]
    assert len(table_blocks) == 1
    assert table_blocks[0].section_heading == "Storage Layer"

    # ZIP bomb: highly compressible >20 MB word/document.xml (>100:1 ratio & >20MB)
    bomb_buf = io.BytesIO()
    with zipfile.ZipFile(bomb_buf, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        zf.writestr("word/document.xml", b"A" * (21 * 1024 * 1024))
    with pytest.raises(ExtractionError) as bomb_exc:
        extractor.extract(bomb_buf.getvalue(), filename="bomb.docx")
    assert bomb_exc.value.code == EXTRACTION_ZIP_BOMB

    # Corrupt archive
    with pytest.raises(ExtractionError) as corrupt_exc:
        extractor.extract(b"PK\x03\x04corrupt_bytes", filename="broken.docx")
    assert corrupt_exc.value.code == EXTRACTION_CORRUPT_FILE


def test_subprocess_runner_extracts_pdf_docx_and_enforces_submission_char_limit() -> None:
    runner = SubprocessExtractionRunner(timeout_seconds=15.0, memory_limit_bytes=768 * 1024 * 1024)

    pdf_res = runner.extract_bytes(_build_text_pdf(["Subprocess PDF OK"]), filename="doc.pdf")
    assert pdf_res.detected_mime == MIME_PDF
    assert "Subprocess PDF OK" in pdf_res.text

    docx_res = runner.extract_bytes(_build_sample_docx(), filename="doc.docx")
    assert docx_res.detected_mime == MIME_DOCX
    assert "WikiMe stores personal notes" in docx_res.text

    md_res = runner.extract_bytes(b"# Title\n\nSubprocess markdown.", filename="notes.md")
    assert md_res.detected_mime == MIME_MARKDOWN

    total = enforce_submission_char_limit([pdf_res, docx_res, md_res], max_total_chars=200_000)
    assert total == pdf_res.char_count + docx_res.char_count + md_res.char_count

    with pytest.raises(ExtractionError) as over_exc:
        enforce_submission_char_limit([pdf_res, docx_res], max_total_chars=10)
    assert over_exc.value.code == EXTRACTION_CHAR_LIMIT_EXCEEDED


def test_subprocess_runner_timeout_triggers_extraction_timeout(monkeypatch: pytest.MonkeyPatch) -> None:
    # Verify timeout enforcement by making child sleep via a monkeypatched target is not pickled in spawn,
    # so instead we test poll timeout on a real subprocess target in runner.
    import time
    from app.extraction import runner as runner_mod

    class _FakeConn:
        def poll(self, _timeout: float) -> bool:
            return False

        def close(self) -> None:
            pass

    class _FakeProc:
        def __init__(self) -> None:
            self.exitcode = None
            self.terminated = False

        def start(self) -> None:
            pass

        def is_alive(self) -> bool:
            return not self.terminated

        def terminate(self) -> None:
            self.terminated = True

        def kill(self) -> None:
            self.terminated = True

        def join(self, timeout: float = 1.0) -> None:
            del timeout

    class _FakeCtx:
        def Pipe(self, duplex: bool = False):
            del duplex
            return _FakeConn(), _FakeConn()

        def Process(self, **kwargs):
            del kwargs
            return _FakeProc()

    monkeypatch.setattr(runner_mod.mp, "get_context", lambda _: _FakeCtx())
    runner = SubprocessExtractionRunner(timeout_seconds=0.1)
    with pytest.raises(ExtractionError) as exc:
        runner.extract_bytes(b"hello", filename="slow.txt")
    assert exc.value.code == EXTRACTION_TIMEOUT
