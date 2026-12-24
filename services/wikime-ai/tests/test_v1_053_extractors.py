"""V1_053 Phase 3 tests: structural preservation extractors, XXE guards, Docling adapter, and lossless parser edge cases."""

from __future__ import annotations

import io
import struct
import sys
import zipfile
from pathlib import Path
from typing import Self

import pytest
from docx import Document
from docx.oxml import OxmlElement
from docx.oxml.ns import qn
from pypdf import PdfWriter
from pypdf.generic import (
    DecodedStreamObject,
    DictionaryObject,
    NameObject,
    NumberObject,
)

_SERVICE_ROOT = Path(__file__).resolve().parents[1]
if str(_SERVICE_ROOT) not in sys.path:
    sys.path.insert(0, str(_SERVICE_ROOT))

from app.extraction import docling_pdf as docling_mod
from app.extraction.docling_pdf import DoclingPdfExtractor
from app.extraction.docx import DocxExtractor, validate_docx_zip_archive
from app.extraction.lossless_parser import parse_lossless_blocks
from app.extraction.pdf import PdfExtractor
from app.extraction.protocols import (
    EXTRACTION_CORRUPT_FILE,
    EXTRACTION_PAGE_LIMIT_EXCEEDED,
    EXTRACTION_PASSWORD_PROTECTED,
    EXTRACTION_SCANNED_PDF,
    EXTRACTION_UNAVAILABLE,
    EXTRACTION_ZIP_BOMB,
    MIME_DOCX,
    MIME_PDF,
    ExtractionError,
    ExtractionResult,
)


def _add_1x1_image_xobject(writer: PdfWriter, page: object) -> None:
    """Attach a minimal 1x1 RGB Image XObject to a PDF page so pypdf sees page.images."""
    img_stream = DecodedStreamObject()
    img_stream.set_data(b"\xff\x00\x00")
    img_stream[NameObject("/Type")] = NameObject("/XObject")
    img_stream[NameObject("/Subtype")] = NameObject("/Image")
    img_stream[NameObject("/Width")] = NumberObject(1)
    img_stream[NameObject("/Height")] = NumberObject(1)
    img_stream[NameObject("/ColorSpace")] = NameObject("/DeviceRGB")
    img_stream[NameObject("/BitsPerComponent")] = NumberObject(8)
    img_ref = writer._add_object(img_stream)

    resources = page.get("/Resources") or DictionaryObject()  # type: ignore[attr-defined]
    xobjects = resources.get("/XObject") or DictionaryObject()
    xobjects[NameObject("/Im1")] = img_ref
    resources[NameObject("/XObject")] = xobjects
    page[NameObject("/Resources")] = resources  # type: ignore[index]


def _build_pdf(
    pages: list[tuple[str, bool]],
    *,
    password: str | None = None,
) -> bytes:
    """Create a synthetic PDF where each tuple is (text, has_image)."""
    writer = PdfWriter()
    font_dict = DictionaryObject(
        {
            NameObject("/Type"): NameObject("/Font"),
            NameObject("/Subtype"): NameObject("/Type1"),
            NameObject("/BaseFont"): NameObject("/Helvetica"),
        }
    )
    font_ref = writer._add_object(font_dict)

    for text, has_image in pages:
        page = writer.add_blank_page(width=612, height=792)
        if text:
            escaped = text.replace("\\", "\\\\").replace("(", "\\(").replace(")", "\\)")
            lines = escaped.split("\n")
            ops = ["BT /F1 12 Tf 72 720 Td"]
            for i, line in enumerate(lines):
                if i > 0:
                    ops.append("0 -16 Td")
                ops.append(f"({line}) Tj")
            ops.append("ET")
            stream = DecodedStreamObject()
            stream.set_data(" ".join(ops).encode("latin-1"))
            stream_ref = writer._add_object(stream)
            page[NameObject("/Resources")] = DictionaryObject(
                {NameObject("/Font"): DictionaryObject({NameObject("/F1"): font_ref})}
            )
            page[NameObject("/Contents")] = stream_ref
        if has_image:
            _add_1x1_image_xobject(writer, page)

    if password:
        writer.encrypt(password)

    buf = io.BytesIO()
    writer.write(buf)
    return buf.getvalue()


