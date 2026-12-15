"""Whitespace- and line-preserving extractor for code and structured text files."""

from __future__ import annotations

import re
from pathlib import Path

from app.extraction.protocols import (
    EXTRACTION_CHAR_LIMIT_EXCEEDED,
    EXTRACTION_INVALID_ENCODING,
    MIME_CODE,
    ExtractedBlock,
    ExtractionError,
    ExtractionResult,
)

DEFAULT_MAX_LINES_PER_BLOCK = 50
DEFAULT_MAX_CHARS_PER_BLOCK = 4_000

_LINE_KEEPENDS_RE = re.compile(r"[^\r\n]*(?:\r\n|\r|\n|$)")

SUPPORTED_CODE_EXTENSIONS: frozenset[str] = frozenset(
    {
        ".py",
        ".js",
        ".jsx",
        ".ts",
        ".tsx",
        ".mjs",
        ".cjs",
        ".java",
        ".c",
        ".h",
        ".cpp",
        ".hpp",
        ".cs",
        ".go",
        ".rs",
        ".rb",
        ".php",
        ".swift",
        ".kt",
        ".kts",
        ".scala",
        ".sh",
        ".bash",
        ".zsh",
        ".sql",
        ".html",
        ".htm",
        ".css",
        ".scss",
        ".json",
        ".jsonl",
        ".yaml",
        ".yml",
        ".toml",
        ".ini",
        ".cfg",
        ".xml",
        ".csv",
        ".tsv",
        ".log",
        ".rst",
        ".mdx",
    }
)

SUPPORTED_EXTENSIONLESS_FILENAMES: frozenset[str] = frozenset(
    {
        "Dockerfile",
        "Makefile",
    }
)

LANGUAGE_BY_EXTENSION: dict[str, str] = {
    ".py": "python",
    ".js": "javascript",
    ".jsx": "jsx",
    ".ts": "typescript",
    ".tsx": "tsx",
    ".mjs": "javascript",
    ".cjs": "javascript",
    ".java": "java",
    ".c": "c",
    ".h": "c",
    ".cpp": "cpp",
    ".hpp": "cpp",
    ".cs": "csharp",
    ".go": "go",
    ".rs": "rust",
    ".rb": "ruby",
    ".php": "php",
    ".swift": "swift",
    ".kt": "kotlin",
    ".kts": "kotlin",
    ".scala": "scala",
    ".sh": "shell",
    ".bash": "bash",
    ".zsh": "zsh",
    ".sql": "sql",
    ".html": "html",
    ".htm": "html",
    ".css": "css",
    ".scss": "scss",
    ".json": "json",
    ".jsonl": "jsonl",
    ".yaml": "yaml",
    ".yml": "yaml",
    ".toml": "toml",
    ".ini": "ini",
    ".cfg": "ini",
    ".xml": "xml",
    ".csv": "csv",
    ".tsv": "tsv",
    ".log": "log",
    ".rst": "rst",
    ".mdx": "mdx",
}

LANGUAGE_BY_FILENAME: dict[str, str] = {
    "Dockerfile": "dockerfile",
    "Makefile": "makefile",
}

CANONICAL_MIME_BY_EXTENSION: dict[str, str] = {
    ".py": "text/x-python",
    ".js": "text/javascript",
    ".jsx": "text/jsx",
    ".ts": "text/typescript",
    ".tsx": "text/tsx",
    ".mjs": "text/javascript",
    ".cjs": "text/javascript",
    ".java": "text/x-java-source",
    ".c": "text/x-c",
    ".h": "text/x-c",
    ".cpp": "text/x-c++",
    ".hpp": "text/x-c++",
    ".cs": "text/x-csharp",
    ".go": "text/x-go",
    ".rs": "text/x-rust",
    ".rb": "text/x-ruby",
    ".php": "text/x-php",
    ".swift": "text/x-swift",
    ".kt": "text/x-kotlin",
    ".kts": "text/x-kotlin",
    ".scala": "text/x-scala",
    ".sh": "text/x-shellscript",
    ".bash": "text/x-shellscript",
    ".zsh": "text/x-shellscript",
    ".sql": "application/sql",
    ".html": "text/html",
    ".htm": "text/html",
    ".css": "text/css",
    ".scss": "text/x-scss",
    ".json": "application/json",
    ".jsonl": "application/x-ndjson",
    ".yaml": "application/yaml",
    ".yml": "application/yaml",
    ".toml": "application/toml",
    ".ini": "text/x-ini",
    ".cfg": "text/x-ini",
    ".xml": "application/xml",
    ".csv": "text/csv",
    ".tsv": "text/tab-separated-values",
    ".log": "text/x-log",
    ".rst": "text/x-rst",
    ".mdx": "text/mdx",
}

CODE_STRUCTURED_MIMES: frozenset[str] = frozenset(
    {
        MIME_CODE,
        *CANONICAL_MIME_BY_EXTENSION.values(),
        "application/javascript",
        "application/typescript",
        "text/yaml",
        "application/x-yaml",
        "text/x-toml",
        "text/xml",
        "text/x-sql",
        "application/jsonl",
        "text/x-dockerfile",
        "text/x-makefile",
    }
)


def split_lines_keepends(text: str) -> list[str]:
    """Split text strictly on \\r\\n, \\r, or \\n preserving exact line endings."""
    if not text:
        return []
    return [m.group(0) for m in _LINE_KEEPENDS_RE.finditer(text) if m.group(0)]


