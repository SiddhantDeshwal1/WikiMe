"""DOCX extractor using python-docx with XXE, path-traversal, and ZIP-bomb guards."""

from __future__ import annotations

import io
import re
import zipfile
from collections.abc import Iterator
from urllib.parse import urlsplit
from xml.etree import ElementTree as ET

from docx import Document
from docx.document import Document as DocxDocument
from docx.oxml.table import CT_Tbl
from docx.oxml.text.paragraph import CT_P
from docx.table import Table
from docx.text.paragraph import Paragraph

from app.extraction.protocols import (
    EXTRACTION_CHAR_LIMIT_EXCEEDED,
    EXTRACTION_CORRUPT_FILE,
    EXTRACTION_ZIP_BOMB,
    MIME_DOCX,
    ExtractedBlock,
    ExtractionError,
    ExtractionResult,
)

MAX_DOCUMENT_XML_BYTES = 20 * 1024 * 1024  # 20 MB
MAX_ZIP_COMPRESSION_RATIO = 100.0
MAX_TOTAL_UNCOMPRESSED_BYTES = 50 * 1024 * 1024  # 50 MB
MAX_ZIP_ENTRIES = 500

_XXE_GUARD_RE = re.compile(rb"<!(?:doctype|entity)\b", re.IGNORECASE)
_DRIVE_LETTER_RE = re.compile(r"^[A-Za-z]:")
_HEADING_STYLE_RE = re.compile(r"^heading\s*([1-6])$", re.IGNORECASE)
_UNSAFE_SCHEMES = frozenset({"javascript", "data", "vbscript"})
_ORDERED_NUM_FMTS = frozenset(
    {
        "decimal",
        "decimalZero",
        "lowerLetter",
        "upperLetter",
        "lowerRoman",
        "upperRoman",
        "ordinal",
        "cardinalText",
        "ordinalText",
    }
)

_W_NS = "http://schemas.openxmlformats.org/wordprocessingml/2006/main"
_R_NS = "http://schemas.openxmlformats.org/officeDocument/2006/relationships"
_REL_NS = "http://schemas.openxmlformats.org/package/2006/relationships"

_W_TAG = f"{{{_W_NS}}}"
_R_ID_ATTR = f"{{{_R_NS}}}id"


def _is_unsafe_zip_entry_name(name: str) -> bool:
    if not name or "\x00" in name:
        return True
    normalized = name.replace("\\", "/")
    if normalized.startswith("/") or _DRIVE_LETTER_RE.match(normalized):
        return True
    parts = normalized.split("/")
    return ".." in parts


def _scan_xml_entry_for_xxe(
    zf: zipfile.ZipFile,
    info: zipfile.ZipInfo,
    *,
    running_total_bytes: int,
) -> int:
    """Stream-scan an XML/rels entry for forbidden DTD/ENTITY declarations and size bombs."""
    is_document_xml = info.filename == "word/document.xml"
    entry_bytes = 0
    tail = b""

    try:
        with zf.open(info, mode="r") as member:
            while True:
                chunk = member.read(65536)
                if not chunk:
                    break
                entry_bytes += len(chunk)
                running_total_bytes += len(chunk)

                if is_document_xml and entry_bytes > MAX_DOCUMENT_XML_BYTES:
                    raise ExtractionError(
                        EXTRACTION_ZIP_BOMB,
                        "DOCX word/document.xml actual decompressed size exceeds 20 MB.",
                        details={"entry": info.filename, "limit": MAX_DOCUMENT_XML_BYTES},
                    )
                if running_total_bytes > MAX_TOTAL_UNCOMPRESSED_BYTES:
                    raise ExtractionError(
                        EXTRACTION_ZIP_BOMB,
                        "DOCX actual total uncompressed archive size exceeds safety limit.",
                        details={"entry": info.filename, "limit": MAX_TOTAL_UNCOMPRESSED_BYTES},
                    )
                if (
                    info.compress_size > 0
                    and entry_bytes > 1024 * 1024
                    and (entry_bytes / info.compress_size) > MAX_ZIP_COMPRESSION_RATIO
                ):
                    raise ExtractionError(
                        EXTRACTION_ZIP_BOMB,
                        "DOCX archive entry actual compression ratio exceeds 100:1.",
                        details={"entry": info.filename},
                    )

                # Strip NUL bytes so UTF-16LE/BE encoded <!DOCTYPE / <!ENTITY are also caught.
                probe = (tail + chunk).replace(b"\x00", b"")
                if _XXE_GUARD_RE.search(probe):
                    raise ExtractionError(
                        EXTRACTION_CORRUPT_FILE,
                        "DOCX XML entry contains forbidden DTD or ENTITY declaration.",
                        details={"entry": info.filename},
                    )
                # Keep raw tail large enough for split UTF-16 <!DOCTYPE sequences across chunks.
                tail = (tail + chunk)[-64:]
    except ExtractionError:
        raise
    except Exception as exc:
        raise ExtractionError(
            EXTRACTION_CORRUPT_FILE,
            f"Failed to read DOCX archive entry {info.filename}.",
            details={"entry": info.filename},
        ) from exc

    return running_total_bytes


