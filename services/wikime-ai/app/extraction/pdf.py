"""PDF extractor using pypdf with encryption, page-limit, and scanned-PDF checks."""

from __future__ import annotations

import io
from typing import Any

from pypdf import PdfReader
from pypdf.errors import PdfReadError

from app.extraction.protocols import (
    EXTRACTION_CHAR_LIMIT_EXCEEDED,
    EXTRACTION_CORRUPT_FILE,
    EXTRACTION_PAGE_LIMIT_EXCEEDED,
    EXTRACTION_PASSWORD_PROTECTED,
    EXTRACTION_SCANNED_PDF,
    MIME_PDF,
    ExtractedBlock,
    ExtractionError,
    ExtractionResult,
)
from app.extraction.text_md import parse_structured_paragraphs


def _page_has_images(page: Any) -> bool:
    try:
        if getattr(page, "images", None):
            return len(page.images) > 0
    except Exception:
        pass
    try:
        resources = page.get("/Resources")
        if resources and hasattr(resources, "get"):
            xobjects = resources.get("/XObject")
            if xobjects and hasattr(xobjects, "get_object"):
                xobj_dict = xobjects.get_object()
                for key in xobj_dict:
                    obj = xobj_dict[key].get_object()
                    if hasattr(obj, "get") and obj.get("/Subtype") == "/Image":
                        return True
    except Exception:
        pass
    return False


class PdfExtractor:
    """Extractor for PDF documents preserving page_number and paragraph offsets."""

    supported_mimes: frozenset[str] = frozenset({MIME_PDF})

    def extract(
        self,
        data: bytes,
        *,
        filename: str = "",
        detected_mime: str | None = None,
        max_chars: int = 200_000,
        max_pdf_pages: int = 100,
    ) -> ExtractionResult:
        del detected_mime
        try:
            reader = PdfReader(io.BytesIO(data), strict=False)
        except (PdfReadError, Exception) as exc:
            raise ExtractionError(
                EXTRACTION_CORRUPT_FILE,
                "Unable to parse PDF file structure.",
            ) from exc

        if reader.is_encrypted:
            raise ExtractionError(
                EXTRACTION_PASSWORD_PROTECTED,
                "Password-protected or encrypted PDFs are not supported.",
            )

        page_count = len(reader.pages)
        if page_count > max_pdf_pages:
            raise ExtractionError(
                EXTRACTION_PAGE_LIMIT_EXCEEDED,
                f"PDF exceeds maximum allowed page count ({page_count} > {max_pdf_pages}).",
                details={"page_count": page_count, "max_pdf_pages": max_pdf_pages},
            )

        all_blocks: list[ExtractedBlock] = []
        page_texts: list[str] = []
        current_heading: str | None = None
        para_idx = 0
        cursor = 0
        has_images = False

        for page_idx, page in enumerate(reader.pages, start=1):
            if _page_has_images(page):
                has_images = True
            try:
                raw_page_text = page.extract_text() or ""
            except Exception as exc:
                raise ExtractionError(
                    EXTRACTION_CORRUPT_FILE,
                    f"Failed to extract text from PDF page {page_idx}.",
                ) from exc

            if not raw_page_text.strip():
                continue

            start_offset = cursor + (2 if page_texts else 0)
            blocks, current_heading, para_idx, page_assembled = parse_structured_paragraphs(
                raw_page_text,
                page_number=page_idx,
                initial_heading=current_heading,
                start_paragraph_index=para_idx,
                start_char_offset=start_offset,
            )
            if not page_assembled:
                continue

            projected_len = start_offset + len(page_assembled)
            if projected_len > max_chars:
                raise ExtractionError(
                    EXTRACTION_CHAR_LIMIT_EXCEEDED,
                    f"Extracted PDF text exceeds maximum limit of {max_chars} characters.",
                    details={"max_chars": max_chars, "char_count": projected_len},
                )

            all_blocks.extend(blocks)
            page_texts.append(page_assembled)
            cursor = projected_len

        full_text = "\n\n".join(page_texts)
        non_ws_count = sum(1 for ch in full_text if not ch.isspace())

        if page_count > 0 and (non_ws_count == 0 or (has_images and non_ws_count < 10)):
            raise ExtractionError(
                EXTRACTION_SCANNED_PDF,
                "PDF appears to be scanned or image-only with no extractable text.",
                details={"page_count": page_count, "has_images": has_images},
            )

        return ExtractionResult(
            detected_mime=MIME_PDF,
            text=full_text,
            blocks=all_blocks,
            page_count=page_count,
            char_count=len(full_text),
            metadata={
                "filename": filename,
                "page_count": page_count,
                "block_count": len(all_blocks),
            },
        )