def resolve_code_source_metadata(filename: str) -> tuple[str, str, str]:
    """Return (source_extension, language, canonical_mime) for a code/structured-text filename."""
    basename = Path((filename or "").replace("\\", "/").strip()).name
    if basename in SUPPORTED_EXTENSIONLESS_FILENAMES:
        lang = LANGUAGE_BY_FILENAME[basename]
        mime = f"text/x-{lang}"
        return basename, lang, mime
    ext = Path(basename).suffix.lower()
    lang = LANGUAGE_BY_EXTENSION.get(ext, "text")
    canonical_mime = CANONICAL_MIME_BY_EXTENSION.get(ext, MIME_CODE)
    return ext, lang, canonical_mime


def build_code_blocks(
    decoded: str,
    *,
    max_lines_per_block: int = DEFAULT_MAX_LINES_PER_BLOCK,
    max_chars_per_block: int = DEFAULT_MAX_CHARS_PER_BLOCK,
) -> list[ExtractedBlock]:
    """Split decoded source text into bounded line-range blocks without stripping whitespace."""
    lines = split_lines_keepends(decoded)
    if not lines:
        return []

    blocks: list[ExtractedBlock] = []
    cur_lines: list[str] = []
    cur_chars = 0
    block_start_line = 1
    char_cursor = 0
    para_idx = 0

    def _flush(end_line: int) -> None:
        nonlocal cur_lines, cur_chars, char_cursor, para_idx
        if not cur_lines:
            return
        block_text = "".join(cur_lines)
        char_start = char_cursor
        char_end = char_start + len(block_text)
        blocks.append(
            ExtractedBlock(
                text=block_text,
                page_number=None,
                section_heading=None,
                paragraph_index=para_idx,
                char_start=char_start,
                char_end=char_end,
                line_start=block_start_line,
                line_end=end_line,
                is_heading=False,
            )
        )
        char_cursor = char_end
        para_idx += 1
        cur_lines = []
        cur_chars = 0

    for idx, line in enumerate(lines, start=1):
        would_exceed_lines = len(cur_lines) >= max_lines_per_block
        would_exceed_chars = cur_lines and (cur_chars + len(line) > max_chars_per_block)
        if would_exceed_lines or would_exceed_chars:
            _flush(idx - 1)
            block_start_line = idx
        cur_lines.append(line)
        cur_chars += len(line)

    _flush(len(lines))
    return blocks


class CodeStructuredTextExtractor:
    """Lossless extractor for source code, config, markup, and structured text formats."""

    supported_mimes: frozenset[str] = CODE_STRUCTURED_MIMES

    def __init__(
        self,
        *,
        max_lines_per_block: int = DEFAULT_MAX_LINES_PER_BLOCK,
        max_chars_per_block: int = DEFAULT_MAX_CHARS_PER_BLOCK,
    ) -> None:
        self._max_lines_per_block = max(1, int(max_lines_per_block))
        self._max_chars_per_block = max(1, int(max_chars_per_block))

    def extract(
        self,
        data: bytes,
        *,
        filename: str = "",
        detected_mime: str | None = None,
        max_chars: int = 200_000,
        max_pdf_pages: int = 100,
    ) -> ExtractionResult:
        del max_pdf_pages
        if b"\x00" in data:
            raise ExtractionError(
                EXTRACTION_INVALID_ENCODING,
                "Binary NUL bytes are not permitted in code or structured-text files.",
            )
        try:
            decoded = data.decode("utf-8-sig")
        except UnicodeDecodeError as exc:
            raise ExtractionError(
                EXTRACTION_INVALID_ENCODING,
                "File must be valid UTF-8 encoded text.",
            ) from exc

        for ch in decoded:
            code = ord(ch)
            if code < 32 and ch not in ("\t", "\n", "\r", "\f", "\v"):
                raise ExtractionError(
                    EXTRACTION_INVALID_ENCODING,
                    "File contains unsupported binary control characters.",
                )

        if len(decoded) > max_chars:
            raise ExtractionError(
                EXTRACTION_CHAR_LIMIT_EXCEEDED,
                f"Extracted text exceeds maximum limit of {max_chars} characters.",
                details={"max_chars": max_chars, "char_count": len(decoded)},
            )

        blocks = build_code_blocks(
            decoded,
            max_lines_per_block=self._max_lines_per_block,
            max_chars_per_block=self._max_chars_per_block,
        )
        source_ext, language, canonical_mime = resolve_code_source_metadata(filename)
        mime = detected_mime or MIME_CODE
        line_count = blocks[-1].line_end if blocks and blocks[-1].line_end is not None else 0

        return ExtractionResult(
            detected_mime=mime,
            text=decoded,
            blocks=blocks,
            page_count=None,
            char_count=len(decoded),
            metadata={
                "filename": filename,
                "block_count": len(blocks),
                "source_extension": source_ext,
                "language": language,
                "canonical_mime": canonical_mime,
                "is_code": True,
                "preserve_whitespace": True,
                "line_count": line_count,
            },
        )


__all__ = [
    "CANONICAL_MIME_BY_EXTENSION",
    "CODE_STRUCTURED_MIMES",
    "DEFAULT_MAX_CHARS_PER_BLOCK",
    "DEFAULT_MAX_LINES_PER_BLOCK",
    "LANGUAGE_BY_EXTENSION",
    "LANGUAGE_BY_FILENAME",
    "SUPPORTED_CODE_EXTENSIONS",
    "SUPPORTED_EXTENSIONLESS_FILENAMES",
    "CodeStructuredTextExtractor",
    "build_code_blocks",
    "resolve_code_source_metadata",
    "split_lines_keepends",
]