def validate_docx_zip_archive(data: bytes) -> None:
    """Verify DOCX ZIP container integrity, reject traversal, ZIP bombs, and XXE/DTD XML."""
    try:
        zf = zipfile.ZipFile(io.BytesIO(data), mode="r")
    except (zipfile.BadZipFile, OSError) as exc:
        raise ExtractionError(
            EXTRACTION_CORRUPT_FILE,
            "Invalid or corrupt DOCX ZIP archive.",
        ) from exc

    with zf:
        infos = zf.infolist()
        if len(infos) > MAX_ZIP_ENTRIES:
            raise ExtractionError(
                EXTRACTION_ZIP_BOMB,
                f"DOCX archive exceeds maximum entry limit ({len(infos)} > {MAX_ZIP_ENTRIES}).",
                details={"entry_count": len(infos), "limit": MAX_ZIP_ENTRIES},
            )

        names: set[str] = set()
        total_uncompressed = 0
        total_compressed = 0

        for info in infos:
            if _is_unsafe_zip_entry_name(info.filename):
                raise ExtractionError(
                    EXTRACTION_CORRUPT_FILE,
                    "DOCX archive contains unsafe entry path.",
                    details={"entry": info.filename},
                )
            names.add(info.filename)

            file_size = max(0, info.file_size)
            compress_size = max(0, info.compress_size)
            total_uncompressed += file_size
            total_compressed += compress_size

            if info.filename == "word/document.xml" and file_size > MAX_DOCUMENT_XML_BYTES:
                raise ExtractionError(
                    EXTRACTION_ZIP_BOMB,
                    "DOCX word/document.xml exceeds 20 MB uncompressed safety limit.",
                    details={"file_size": file_size, "limit": MAX_DOCUMENT_XML_BYTES},
                )

            if compress_size == 0 and file_size > 0:
                raise ExtractionError(
                    EXTRACTION_ZIP_BOMB,
                    "DOCX archive contains suspicious zero-compressed-size entry.",
                    details={"entry": info.filename},
                )

            if compress_size > 0 and (file_size / compress_size) > MAX_ZIP_COMPRESSION_RATIO:
                raise ExtractionError(
                    EXTRACTION_ZIP_BOMB,
                    "DOCX archive compression ratio exceeds 100:1 safety limit.",
                    details={"entry": info.filename},
                )

        if "word/document.xml" not in names:
            raise ExtractionError(
                EXTRACTION_CORRUPT_FILE,
                "DOCX archive is missing required word/document.xml entry.",
            )

        if total_uncompressed > MAX_TOTAL_UNCOMPRESSED_BYTES:
            raise ExtractionError(
                EXTRACTION_ZIP_BOMB,
                "DOCX total uncompressed archive size exceeds safety limit.",
            )

        if (
            total_compressed > 0
            and total_uncompressed > 1024 * 1024
            and (total_uncompressed / total_compressed) > MAX_ZIP_COMPRESSION_RATIO
        ):
            raise ExtractionError(
                EXTRACTION_ZIP_BOMB,
                "DOCX aggregate compression ratio exceeds 100:1 safety limit.",
            )

        # Bounded stream-read of all .xml/.rels entries to catch forged headers and XXE/DTDs.
        actual_total_bytes = 0
        for info in infos:
            if info.is_dir():
                continue
            lower_name = info.filename.lower()
            if lower_name.endswith((".xml", ".rels")):
                actual_total_bytes = _scan_xml_entry_for_xxe(
                    zf,
                    info,
                    running_total_bytes=actual_total_bytes,
                )


