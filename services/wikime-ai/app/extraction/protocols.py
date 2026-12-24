"""Protocols, domain models, and error codes for document extraction."""

from __future__ import annotations

from typing import Any, Literal, Protocol

from pydantic import BaseModel, Field

EXTRACTION_PASSWORD_PROTECTED = "EXTRACTION_PASSWORD_PROTECTED"
EXTRACTION_PAGE_LIMIT_EXCEEDED = "EXTRACTION_PAGE_LIMIT_EXCEEDED"
EXTRACTION_SCANNED_PDF = "EXTRACTION_SCANNED_PDF"
EXTRACTION_CHAR_LIMIT_EXCEEDED = "EXTRACTION_CHAR_LIMIT_EXCEEDED"
EXTRACTION_UNSUPPORTED_TYPE = "EXTRACTION_UNSUPPORTED_TYPE"
EXTRACTION_INVALID_ENCODING = "EXTRACTION_INVALID_ENCODING"
EXTRACTION_CORRUPT_FILE = "EXTRACTION_CORRUPT_FILE"
EXTRACTION_ZIP_BOMB = "EXTRACTION_ZIP_BOMB"
EXTRACTION_TIMEOUT = "EXTRACTION_TIMEOUT"
EXTRACTION_MEMORY_LIMIT = "EXTRACTION_MEMORY_LIMIT"
EXTRACTION_UNAVAILABLE = "EXTRACTION_UNAVAILABLE"
EXTRACTION_FAILED = "EXTRACTION_FAILED"

MIME_PDF = "application/pdf"
MIME_DOCX = "application/vnd.openxmlformats-officedocument.wordprocessingml.document"
MIME_MARKDOWN = "text/markdown"
MIME_PLAIN = "text/plain"
MIME_CODE = "text/x-code"


class ExtractionError(Exception):
    """Structured domain error raised during document verification or extraction."""

    def __init__(
        self,
        code: str,
        message: str,
        *,
        retryable: bool = False,
        details: dict[str, Any] | None = None,
    ) -> None:
        super().__init__(message)
        self.code = code
        self.message = message
        self.retryable = retryable
        self.details = details or {}


class ExtractedBlock(BaseModel):
    """Normalized structural block preserving provenance offsets."""

    text: str
    page_number: int | None = None
    section_heading: str | None = None
    paragraph_index: int = Field(..., ge=0)
    char_start: int = Field(..., ge=0)
    char_end: int = Field(..., ge=0)
    line_start: int | None = Field(default=None, ge=1)
    line_end: int | None = Field(default=None, ge=1)
    is_heading: bool = False


class ExtractionResult(BaseModel):
    """Complete extracted output for a single uploaded file or text payload."""

    detected_mime: str
    text: str
    blocks: list[ExtractedBlock] = Field(default_factory=list)
    page_count: int | None = None
    char_count: int = Field(..., ge=0)
    metadata: dict[str, Any] = Field(default_factory=dict)
    extraction_completeness: Literal["complete", "partial", "failed"] = "complete"
    extracted_page_count: int | None = None
    unreadable_pages: list[int] = Field(default_factory=list)
    image_only_pages: list[int] = Field(default_factory=list)
    extraction_warnings: list[str] = Field(default_factory=list)
    extractor_engine: str = "unknown"


class DocumentExtractor(Protocol):
    """Strategy interface implemented by format-specific document extractors."""

    supported_mimes: frozenset[str]

    def extract(
        self,
        data: bytes,
        *,
        filename: str = "",
        detected_mime: str | None = None,
        max_chars: int = 200_000,
        max_pdf_pages: int = 100,
    ) -> ExtractionResult:
        ...


class ExtractionRunner(Protocol):
    """Interface for isolated document extraction execution."""

    def extract_bytes(
        self,
        data: bytes,
        *,
        filename: str = "",
        declared_mime: str | None = None,
        max_chars: int = 200_000,
        max_pdf_pages: int = 100,
    ) -> ExtractionResult:
        ...
