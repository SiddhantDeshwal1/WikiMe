"""Magic-byte MIME detection and Open-Closed ExtractorFactory."""

from __future__ import annotations

import io
import zipfile
from collections.abc import Callable
from pathlib import Path

from app.extraction.code_text import (
    CODE_STRUCTURED_MIMES,
    SUPPORTED_CODE_EXTENSIONS,
    SUPPORTED_EXTENSIONLESS_FILENAMES,
    CodeStructuredTextExtractor,
)
from app.extraction.docx import DocxExtractor, validate_docx_zip_archive
from app.extraction.pdf import PdfExtractor
from app.extraction.protocols import (
    EXTRACTION_INVALID_ENCODING,
    EXTRACTION_UNSUPPORTED_TYPE,
    MIME_CODE,
    MIME_DOCX,
    MIME_MARKDOWN,
    MIME_PDF,
    MIME_PLAIN,
    DocumentExtractor,
    ExtractionError,
)
from app.extraction.text_md import TextMarkdownExtractor, is_valid_text_bytes

_PDF_MAGIC = b"%PDF-"
_ZIP_LOCAL_MAGIC = b"PK\x03\x04"
_ZIP_EMPTY_MAGIC = b"PK\x05\x06"
_ZIP_SPANNED_MAGIC = b"PK\x07\x08"
_BINARY_MAGICS = (
    b"\x89PNG\r\n\x1a\n",
    b"\xff\xd8\xff",
    b"GIF8",
    b"\x7fELF",
    b"MZ",
    b"\x1f\x8b",
    b"BZh",
    b"7z\xbc\xaf\x27\x1c",
    b"Rar!",
)


class ExtractorFactory:
    """Factory selecting document extractor strategies via verified magic bytes/MIME."""

    def __init__(self) -> None:
        self._registry: dict[str, Callable[[], DocumentExtractor]] = {}
        self.register(MIME_PDF, PdfExtractor)
        self.register(MIME_DOCX, DocxExtractor)
        self.register(MIME_MARKDOWN, TextMarkdownExtractor)
        self.register(MIME_PLAIN, TextMarkdownExtractor)
        self.register(MIME_CODE, CodeStructuredTextExtractor)
        for code_mime in CODE_STRUCTURED_MIMES:
            self.register(code_mime, CodeStructuredTextExtractor)

    def register(self, mime: str, factory: Callable[[], DocumentExtractor]) -> None:
        """Register an extractor factory for a canonical MIME type."""
        self._registry[mime.lower().strip()] = factory

    @staticmethod
    def detect_mime(
        data: bytes,
        *,
        filename: str = "",
        declared_mime: str | None = None,
    ) -> str:
        """Verify true MIME type from magic bytes and container inspection."""
        if not isinstance(data, (bytes, bytearray)):
            raise ExtractionError(
                EXTRACTION_UNSUPPORTED_TYPE,
                "Input payload must be bytes.",
            )
        raw = bytes(data)

        # 1. PDF magic signature (standard header within first 1024 bytes)
        head = raw[:1024].lstrip()
        if head.startswith(_PDF_MAGIC):
            return MIME_PDF

        # 2. ZIP signature -> verify DOCX structure (never trust .docx extension blindly)
        if raw.startswith((_ZIP_LOCAL_MAGIC, _ZIP_EMPTY_MAGIC, _ZIP_SPANNED_MAGIC)):
            # Validate ZIP container safety + presence of word/document.xml
            try:
                with zipfile.ZipFile(io.BytesIO(raw), mode="r") as zf:
                    names = set(zf.namelist())
            except (zipfile.BadZipFile, OSError) as exc:
                raise ExtractionError(
                    EXTRACTION_UNSUPPORTED_TYPE,
                    "Uploaded ZIP-like file is not a valid DOCX archive.",
                ) from exc

            if "word/document.xml" not in names:
                raise ExtractionError(
                    EXTRACTION_UNSUPPORTED_TYPE,
                    "ZIP archives without word/document.xml are not supported.",
                )
            validate_docx_zip_archive(raw)
            return MIME_DOCX

        # 3. Reject known binary signatures disguised as text/code
        if raw.startswith(_BINARY_MAGICS):
            raise ExtractionError(
                EXTRACTION_UNSUPPORTED_TYPE,
                "Binary file format is not supported.",
            )

        # 4. Strict UTF-8 text/Markdown/code verification
        if not is_valid_text_bytes(raw):
            raise ExtractionError(
                EXTRACTION_INVALID_ENCODING,
                "File content is neither a supported binary format (PDF/DOCX) nor valid UTF-8 text.",
            )

        basename = Path((filename or "").replace("\\", "/").strip()).name
        normalized_declared = (declared_mime or "").lower().split(";")[0].strip()

        if basename:
            if basename in SUPPORTED_EXTENSIONLESS_FILENAMES:
                return MIME_CODE
            ext = Path(basename).suffix.lower()
            if ext in {".md", ".markdown"}:
                return MIME_MARKDOWN
            if ext == ".txt":
                return MIME_PLAIN
            if ext in SUPPORTED_CODE_EXTENSIONS:
                return MIME_CODE
            raise ExtractionError(
                EXTRACTION_UNSUPPORTED_TYPE,
                f"Unsupported file format for '{basename}'.",
            )

        if normalized_declared == MIME_MARKDOWN:
            return MIME_MARKDOWN
        if normalized_declared in CODE_STRUCTURED_MIMES:
            return normalized_declared
        return MIME_PLAIN

    def create(self, detected_mime: str) -> DocumentExtractor:
        """Instantiate an extractor strategy for a verified MIME type."""
        normalized = detected_mime.lower().strip()
        factory = self._registry.get(normalized)
        if factory is None:
            raise ExtractionError(
                EXTRACTION_UNSUPPORTED_TYPE,
                f"No document extractor registered for MIME type '{detected_mime}'.",
            )
        return factory()