def _iter_body_items(doc: DocxDocument) -> Iterator[Paragraph | Table]:
    body = doc.element.body
    for child in body.iterchildren():
        if isinstance(child, CT_P):
            yield Paragraph(child, doc)
        elif isinstance(child, CT_Tbl):
            yield Table(child, doc)


def _load_hyperlink_rels(data: bytes) -> dict[str, str]:
    """Read word/_rels/document.xml.rels safely into an rId -> target URL map."""
    rels: dict[str, str] = {}
    with zipfile.ZipFile(io.BytesIO(data), mode="r") as zf:
        if "word/_rels/document.xml.rels" not in zf.namelist():
            return rels
        try:
            raw = zf.read("word/_rels/document.xml.rels")
            root = ET.fromstring(raw)
        except (KeyError, ET.ParseError, OSError):
            return rels

    for elem in root.iter():
        if elem.tag not in (f"{{{_REL_NS}}}Relationship", "Relationship"):
            continue
        rel_id = elem.attrib.get("Id")
        target = elem.attrib.get("Target")
        if rel_id and target:
            rels[rel_id] = target.strip()
    return rels


def _load_numbering_formats(data: bytes) -> dict[str, dict[int, str]]:
    """Read word/numbering.xml into numId -> {ilvl: numFmt}."""
    abstract_fmts: dict[str, dict[int, str]] = {}
    num_to_abstract: dict[str, str] = {}

    with zipfile.ZipFile(io.BytesIO(data), mode="r") as zf:
        if "word/numbering.xml" not in zf.namelist():
            return {}
        try:
            raw = zf.read("word/numbering.xml")
            root = ET.fromstring(raw)
        except (KeyError, ET.ParseError, OSError):
            return {}

    abstract_tag = f"{_W_TAG}abstractNum"
    abstract_id_attr = f"{_W_TAG}abstractNumId"
    lvl_tag = f"{_W_TAG}lvl"
    ilvl_attr = f"{_W_TAG}ilvl"
    num_fmt_tag = f"{_W_TAG}numFmt"
    val_attr = f"{_W_TAG}val"
    num_tag = f"{_W_TAG}num"
    num_id_attr = f"{_W_TAG}numId"
    abs_ref_tag = f"{_W_TAG}abstractNumId"

    for abs_el in root.findall(abstract_tag):
        abs_id = abs_el.attrib.get(abstract_id_attr)
        if abs_id is None:
            continue
        lvls: dict[int, str] = {}
        for lvl_el in abs_el.findall(lvl_tag):
            ilvl_raw = lvl_el.attrib.get(ilvl_attr)
            if ilvl_raw is None:
                continue
            try:
                ilvl = int(ilvl_raw)
            except ValueError:
                continue
            num_fmt_el = lvl_el.find(num_fmt_tag)
            if num_fmt_el is not None:
                fmt = num_fmt_el.attrib.get(val_attr)
                if fmt:
                    lvls[ilvl] = fmt
        abstract_fmts[abs_id] = lvls

    for num_el in root.findall(num_tag):
        num_id = num_el.attrib.get(num_id_attr)
        abs_ref = num_el.find(abs_ref_tag)
        if num_id is not None and abs_ref is not None:
            abs_id = abs_ref.attrib.get(val_attr)
            if abs_id is not None:
                num_to_abstract[num_id] = abs_id

    return {
        num_id: dict(abstract_fmts.get(abs_id, {}))
        for num_id, abs_id in num_to_abstract.items()
    }


