"""Optional Docling PDF extractor adapter gated behind DOCLING_ENABLED."""

from __future__ import annotations

import os
import tempfile
from typing import Any

from app.extraction.protocols import (
    EXTRACTION_CHAR_LIMIT_EXCEEDED,
    EXTRACTION_CORRUPT_FILE,
    EXTRACTION_PAGE_LIMIT_EXCEEDED,
    EXTRACTION_UNAVAILABLE,
    MIME_PDF,
    ExtractionError,
    ExtractionResult,
)
from app.extraction.text_md import parse_structured_paragraphs

DOCLING_ENABLED: bool = False


class DoclingPdfExtractor:
    """Opt-in PDF extractor backed by Docling with lazy imports."""

    supported_mimes: frozenset[str] = frozenset({MIME_PDF})

    def __init__(self, *, enabled: bool | None = None) -> None:
        self._enabled = enabled

    def is_enabled(self) -> bool:
        """Return whether Docling extraction is explicitly enabled."""
        if self._enabled is not None:
            return self._enabled
        return DOCLING_ENABLED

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
        if not self.is_enabled():
            raise ExtractionError(
                EXTRACTION_UNAVAILABLE,
                "Docling PDF extraction is disabled (DOCLING_ENABLED=False).",
                retryable=False,
            )

        try:
            from docling.document_converter import DocumentConverter  # type: ignore[import-not-found]
        except ImportError as exc:
            raise ExtractionError(
                EXTRACTION_UNAVAILABLE,
                "Docling library is not installed in this environment.",
                retryable=False,
            ) from exc

        tmp_path: str | None = None
        try:
            with tempfile.NamedTemporaryFile(suffix=".pdf", delete=False) as tmp:
                tmp.write(data)
                tmp_path = tmp.name

            converter = DocumentConverter()
            conversion: Any = converter.convert(tmp_path)
            doc = getattr(conversion, "document", None)
            if doc is None:
                raise ExtractionError(
                    EXTRACTION_CORRUPT_FILE,
                    "Docling returned no document object for PDF input.",
                )

            pages = getattr(doc, "pages", None)
            page_count = len(pages) if pages is not None else None
            if page_count is not None and page_count > max_pdf_pages:
                raise ExtractionError(
                    EXTRACTION_PAGE_LIMIT_EXCEEDED,
                    f"PDF exceeds maximum allowed page count ({page_count} > {max_pdf_pages}).",
                    details={"page_count": page_count, "max_pdf_pages": max_pdf_pages},
                )

            markdown_text = doc.export_to_markdown() or ""
        except ExtractionError:
            raise
        except Exception as exc:
            raise ExtractionError(
                EXTRACTION_CORRUPT_FILE,
                f"Docling failed to extract PDF content ({type(exc).__name__}).",
            ) from exc
        finally:
            if tmp_path and os.path.exists(tmp_path):
                try:
                    os.unlink(tmp_path)
                except OSError:
                    pass

        if len(markdown_text) > max_chars:
            raise ExtractionError(
                EXTRACTION_CHAR_LIMIT_EXCEEDED,
                f"Extracted PDF text exceeds maximum limit of {max_chars} characters.",
                details={"max_chars": max_chars, "char_count": len(markdown_text)},
            )

        blocks, _, _, assembled = parse_structured_paragraphs(
            markdown_text,
            preserve_lossless=True,
        )
        return ExtractionResult(
            detected_mime=MIME_PDF,
            text=assembled,
            blocks=blocks,
            page_count=page_count,
            char_count=len(assembled),
            metadata={
                "filename": filename,
                "page_count": page_count,
                "block_count": len(blocks),
                "extractor_engine": "docling",
            },
            extraction_completeness="complete",
            extracted_page_count=page_count,
            extractor_engine="docling",
        )


__all__ = ["DOCLING_ENABLED", "DoclingPdfExtractor"]