def _forge_central_dir_file_size(zip_bytes: bytes, target_name: str, fake_size: int) -> bytes:
    """Overwrite uncompressed size field in local + central headers for target_name."""
    data = bytearray(zip_bytes)
    name_bytes = target_name.encode("utf-8")

    # Local file header signature PK\x03\x04
    lpos = 0
    while True:
        idx = data.find(b"PK\x03\x04", lpos)
        if idx == -1:
            break
        name_len = struct.unpack_from("<H", data, idx + 26)[0]
        extra_len = struct.unpack_from("<H", data, idx + 28)[0]
        entry_name = bytes(data[idx + 30 : idx + 30 + name_len])
        if entry_name == name_bytes:
            struct.pack_into("<I", data, idx + 22, fake_size)
        lpos = idx + 30 + name_len + extra_len

    # Central directory file header signature PK\x01\x02
    cpos = 0
    while True:
        idx = data.find(b"PK\x01\x02", cpos)
        if idx == -1:
            break
        name_len = struct.unpack_from("<H", data, idx + 28)[0]
        extra_len = struct.unpack_from("<H", data, idx + 30)[0]
        comment_len = struct.unpack_from("<H", data, idx + 32)[0]
        entry_name = bytes(data[idx + 46 : idx + 46 + name_len])
        if entry_name == name_bytes:
            struct.pack_into("<I", data, idx + 24, fake_size)
        cpos = idx + 46 + name_len + extra_len + comment_len

    return bytes(data)