def _is_safe_hyperlink_url(url: str) -> bool:
    cleaned = "".join(ch for ch in url if ord(ch) >= 32).strip()
    if not cleaned:
        return False
    parsed = urlsplit(cleaned)
    scheme = parsed.scheme.lower()
    if scheme in _UNSAFE_SCHEMES:
        return False
    # Reject obfuscated schemes like "java\tscript:" stripped above.
    lower = cleaned.lower()
    return not any(lower.startswith(f"{bad}:") for bad in _UNSAFE_SCHEMES)


def _ooxml_bool_enabled(elem: object | None) -> bool:
    if elem is None:
        return False
    val = getattr(elem, "attrib", {}).get(f"{_W_TAG}val")
    if val is None:
        return True
    return val.strip().lower() not in {"0", "false", "off", "no"}


def _run_is_struck(run_el: object) -> bool:
    r_pr = run_el.find(f"{_W_TAG}rPr")  # type: ignore[attr-defined]
    if r_pr is None:
        return False
    return _ooxml_bool_enabled(r_pr.find(f"{_W_TAG}strike")) or _ooxml_bool_enabled(
        r_pr.find(f"{_W_TAG}dstrike")
    )


def _extract_run_text(run_el: object) -> str:
    parts: list[str] = []
    for child in run_el:  # type: ignore[attr-defined]
        tag = child.tag
        if tag == f"{_W_TAG}t":
            if child.text:
                parts.append(child.text)
        elif tag == f"{_W_TAG}tab":
            parts.append("\t")
        elif tag in (f"{_W_TAG}br", f"{_W_TAG}cr"):
            parts.append("\n")
    return "".join(parts)


def _format_strike_segment(text: str) -> str:
    if not text or not text.strip():
        return text
    leading_len = len(text) - len(text.lstrip())
    trailing_len = len(text) - len(text.rstrip())
    leading = text[:leading_len]
    trailing = text[len(text) - trailing_len :] if trailing_len else ""
    core = text[leading_len : len(text) - trailing_len if trailing_len else len(text)]
    return f"{leading}~~{core}~~{trailing}"


def _render_runs_markdown(run_elements: Iterator[object]) -> str:
    """Render contiguous run elements while coalescing adjacent strikethrough runs."""
    segments: list[tuple[bool, str]] = []
    for el in run_elements:
        if el.tag != f"{_W_TAG}r":  # type: ignore[attr-defined]
            continue
        text = _extract_run_text(el)
        if not text:
            continue
        struck = _run_is_struck(el)
        if segments and segments[-1][0] == struck:
            segments[-1] = (struck, segments[-1][1] + text)
        else:
            segments.append((struck, text))

    out: list[str] = []
    for struck, text in segments:
        out.append(_format_strike_segment(text) if struck else text)
    return "".join(out)


def _render_paragraph_inline_markdown(
    p_el: object,
    hyperlink_rels: dict[str, str],
) -> tuple[str, str]:
    """Return ``(markdown_text, plain_text)`` for a w:p element."""
    md_parts: list[str] = []
    plain_parts: list[str] = []
    pending_runs: list[object] = []

    def _flush_runs() -> None:
        if not pending_runs:
            return
        md_parts.append(_render_runs_markdown(iter(pending_runs)))
        for run in pending_runs:
            plain_parts.append(_extract_run_text(run))
        pending_runs.clear()

    for child in p_el:  # type: ignore[attr-defined]
        tag = child.tag
        if tag == f"{_W_TAG}r":
            pending_runs.append(child)
        elif tag == f"{_W_TAG}hyperlink":
            _flush_runs()
            label_md = _render_runs_markdown(iter(child))
            label_plain = "".join(
                _extract_run_text(r) for r in child if r.tag == f"{_W_TAG}r"
            )
            plain_parts.append(label_plain)
            rel_id = child.attrib.get(_R_ID_ATTR)
            target_url = hyperlink_rels.get(rel_id, "") if rel_id else ""
            safe_url = target_url.replace("\r", "").replace("\n", "").strip()
            if rel_id and safe_url and _is_safe_hyperlink_url(safe_url):
                md_url = safe_url.replace(")", "%29")
                label_clean = label_md.strip()
                if label_clean:
                    md_parts.append(f"[{label_clean}]({md_url})")
                else:
                    md_parts.append(md_url)
            else:
                md_parts.append(label_md)
        elif tag in (f"{_W_TAG}ins", f"{_W_TAG}smartTag"):
            for sub in child:
                if sub.tag == f"{_W_TAG}r":
                    pending_runs.append(sub)

    _flush_runs()
    return "".join(md_parts), "".join(plain_parts)


