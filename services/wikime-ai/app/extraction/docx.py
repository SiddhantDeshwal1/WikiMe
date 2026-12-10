"""DOCX extractor using python-docx with pre-flight ZIP bomb validation."""

from __future__ import annotations

import io
import zipfile
from collections.abc import Iterator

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


def validate_docx_zip_archive(data: bytes) -> None:
    """Verify DOCX ZIP container integrity and reject ZIP bombs before parsing."""
    try:
        zf = zipfile.ZipFile(io.BytesIO(data), mode="r")
    except (zipfile.BadZipFile, OSError) as exc:
        raise ExtractionError(
            EXTRACTION_CORRUPT_FILE,
            "Invalid or corrupt DOCX ZIP archive.",
        ) from exc

    with zf:
        infos = zf.infolist()
        names = {info.filename for info in infos}
        if "word/document.xml" not in names:
            raise ExtractionError(
                EXTRACTION_CORRUPT_FILE,
                "DOCX archive is missing required word/document.xml entry.",
            )

        total_uncompressed = 0
        total_compressed = 0

        for info in infos:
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
                )

            if compress_size > 0 and (file_size / compress_size) > MAX_ZIP_COMPRESSION_RATIO:
                raise ExtractionError(
                    EXTRACTION_ZIP_BOMB,
                    "DOCX archive compression ratio exceeds 100:1 safety limit.",
                    details={"entry": info.filename},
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

        # Bounded stream-read of word/document.xml to catch forged ZIP central-directory headers
        doc_info = zf.getinfo("word/document.xml")
        actual_bytes = 0
        try:
            with zf.open(doc_info, mode="r") as member:
                while True:
                    chunk = member.read(65536)
                    if not chunk:
                        break
                    actual_bytes += len(chunk)
                    if actual_bytes > MAX_DOCUMENT_XML_BYTES:
                        raise ExtractionError(
                            EXTRACTION_ZIP_BOMB,
                            "DOCX word/document.xml actual decompressed size exceeds 20 MB.",
                        )
                    if (
                        doc_info.compress_size > 0
                        and actual_bytes > 1024 * 1024
                        and (actual_bytes / doc_info.compress_size) > MAX_ZIP_COMPRESSION_RATIO
                    ):
                        raise ExtractionError(
                            EXTRACTION_ZIP_BOMB,
                            "DOCX word/document.xml actual compression ratio exceeds 100:1.",
                        )
        except ExtractionError:
            raise
        except Exception as exc:
            raise ExtractionError(
                EXTRACTION_CORRUPT_FILE,
                "Failed to read DOCX word/document.xml stream.",
            ) from exc


def _iter_body_items(doc: DocxDocument) -> Iterator[Paragraph | Table]:
    body = doc.element.body
    for child in body.iterchildren():
        if isinstance(child, CT_P):
            yield Paragraph(child, doc)
        elif isinstance(child, CT_Tbl):
            yield Table(child, doc)


def _is_heading_paragraph(paragraph: Paragraph) -> bool:
    style = getattr(paragraph, "style", None)
    style_name = (getattr(style, "name", None) or "").strip().lower()
    if style_name.startswith("heading") or style_name == "title" or style_name == "subtitle":
        return True
    p_pr = getattr(paragraph._element, "pPr", None)
    if p_pr is not None and getattr(p_pr, "outlineLvl", None) is not None:
        return True
    return False


class DocxExtractor:
    """Extractor for Microsoft Word .docx documents preserving headings, paragraphs, and tables."""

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

        def _append_block(block_text: str, *, is_heading: bool) -> None:
            nonlocal cursor, para_idx
            cleaned = block_text.strip()
            if not cleaned:
                return
            char_start = cursor + (2 if assembled_parts else 0)
            char_end = char_start + len(cleaned)
            if char_end > max_chars:
                raise ExtractionError(
                    EXTRACTION_CHAR_LIMIT_EXCEEDED,
                    f"Extracted DOCX text exceeds maximum limit of {max_chars} characters.",
                    details={"max_chars": max_chars, "char_count": char_end},
                )
            assembled_parts.append(cleaned)
            blocks.append(
                ExtractedBlock(
                    text=cleaned,
                    page_number=None,
                    section_heading=current_heading,
                    paragraph_index=para_idx,
                    char_start=char_start,
                    char_end=char_end,
                    is_heading=is_heading,
                )
            )
            cursor = char_end
            para_idx += 1

        for item in _iter_body_items(doc):
            if isinstance(item, Paragraph):
                text = item.text.strip()
                if not text:
                    continue
                is_heading = _is_heading_paragraph(item)
                if is_heading:
                    current_heading = text
                _append_block(text, is_heading=is_heading)
            elif isinstance(item, Table):
                for row in item.rows:
                    cell_texts = [
                        " ".join(cell.text.split()) for cell in row.cells if cell.text.strip()
                    ]
                    if cell_texts:
                        _append_block(" | ".join(cell_texts), is_heading=False)

        full_text = "\n\n".join(assembled_parts)
        return ExtractionResult(
            detected_mime=MIME_DOCX,
            text=full_text,
            blocks=blocks,
            page_count=None,
            char_count=len(full_text),
            metadata={"filename": filename, "block_count": len(blocks)},
        )