def _build_rich_docx() -> bytes:
    """Create a synthetic DOCX exercising headings, nested lists, links, strike, and tables."""
    doc = Document()

    doc.add_heading("Platform Architecture", level=1)
    doc.add_heading("Ingestion Layer", level=2)
    doc.add_heading("Security Controls", level=3)

    # Paragraph with outlineLvl=3 (Heading 4 equivalent) without Heading style
    p_outline = doc.add_paragraph("Outline Heading Four")
    p_pr = p_outline._p.get_or_add_pPr()
    outline_el = OxmlElement("w:outlineLvl")
    outline_el.set(qn("w:val"), "3")
    p_pr.append(outline_el)

    # Paragraph with valid hyperlink, unsafe javascript:/data:/vbscript: links, missing rel, and strike
    p_inline = doc.add_paragraph()
    p_inline.add_run("See ")

    def _add_hyperlink(paragraph: object, rel_id: str | None, text: str) -> None:
        h = OxmlElement("w:hyperlink")
        if rel_id is not None:
            h.set(qn("r:id"), rel_id)
        r = OxmlElement("w:r")
        t = OxmlElement("w:t")
        t.text = text
        r.append(t)
        h.append(r)
        paragraph._p.append(h)  # type: ignore[attr-defined]

    _add_hyperlink(p_inline, "rIdSafe1", "WikiMe Docs")
    p_inline.add_run(" and ")
    _add_hyperlink(p_inline, "rIdBadJs", "click me")
    p_inline.add_run(" and ")
    _add_hyperlink(p_inline, "rIdBadData", "payload")
    p_inline.add_run(" and ")
    _add_hyperlink(p_inline, "rIdBadVbs", "script")
    p_inline.add_run(" and ")
    _add_hyperlink(p_inline, "rIdMissing", "orphan label")
    p_inline.add_run(" — ")

    # Adjacent struck runs should coalesce cleanly
    r_s1 = p_inline.add_run("old ")
    r_s1.font.strike = True
    r_s2 = p_inline.add_run("limit")
    r_s2.font.strike = True
    p_inline.add_run(" ")
    r_ds = p_inline.add_run("legacy")
    r_ds._r.get_or_add_rPr().append(OxmlElement("w:dstrike"))
    p_inline.add_run(" ")
    # Disabled strike must NOT render ~~
    r_no_strike = p_inline.add_run("active")
    st_off = OxmlElement("w:strike")
    st_off.set(qn("w:val"), "false")
    r_no_strike._r.get_or_add_rPr().append(st_off)
    # Whitespace-only strike must NOT render ~~~~
    r_ws_strike = p_inline.add_run("   ")
    r_ws_strike.font.strike = True
    p_inline.add_run("end.")

    # Lists via explicit w:numPr (numId=10 ordered at ilvl=0, bullet at ilvl=1; numId=20 bullet; numId=99 missing fallback)
    def _add_list_para(text: str, num_id: str, ilvl: int) -> None:
        p = doc.add_paragraph(text)
        ppr = p._p.get_or_add_pPr()
        num_pr = OxmlElement("w:numPr")
        ilvl_el = OxmlElement("w:ilvl")
        ilvl_el.set(qn("w:val"), str(ilvl))
        num_id_el = OxmlElement("w:numId")
        num_id_el.set(qn("w:val"), num_id)
        num_pr.append(ilvl_el)
        num_pr.append(num_id_el)
        ppr.append(num_pr)

    _add_list_para("Validate archive", "10", 0)
    _add_list_para("Check entry count", "10", 1)
    _add_list_para("Scan XML for DTD", "10", 1)
    _add_list_para("Extract markdown", "10", 0)
    _add_list_para("Unknown numId fallback", "99", 0)

    # Table with literal pipe inside cell
    tbl = doc.add_table(rows=3, cols=2)
    tbl.cell(0, 0).text = "Rule"
    tbl.cell(0, 1).text = "Action"
    tbl.cell(1, 0).text = "DTD | ENTITY"
    tbl.cell(1, 1).text = "Reject immediately"
    tbl.cell(2, 0).text = "Traversal"
    tbl.cell(2, 1).text = "Block .. paths"

    base_buf = io.BytesIO()
    doc.save(base_buf)

    # Inject custom numbering.xml + hyperlink relationships safely
    out_buf = io.BytesIO()
    numbering_xml = (
        b'<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        b'<w:numbering xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main">'
        b'  <w:abstractNum w:abstractNumId="1">'
        b'    <w:lvl w:ilvl="0"><w:numFmt w:val="decimal"/></w:lvl>'
        b'    <w:lvl w:ilvl="1"><w:numFmt w:val="bullet"/></w:lvl>'
        b'  </w:abstractNum>'
        b'  <w:num w:numId="10"><w:abstractNumId w:val="1"/></w:num>'
        b'</w:numbering>'
    )

    with zipfile.ZipFile(io.BytesIO(base_buf.getvalue()), "r") as zin, zipfile.ZipFile(
        out_buf, "w", compression=zipfile.ZIP_DEFLATED
    ) as zout:
        has_rels = False
        for item in zin.infolist():
            payload = zin.read(item.filename)
            if item.filename == "word/numbering.xml":
                continue
            if item.filename == "word/_rels/document.xml.rels":
                has_rels = True
                rel_text = payload.decode("utf-8")
                extra_rels = (
                    '<Relationship Id="rIdSafe1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/hyperlink" Target="https://wikime.example/docs" TargetMode="External"/>'
                    '<Relationship Id="rIdBadJs" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/hyperlink" Target="javascript:alert(1)" TargetMode="External"/>'
                    '<Relationship Id="rIdBadData" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/hyperlink" Target="data:text/html,&lt;script&gt;" TargetMode="External"/>'
                    '<Relationship Id="rIdBadVbs" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/hyperlink" Target="vbscript:msgbox(1)" TargetMode="External"/>'
                )
                payload = rel_text.replace("</Relationships>", extra_rels + "</Relationships>").encode("utf-8")
            zout.writestr(item, payload)
        zout.writestr("word/numbering.xml", numbering_xml)
        if not has_rels:
            rels_xml = (
                b'<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
                b'<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
                b'<Relationship Id="rIdSafe1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/hyperlink" Target="https://wikime.example/docs" TargetMode="External"/>'
                b'<Relationship Id="rIdBadJs" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/hyperlink" Target="javascript:alert(1)" TargetMode="External"/>'
                b'<Relationship Id="rIdBadData" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/hyperlink" Target="data:text/html,hi" TargetMode="External"/>'
                b'<Relationship Id="rIdBadVbs" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/hyperlink" Target="vbscript:msgbox(1)" TargetMode="External"/>'
                b'</Relationships>'
            )
            zout.writestr("word/_rels/document.xml.rels", rels_xml)

    return out_buf.getvalue()