def _heading_level(paragraph: Paragraph) -> int | None:
    style = getattr(paragraph, "style", None)
    style_name = (getattr(style, "name", None) or "").strip()
    if style_name:
        m = _HEADING_STYLE_RE.match(style_name)
        if m:
            return int(m.group(1))
        lowered = style_name.lower()
        if lowered == "title":
            return 1
        if lowered == "subtitle":
            return 2

    p_pr = getattr(paragraph._element, "pPr", None)
    if p_pr is not None:
        outline_lvl = getattr(p_pr, "outlineLvl", None)
        if outline_lvl is not None:
            raw_val = outline_lvl.attrib.get(f"{_W_TAG}val")
            if raw_val is not None:
                try:
                    lvl = int(raw_val)
                except ValueError:
                    return None
                if 0 <= lvl <= 5:
                    return lvl + 1
    return None


def _list_info(
    paragraph: Paragraph,
    numbering_formats: dict[str, dict[int, str]],
) -> tuple[str, int, bool] | None:
    """Return ``(num_id, ilvl, is_ordered)`` if paragraph is a Word list item."""
    p_pr = paragraph._element.find(f"{_W_TAG}pPr")
    if p_pr is None:
        return None
    num_pr = p_pr.find(f"{_W_TAG}numPr")
    if num_pr is None:
        return None
    num_id_el = num_pr.find(f"{_W_TAG}numId")
    num_id = num_id_el.attrib.get(f"{_W_TAG}val") if num_id_el is not None else None
    if num_id is None or num_id == "0":
        return None
    ilvl_el = num_pr.find(f"{_W_TAG}ilvl")
    ilvl = 0
    if ilvl_el is not None:
        try:
            ilvl = max(0, int(ilvl_el.attrib.get(f"{_W_TAG}val", "0")))
        except ValueError:
            ilvl = 0
    fmt = numbering_formats.get(num_id, {}).get(ilvl)
    is_ordered = fmt in _ORDERED_NUM_FMTS if fmt else False
    return num_id, ilvl, is_ordered


def _escape_table_cell(text: str) -> str:
    collapsed = " ".join(text.split())
    return collapsed.replace("|", "\\|")


def _render_table_markdown(table: Table, hyperlink_rels: dict[str, str]) -> str:
    rendered_rows: list[list[str]] = []
    for row in table.rows:
        cells: list[str] = []
        for cell in row.cells:
            cell_parts: list[str] = []
            for p_el in cell._tc.findall(f"{_W_TAG}p"):
                md_text, _ = _render_paragraph_inline_markdown(p_el, hyperlink_rels)
                if md_text.strip():
                    cell_parts.append(md_text.strip())
            cells.append(_escape_table_cell(" ".join(cell_parts)))
        rendered_rows.append(cells)

    if not rendered_rows or not any(any(c for c in r) for r in rendered_rows):
        return ""

    col_count = max(len(r) for r in rendered_rows)
    if col_count == 0:
        return ""

    normalized_rows = [r + [""] * (col_count - len(r)) for r in rendered_rows]
    header = "| " + " | ".join(normalized_rows[0]) + " |"
    separator = "| " + " | ".join(["---"] * col_count) + " |"
    body = ["| " + " | ".join(row) + " |" for row in normalized_rows[1:]]
    return "\n".join([header, separator, *body])


