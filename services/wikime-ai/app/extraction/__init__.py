"""Document extraction strategies, factory, and subprocess runner."""

from app.extraction.docx import DocxExtractor, validate_docx_zip_archive
from app.extraction.factory import ExtractorFactory
from app.extraction.lossless_parser import (
    VALID_LOSSLESS_BLOCK_TYPES,
    LosslessBlock,
    LosslessBlockType,
    LosslessParsedDocument,
    parse_lossless_blocks,
)
from app.extraction.pdf import PdfExtractor
from app.extraction.protocols import (
    EXTRACTION_CHAR_LIMIT_EXCEEDED,
    EXTRACTION_CORRUPT_FILE,
    EXTRACTION_FAILED,
    EXTRACTION_INVALID_ENCODING,
    EXTRACTION_MEMORY_LIMIT,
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
    DocumentExtractor,
    ExtractedBlock,
    ExtractionError,
    ExtractionResult,
    ExtractionRunner,
)
from app.extraction.runner import (
    SubprocessExtractionRunner,
    enforce_submission_char_limit,
)
from app.extraction.text_md import TextMarkdownExtractor

__all__ = [
    "EXTRACTION_CHAR_LIMIT_EXCEEDED",
    "EXTRACTION_CORRUPT_FILE",
    "EXTRACTION_FAILED",
    "EXTRACTION_INVALID_ENCODING",
    "EXTRACTION_MEMORY_LIMIT",
    "EXTRACTION_PAGE_LIMIT_EXCEEDED",
    "EXTRACTION_PASSWORD_PROTECTED",
    "EXTRACTION_SCANNED_PDF",
    "EXTRACTION_TIMEOUT",
    "EXTRACTION_UNSUPPORTED_TYPE",
    "EXTRACTION_ZIP_BOMB",
    "MIME_DOCX",
    "MIME_MARKDOWN",
    "MIME_PDF",
    "MIME_PLAIN",
    "VALID_LOSSLESS_BLOCK_TYPES",
    "DocumentExtractor",
    "DocxExtractor",
    "ExtractedBlock",
    "ExtractionError",
    "ExtractionResult",
    "ExtractionRunner",
    "ExtractorFactory",
    "LosslessBlock",
    "LosslessBlockType",
    "LosslessParsedDocument",
    "PdfExtractor",
    "SubprocessExtractionRunner",
    "TextMarkdownExtractor",
    "enforce_submission_char_limit",
    "parse_lossless_blocks",
    "validate_docx_zip_archive",
]