def test_extraction_result_backward_compatible_defaults() -> None:
    res = ExtractionResult(detected_mime=MIME_PDF, text="hello", char_count=5)
    assert res.extraction_completeness == "complete"
    assert res.extracted_page_count is None
    assert res.unreadable_pages == []
    assert res.image_only_pages == []
    assert res.extraction_warnings == []
    assert res.extractor_engine == "unknown"


def test_pdf_extractor_digital_partial_scanned_blank_and_encrypted() -> None:
    extractor = PdfExtractor()

    # 1. Readable digital PDF
    digital_pdf = _build_pdf(
        [("Annual Maintenance Checklist\nVerify backups.", False), ("Rotate TLS certs.", False)]
    )
    res_digital = extractor.extract(digital_pdf, filename="digital.pdf")
    assert res_digital.detected_mime == MIME_PDF
    assert res_digital.extraction_completeness == "complete"
    assert res_digital.page_count == 2
    assert res_digital.extracted_page_count == 2
    assert res_digital.unreadable_pages == []
    assert res_digital.image_only_pages == []
    assert res_digital.extraction_warnings == []
    assert res_digital.extractor_engine == "pypdf"
    full_lines = res_digital.text.split("\n")
    for block in res_digital.blocks:
        assert res_digital.text[block.char_start : block.char_end] == block.text
        assert block.line_start is not None and block.line_end is not None
        assert "\n".join(full_lines[block.line_start - 1 : block.line_end]) == block.text

    # 2. Mixed 2-text + 2-image-only partial PDF
    mixed_pdf = _build_pdf(
        [
            ("Page 1: Project Charter", False),
            ("", True),
            ("Page 3: Budget Approval", False),
            ("", True),
        ]
    )
    res_mixed = extractor.extract(mixed_pdf, filename="mixed.pdf")
    assert res_mixed.extraction_completeness == "partial"
    assert res_mixed.page_count == 4
    assert res_mixed.extracted_page_count == 2
    assert res_mixed.unreadable_pages == [2, 4]
    assert res_mixed.image_only_pages == [2, 4]
    assert [b.page_number for b in res_mixed.blocks] == [1, 3]
    assert any("2" in w for w in res_mixed.extraction_warnings)
    assert any("4" in w for w in res_mixed.extraction_warnings)
    assert res_mixed.extractor_engine == "pypdf"
    mixed_lines = res_mixed.text.split("\n")
    for block in res_mixed.blocks:
        assert res_mixed.text[block.char_start : block.char_end] == block.text
        assert "\n".join(mixed_lines[block.line_start - 1 : block.line_end]) == block.text

    # 3. Blank whitespace page with NO image is unreadable but NOT image_only
    blank_mixed_pdf = _build_pdf(
        [
            ("Readable page text.", False),
            ("", False),
            ("", True),
        ]
    )
    res_blank_mixed = extractor.extract(blank_mixed_pdf, filename="blank_mixed.pdf")
    assert res_blank_mixed.extraction_completeness == "partial"
    assert res_blank_mixed.extracted_page_count == 1
    assert res_blank_mixed.unreadable_pages == [2, 3]
    assert res_blank_mixed.image_only_pages == [3]

    # 4. 100% scanned/image-only PDF raises EXTRACTION_SCANNED_PDF
    scanned_pdf = _build_pdf([("", True), ("", True)])
    with pytest.raises(ExtractionError) as scan_exc:
        extractor.extract(scanned_pdf, filename="scan.pdf")
    assert scan_exc.value.code == EXTRACTION_SCANNED_PDF
    assert scan_exc.value.details["image_only_pages"] == [1, 2]

    # 5. Encrypted PDF raises EXTRACTION_PASSWORD_PROTECTED
    enc_pdf = _build_pdf([("Secret", False)], password="pw")
    with pytest.raises(ExtractionError) as enc_exc:
        extractor.extract(enc_pdf, filename="enc.pdf")
    assert enc_exc.value.code == EXTRACTION_PASSWORD_PROTECTED

    # 6. Page limit exceeded raises EXTRACTION_PAGE_LIMIT_EXCEEDED
    many_pages = _build_pdf([("p", False)] * 5)
    with pytest.raises(ExtractionError) as lim_exc:
        extractor.extract(many_pages, filename="many.pdf", max_pdf_pages=3)
    assert lim_exc.value.code == EXTRACTION_PAGE_LIMIT_EXCEEDED