class DocxExtractor:
    """Extractor for Microsoft Word .docx documents preserving Markdown structure."""

    supported_mimes: frozenset[str] = frozenset({MIME_DOCX})

    def extract(
        self,
        data: bytes,
        *,
        filename: str = "",
        detected_mime: str | None = None,
        max_chars: int = 200_000,
        max_pdf_pages: int = 100,
    ) -> ExtractionResult:
        del detected_mime, max_pdf_pages
        validate_docx_zip_archive(data)

        try:
            doc = Document(io.BytesIO(data))
            hyperlink_rels = _load_hyperlink_rels(data)
            numbering_formats = _load_numbering_formats(data)
        except ExtractionError:
            raise
        except Exception as exc:
            raise ExtractionError(
                EXTRACTION_CORRUPT_FILE,
                "Unable to parse DOCX document XML.",
            ) from exc

        blocks: list[ExtractedBlock] = []
        assembled_parts: list[str] = []
        current_heading: str | None = None
        para_idx = 0
        cursor = 0
        line_cursor = 0
        pending_list_lines: list[str] = []
        list_counters: dict[tuple[str, int], int] = {}

        def _append_block(block_text: str, *, is_heading: bool) -> None:
            nonlocal cursor, line_cursor, para_idx
            cleaned = block_text.strip("\r\n") if not is_heading else block_text.strip()
            if not cleaned.strip():
                return
            char_start = cursor + (2 if assembled_parts else 0)
            char_end = char_start + len(cleaned)
            if char_end > max_chars:
                raise ExtractionError(
                    EXTRACTION_CHAR_LIMIT_EXCEEDED,
                    f"Extracted DOCX text exceeds maximum limit of {max_chars} characters.",
                    details={"max_chars": max_chars, "char_count": char_end},
                )
            line_start = line_cursor + (1 if assembled_parts else 0) + 1
            line_end = line_start + cleaned.count("\n")

            assembled_parts.append(cleaned)
            blocks.append(
                ExtractedBlock(
                    text=cleaned,
                    page_number=None,
                    section_heading=current_heading,
                    paragraph_index=para_idx,
                    char_start=char_start,
                    char_end=char_end,
                    line_start=line_start,
                    line_end=line_end,
                    is_heading=is_heading,
                )
            )
            cursor = char_end
            line_cursor = line_end
            para_idx += 1

        def _flush_list() -> None:
            if not pending_list_lines:
                return
            _append_block("\n".join(pending_list_lines), is_heading=False)
            pending_list_lines.clear()

        for item in _iter_body_items(doc):
            if isinstance(item, Paragraph):
                md_raw, plain_raw = _render_paragraph_inline_markdown(
                    item._element,
                    hyperlink_rels,
                )
                md_text = md_raw.strip()
                plain_text = plain_raw.strip()
                if not md_text:
                    continue

                heading_lvl = _heading_level(item)
                if heading_lvl is not None:
                    _flush_list()
                    list_counters.clear()
                    current_heading = plain_text or md_text
                    _append_block(f"{'#' * heading_lvl} {md_text}", is_heading=True)
                    continue

                list_meta = _list_info(item, numbering_formats)
                if list_meta is not None:
                    num_id, ilvl, is_ordered = list_meta
                    indent = "  " * ilvl
                    if is_ordered:
                        stale_keys = [
                            k for k in list_counters if k[0] == num_id and k[1] > ilvl
                        ]
                        for k in stale_keys:
                            del list_counters[k]
                        key = (num_id, ilvl)
                        count = list_counters.get(key, 0) + 1
                        list_counters[key] = count
                        marker = f"{count}."
                    else:
                        marker = "-"
                    pending_list_lines.append(f"{indent}{marker} {md_text}")
                    continue

                _flush_list()
                list_counters.clear()
                _append_block(md_text, is_heading=False)
            elif isinstance(item, Table):
                _flush_list()
                list_counters.clear()
                table_md = _render_table_markdown(item, hyperlink_rels)
                if table_md:
                    _append_block(table_md, is_heading=False)

        _flush_list()

        full_text = "\n\n".join(assembled_parts)
        return ExtractionResult(
            detected_mime=MIME_DOCX,
            text=full_text,
            blocks=blocks,
            page_count=None,
            char_count=len(full_text),
            metadata={
                "filename": filename,
                "block_count": len(blocks),
                "extractor_engine": "python-docx",
            },
            extraction_completeness="complete",
            extractor_engine="python-docx",
        )
