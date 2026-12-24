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
        unreadable_pages: list[int] = []
        image_only_pages: list[int] = []
        failed_pages: list[int] = []
        extraction_warnings: list[str] = []
        extracted_page_count = 0
        current_heading: str | None = None
        para_idx = 0
        cursor = 0

        for page_idx, page in enumerate(reader.pages, start=1):
            page_has_images = _page_has_images(page)
            try:
                raw_page_text = page.extract_text() or ""
            except Exception as exc:  # noqa: BLE001 - isolate corrupt page extraction
                unreadable_pages.append(page_idx)
                failed_pages.append(page_idx)
                extraction_warnings.append(
                    f"Page {page_idx} failed text extraction ({type(exc).__name__})."
                )
                continue

            if not raw_page_text.strip():
                unreadable_pages.append(page_idx)
                if page_has_images:
                    image_only_pages.append(page_idx)
                    extraction_warnings.append(
                        f"Page {page_idx} appears to be image-only or scanned with no extractable text."
                    )
                else:
                    extraction_warnings.append(
                        f"Page {page_idx} contains no extractable text (blank or unreadable page)."
                    )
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
                unreadable_pages.append(page_idx)
                if page_has_images:
                    image_only_pages.append(page_idx)
                    extraction_warnings.append(
                        f"Page {page_idx} appears to be image-only or scanned with no extractable text."
                    )
                else:
                    extraction_warnings.append(
                        f"Page {page_idx} produced no extractable text blocks."
                    )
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
            extracted_page_count += 1
            cursor = projected_len

        full_text = "\n\n".join(page_texts)
        non_ws_count = sum(1 for ch in full_text if not ch.isspace())

        if page_count > 0 and (extracted_page_count == 0 or non_ws_count == 0):
            if failed_pages and len(failed_pages) == page_count:
                raise ExtractionError(
                    EXTRACTION_CORRUPT_FILE,
                    f"Failed to extract text from all {page_count} PDF page(s).",
                    details={
                        "page_count": page_count,
                        "failed_pages": failed_pages,
                        "unreadable_pages": unreadable_pages,
                    },
                )
            raise ExtractionError(
                EXTRACTION_SCANNED_PDF,
                "PDF appears to be scanned or image-only with no extractable text.",
                details={
                    "page_count": page_count,
                    "has_images": bool(image_only_pages),
                    "image_only_pages": image_only_pages,
                    "unreadable_pages": unreadable_pages,
                },
            )

        # Compute exact 1-indexed inclusive line offsets within full_text
        if all_blocks:
            adjusted_blocks: list[ExtractedBlock] = []
            for block in all_blocks:
                line_start = full_text.count("\n", 0, block.char_start) + 1
                line_end = line_start + block.text.count("\n")
                adjusted_blocks.append(
                    block.model_copy(
                        update={"line_start": line_start, "line_end": line_end}
                    )
                )
            all_blocks = adjusted_blocks

        completeness = "partial" if unreadable_pages else "complete"

        return ExtractionResult(
            detected_mime=MIME_PDF,
            text=full_text,
            blocks=all_blocks,
            page_count=page_count,
            char_count=len(full_text),
            metadata={
                "filename": filename,
                "page_count": page_count,
                "extracted_page_count": extracted_page_count,
                "block_count": len(all_blocks),
                "unreadable_pages": list(unreadable_pages),
                "image_only_pages": list(image_only_pages),
                "extractor_engine": "pypdf",
            },
            extraction_completeness=completeness,
            extracted_page_count=extracted_page_count,
            unreadable_pages=unreadable_pages,
            image_only_pages=image_only_pages,
            extraction_warnings=extraction_warnings,
            extractor_engine="pypdf",
        )