def test_pdf_extractor_single_page_exception_yields_partial_result(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from pypdf import _page

    orig_extract_text = _page.PageObject.extract_text
    calls = {"n": 0}

    def _flaky_extract(self, *args, **kwargs):
        calls["n"] += 1
        if calls["n"] == 2:
            raise RuntimeError("corrupt content stream")
        return orig_extract_text(self, *args, **kwargs)

    monkeypatch.setattr(_page.PageObject, "extract_text", _flaky_extract)

    pdf_bytes = _build_pdf([("Page one OK", False), ("Page two boom", False), ("Page three OK", False)])
    res = PdfExtractor().extract(pdf_bytes, filename="flaky.pdf")
    assert res.extraction_completeness == "partial"
    assert res.extracted_page_count == 2
    assert res.unreadable_pages == [2]
    assert res.image_only_pages == []
    assert any("2" in w and "RuntimeError" in w for w in res.extraction_warnings)


def test_docx_extractor_rich_markdown_structure_and_offsets() -> None:
    docx_bytes = _build_rich_docx()
    res = DocxExtractor().extract(docx_bytes, filename="rich.docx")

    assert res.detected_mime == MIME_DOCX
    assert res.extractor_engine == "python-docx"
    assert res.extraction_completeness == "complete"
    assert res.char_count == len(res.text)

    # Headings preserved as ATX # .. ####
    assert "# Platform Architecture" in res.text
    assert "## Ingestion Layer" in res.text
    assert "### Security Controls" in res.text
    assert "#### Outline Heading Four" in res.text

    # Safe hyperlink rendered, unsafe schemes and missing rel rendered as plain label only
    assert "[WikiMe Docs](https://wikime.example/docs)" in res.text
    assert "javascript:" not in res.text.lower()
    assert "data:" not in res.text.lower()
    assert "vbscript:" not in res.text.lower()
    assert "click me" in res.text
    assert "payload" in res.text
    assert "script" in res.text
    assert "orphan label" in res.text

    # Strikethrough runs coalesced; disabled & whitespace-only strikes skipped
    assert "~~old limit~~" in res.text
    assert "~~legacy~~" in res.text
    assert "~~active~~" not in res.text
    assert "~~~~" not in res.text

    # Ordered/unordered nested list + missing numId fallback
    expected_list = (
        "1. Validate archive\n"
        "  - Check entry count\n"
        "  - Scan XML for DTD\n"
        "2. Extract markdown\n"
        "- Unknown numId fallback"
    )
    assert expected_list in res.text

    # Real Markdown pipe table with literal pipe escaped
    expected_table = (
        "| Rule | Action |\n"
        "| --- | --- |\n"
        "| DTD \\| ENTITY | Reject immediately |\n"
        "| Traversal | Block .. paths |"
    )
    assert expected_table in res.text

    # Offsets exact for every block
    lines = res.text.split("\n")
    for block in res.blocks:
        assert res.text[block.char_start : block.char_end] == block.text
        assert block.line_start is not None and block.line_end is not None
        assert "\n".join(lines[block.line_start - 1 : block.line_end]) == block.text

    # Heading metadata stays clean (without '# ' prefix)
    inline_block = next(b for b in res.blocks if "WikiMe Docs" in b.text)
    assert inline_block.section_heading == "Outline Heading Four"

    # Output round-trips cleanly through lossless parser
    parsed = parse_lossless_blocks(res.text, file_extension=".md")
    for blk in parsed.blocks:
        assert res.text[blk.start : blk.end] == blk.text
    assert any(b.block_type == "table" for b in parsed.blocks)
    assert any(b.block_type == "list" for b in parsed.blocks)


def _minimal_docx_zip(
    entries: dict[str, bytes],
    *,
    compression: int = zipfile.ZIP_DEFLATED,
) -> bytes:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", compression=compression) as zf:
        for name, content in entries.items():
            zf.writestr(name, content)
    return buf.getvalue()


@pytest.mark.parametrize(
    ("entry_name", "payload", "compression"),
    [
        (
            "word/document.xml",
            b'<!DOCTYPE foo [<!ENTITY xxe "boom">]><w:document/>',
            zipfile.ZIP_DEFLATED,
        ),
        ("word/document.xml", b"<!doctype html><w:document/>", zipfile.ZIP_DEFLATED),
        (
            "word/_rels/document.xml.rels",
            b'<!ENTITY lol "lol"><Relationships/>',
            zipfile.ZIP_DEFLATED,
        ),
        (
            "word/document.xml",
            ('<!DOCTYPE foo SYSTEM "http://evil"><w:document/>').encode("utf-16-le"),
            zipfile.ZIP_DEFLATED,
        ),
        (
            "word/document.xml",
            b"<w:document>" + b" " * 65520 + b'<!ENTITY split "yes"/></w:document>',
            zipfile.ZIP_STORED,
        ),
    ],
)
def test_docx_xxe_and_dtd_rejected(
    entry_name: str,
    payload: bytes,
    compression: int,
) -> None:
    entries = {"word/document.xml": b"<w:document/>"}
    entries[entry_name] = payload
    raw = _minimal_docx_zip(entries, compression=compression)
    with pytest.raises(ExtractionError) as exc:
        validate_docx_zip_archive(raw)
    assert exc.value.code == EXTRACTION_CORRUPT_FILE


@pytest.mark.parametrize(
    "bad_name",
    ["../evil.xml", "word/../../evil.xml", "/etc/passwd", r"word\..\evil.xml", "C:/evil.xml"],
)
def test_docx_zip_path_traversal_rejected(bad_name: str) -> None:
    raw = _minimal_docx_zip({"word/document.xml": b"<w:document/>", bad_name: b"x"})
    with pytest.raises(ExtractionError) as exc:
        validate_docx_zip_archive(raw)
    assert exc.value.code == EXTRACTION_CORRUPT_FILE


def test_docx_zip_entry_cap_and_forged_header_bomb_rejected() -> None:
    # Entry count > 500
    many_entries = {"word/document.xml": b"<w:document/>"}
    for i in range(501):
        many_entries[f"word/extra_{i}.txt"] = b"ok"
    with pytest.raises(ExtractionError) as cap_exc:
        validate_docx_zip_archive(_minimal_docx_zip(many_entries))
    assert cap_exc.value.code == EXTRACTION_ZIP_BOMB

    # 1. Forged ZIP header: claims 100 bytes but real compressed stream is 2 MB -> rejected
    real_zip = _minimal_docx_zip({"word/document.xml": b"A" * (2 * 1024 * 1024)})
    forged = _forge_central_dir_file_size(real_zip, "word/document.xml", 100)
    with pytest.raises(ExtractionError) as forged_exc:
        validate_docx_zip_archive(forged)
    assert forged_exc.value.code in {EXTRACTION_ZIP_BOMB, EXTRACTION_CORRUPT_FILE}

    # 2. High-ratio bomb (>100:1) -> EXTRACTION_ZIP_BOMB
    with pytest.raises(ExtractionError) as bomb_exc:
        validate_docx_zip_archive(real_zip)
    assert bomb_exc.value.code == EXTRACTION_ZIP_BOMB

    # 3. Streaming guard directly rejects >20 MB actual bytes even with benign header
    from app.extraction import docx as docx_mod

    class _FakeStream:
        def __init__(self) -> None:
            self._emitted = 0

        def __enter__(self) -> Self:
            return self

        def __exit__(self, *args: object) -> None:
            pass

        def read(self, size: int = 65536) -> bytes:
            if self._emitted >= docx_mod.MAX_DOCUMENT_XML_BYTES + 65536:
                return b""
            self._emitted += size
            return b"x" * size

    class _FakeZip:
        def open(self, info: zipfile.ZipInfo, mode: str = "r") -> _FakeStream:
            del info, mode
            return _FakeStream()

    fake_info = zipfile.ZipInfo("word/document.xml")
    fake_info.compress_size = 500_000
    fake_info.file_size = 100
    with pytest.raises(ExtractionError) as stream_exc:
        docx_mod._scan_xml_entry_for_xxe(_FakeZip(), fake_info, running_total_bytes=0)  # type: ignore[arg-type]
    assert stream_exc.value.code == EXTRACTION_ZIP_BOMB


def test_docling_pdf_extractor_disabled_and_missing_library(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    extractor = DoclingPdfExtractor()
    assert docling_mod.DOCLING_ENABLED is False
    assert extractor.is_enabled() is False

    # Disabled by default
    with pytest.raises(ExtractionError) as dis_exc:
        extractor.extract(b"%PDF-1.4", filename="sample.pdf")
    assert dis_exc.value.code == EXTRACTION_UNAVAILABLE
    assert dis_exc.value.retryable is False

    # Enabled without docling installed -> clean EXTRACTION_UNAVAILABLE
    monkeypatch.setattr(docling_mod, "DOCLING_ENABLED", True)
    monkeypatch.setitem(sys.modules, "docling", None)
    monkeypatch.setitem(sys.modules, "docling.document_converter", None)
    with pytest.raises(ExtractionError) as miss_exc:
        extractor.extract(b"%PDF-1.4", filename="sample.pdf")
    assert miss_exc.value.code == EXTRACTION_UNAVAILABLE
    assert miss_exc.value.retryable is False


def test_lossless_parser_phase3_edge_cases() -> None:
    cases = [
        # Bare text
        "Just a single bare line with Café ☕ and 🚀 emoji.",
        # Heading-free mixed ordered / unordered / nested lists + blank slot 6.
        (
            "1. Buy milk\n"
            "2. Review PR\n"
            "  - Check tests\n"
            "  - Verify SQL\n"
            "5. ~~Cancel old vendor~~\n"
            "6. \n"
            "7. Archive notes"
        ),
        # Link-only section & labeled links
        (
            "# Links\n\n"
            "- [WikiMe](https://wikime.example/app)\n"
            "- https://example.org/docs\n"
        ),
        # Strikethrough inline & list
        "Keep ~~deprecated endpoint~~ replaced by `/v2/ingest`.",
        # Markdown pipe table
        (
            "| Service | Notes |\n"
            "| --- | --- |\n"
            "| wikime-ai | Ingestion 🚀 |\n"
            "| wikime-db | PostgreSQL |\n"
        ),
        # Python + SQL code blocks preserving indentation
        (
            "```python\n"
            "def add(a, b):\n"
            "    if a > 0:\n"
            "        return a + b\n"
            "    return b\n"
            "```\n\n"
            "```sql\n"
            "SELECT id, title\n"
            "  FROM items\n"
            " WHERE deleted_at IS NULL;\n"
            "```"
        ),
    ]

    for sample in cases:
        doc = parse_lossless_blocks(sample, file_extension=".md")
        assert len(doc.blocks) >= 1
        for block in doc.blocks:
            assert sample[block.start : block.end] == block.text

    # Verify blank slot 6. metadata specifically
    list_doc = parse_lossless_blocks(cases[1], file_extension=".md")
    assert len(list_doc.blocks) == 1
    blk = list_doc.blocks[0]
    assert blk.block_type == "list"
    assert "6" in blk.metadata["empty_slot_markers"]
    assert blk.metadata["has_struck_through_items"] is True

    # Verify link-only metadata
    link_doc = parse_lossless_blocks(cases[2], file_extension=".md")
    list_blk = next(b for b in link_doc.blocks if b.block_type == "list")
    assert list_blk.metadata["is_link_only"] is True
    assert len(list_blk.metadata["links"]) == 2

    # Verify strikethrough metadata
    strike_doc = parse_lossless_blocks(cases[3], file_extension=".md")
    assert strike_doc.blocks[0].metadata["strikethrough_spans"][0]["inner_text"] == "deprecated endpoint"

    # Verify code indentation preserved byte-for-byte
    code_doc = parse_lossless_blocks(cases[5], file_extension=".md")
    py_blk, sql_blk = code_doc.blocks
    assert py_blk.block_type == "code"
    assert "        return a + b" in py_blk.text
    assert sql_blk.block_type == "code"
    assert "  FROM items\n WHERE deleted_at IS NULL;" in sql_blk.text

    # Verify Unicode/emoji exact offsets
    uni_raw = "# नमस्ते 🙏\r\n\r\n🚀 Launch note with café.\r\n"
    uni_doc = parse_lossless_blocks(uni_raw, file_extension=".md")
    for block in uni_doc.blocks:
        assert uni_raw[block.start : block.end] == block.text
