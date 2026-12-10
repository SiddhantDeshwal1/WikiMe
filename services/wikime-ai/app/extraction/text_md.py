"""Strict UTF-8 / UTF-8-SIG extractor for plain text and Markdown files."""

from __future__ import annotations

import re

from app.extraction.protocols import (
    EXTRACTION_CHAR_LIMIT_EXCEEDED,
    EXTRACTION_INVALID_ENCODING,
    MIME_MARKDOWN,
    MIME_PLAIN,
    ExtractedBlock,
    ExtractionError,
    ExtractionResult,
)

_ATX_HEADING_RE = re.compile(r"^(#{1,6})\s+(.+?)\s*#*\s*$")
_SETEXT_UNDERLINE_RE = re.compile(r"^(=+|-+)\s*$")


def is_valid_text_bytes(data: bytes) -> bool:
    """Validate strict UTF-8/UTF-8-SIG text without NUL or binary control bytes."""
    if b"\x00" in data:
        return False
    try:
        decoded = data.decode("utf-8-sig")
    except UnicodeDecodeError:
        return False
    for ch in decoded:
        code = ord(ch)
        if code < 32 and ch not in ("\t", "\n", "\r", "\f", "\v"):
            return False
    return True


def parse_structured_paragraphs(
    text: str,
    *,
    page_number: int | None = None,
    initial_heading: str | None = None,
    start_paragraph_index: int = 0,
    start_char_offset: int = 0,
) -> tuple[list[ExtractedBlock], str | None, int, str]:
    """Split normalized text into heading-aware blocks with exact char offsets."""
    normalized = text.replace("\r\n", "\n").replace("\r", "\n")
    lines = normalized.split("\n")

    raw_items: list[tuple[str, bool, str | None]] = []
    current_para_lines: list[str] = []
    current_heading = initial_heading

    def _flush_paragraph() -> None:
        nonlocal current_para_lines
        joined = "\n".join(line.rstrip() for line in current_para_lines).strip()
        current_para_lines = []
        if joined:
            raw_items.append((joined, False, current_heading))

    idx = 0
    while idx < len(lines):
        line = lines[idx]
        stripped = line.strip()

        if not stripped:
            _flush_paragraph()
            idx += 1
            continue

        atx_match = _ATX_HEADING_RE.match(stripped)
        if atx_match:
            _flush_paragraph()
            heading_text = atx_match.group(2).strip()
            current_heading = heading_text
            raw_items.append((stripped, True, current_heading))
            idx += 1
            continue

        # Setext heading: non-empty line followed by === or ---
        if (
            not current_para_lines
            and idx + 1 < len(lines)
            and _SETEXT_UNDERLINE_RE.match(lines[idx + 1].strip())
            and not stripped.startswith(("-", "*", ">", "`"))
        ):
            _flush_paragraph()
            current_heading = stripped
            raw_items.append((stripped, True, current_heading))
            idx += 2
            continue

        current_para_lines.append(line)
        idx += 1

    _flush_paragraph()

    blocks: list[ExtractedBlock] = []
    assembled_parts: list[str] = []
    cursor = start_char_offset
    para_idx = start_paragraph_index

    for item_text, is_heading, section_heading in raw_items:
        if assembled_parts:
            cursor += 2  # "\n\n" separator
        char_start = cursor
        char_end = char_start + len(item_text)
        assembled_parts.append(item_text)
        blocks.append(
            ExtractedBlock(
                text=item_text,
                page_number=page_number,
                section_heading=section_heading,
                paragraph_index=para_idx,
                char_start=char_start,
                char_end=char_end,
                is_heading=is_heading,
            )
        )
        cursor = char_end
        para_idx += 1

    return blocks, current_heading, para_idx, "\n\n".join(assembled_parts)


class TextMarkdownExtractor:
    """Extractor for UTF-8 plain text and Markdown documents."""

    supported_mimes: frozenset[str] = frozenset({MIME_MARKDOWN, MIME_PLAIN})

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
                "Binary NUL bytes are not permitted in text or Markdown files.",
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

        blocks, _, _, assembled_text = parse_structured_paragraphs(decoded)
        char_count = len(assembled_text)
        if char_count > max_chars:
            raise ExtractionError(
                EXTRACTION_CHAR_LIMIT_EXCEEDED,
                f"Extracted text exceeds maximum limit of {max_chars} characters.",
                details={"max_chars": max_chars, "char_count": char_count},
            )

        mime = detected_mime or (
            MIME_MARKDOWN
            if filename.lower().endswith((".md", ".markdown"))
            else MIME_PLAIN
        )
        return ExtractionResult(
            detected_mime=mime,
            text=assembled_text,
            blocks=blocks,
            page_count=None,
            char_count=char_count,
            metadata={"filename": filename, "block_count": len(blocks)},
        )
