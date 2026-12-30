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

_ATX_HEADING_RE = re.compile(r"^[ \t]{0,3}(#{1,6})[ \t]+(.+?)(?:[ \t]+#+)?[ \t]*$")
_SETEXT_UNDERLINE_RE = re.compile(r"^(=+|-+)\s*$")
_FENCE_OPEN_RE = re.compile(r"^ {0,3}(`{3,}|~{3,})(.*)$")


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
    preserve_lossless: bool = False,
) -> tuple[list[ExtractedBlock], str | None, int, str]:
    """Split normalized text into heading-aware blocks with exact char and line offsets."""
    normalized = text if preserve_lossless else text.replace("\r\n", "\n").replace("\r", "\n")
    if preserve_lossless:
        lines_raw = normalized.splitlines(keepends=True)
        line_starts = []
        line_ends = []
        lines = []
        pos = 0
        for raw_ln in lines_raw:
            line_starts.append(pos)
            pos += len(raw_ln)
            content = raw_ln.rstrip("\r\n")
            line_ends.append(line_starts[-1] + len(content))
            lines.append(content)
        if not lines:
            lines = [""]
            line_starts = [0]
            line_ends = [0]
    else:
        lines = normalized.split("\n")
        line_starts = []
        line_ends = []
        pos = 0
        for ln in lines:
            line_starts.append(pos)
            pos += len(ln)
            line_ends.append(pos)
            pos += 1  # '\n'

    raw_items: list[tuple[str, bool, str | None, int, int]] = []
    current_para_lines: list[str] = []
    current_para_start_line: int | None = None
    current_heading = initial_heading

    def _flush_paragraph(end_line_idx: int) -> None:
        nonlocal current_para_lines, current_para_start_line
        joined = "\n".join(line.rstrip() for line in current_para_lines).strip()
        start_line = current_para_start_line
        current_para_lines = []
        current_para_start_line = None
        if joined and start_line is not None:
            raw_items.append((joined, False, current_heading, start_line, end_line_idx))

    idx = 0
    while idx < len(lines):
        line = lines[idx]
        stripped = line.strip()
        line_no = idx + 1

        fence_match = _FENCE_OPEN_RE.match(line)
        if fence_match:
            fence_seq = fence_match.group(1)
            fence_char = fence_seq[0]
            info_str = fence_match.group(2)
            # CommonMark: backtick info strings cannot contain backticks
            if fence_char != "`" or "`" not in info_str:
                _flush_paragraph(idx)
                fence_len = len(fence_seq)
                fence_start_line = line_no
                fence_lines = [line]
                idx += 1
                close_re = re.compile(rf"^ {{0,3}}{re.escape(fence_char)}{{{fence_len},}}\s*$")
                while idx < len(lines):
                    fence_lines.append(lines[idx])
                    if close_re.match(lines[idx]):
                        idx += 1
                        break
                    idx += 1
                fence_end_line = idx
                raw_items.append(
                    (
                        "\n".join(fence_lines),
                        False,
                        current_heading,
                        fence_start_line,
                        fence_end_line,
                    )
                )
                continue

        if not stripped:
            _flush_paragraph(idx)
            idx += 1
            continue

        atx_match = _ATX_HEADING_RE.match(line)
        if atx_match:
            _flush_paragraph(idx)
            heading_text = atx_match.group(2).strip()
            current_heading = heading_text
            raw_items.append((line.strip(), True, current_heading, line_no, line_no))
            idx += 1
            continue

        # Setext heading: non-empty line followed by === or ---
        if (
            not current_para_lines
            and idx + 1 < len(lines)
            and _SETEXT_UNDERLINE_RE.match(lines[idx + 1].strip())
            and not stripped.startswith(("-", "*", ">", "`"))
        ):
            _flush_paragraph(idx)
            current_heading = stripped
            raw_items.append((stripped, True, current_heading, line_no, line_no + 1))
            idx += 2
            continue

        if current_para_start_line is None:
            current_para_start_line = line_no
        current_para_lines.append(line)
        idx += 1

    _flush_paragraph(len(lines))

    blocks: list[ExtractedBlock] = []
    assembled_parts: list[str] = []
    cursor = start_char_offset
    para_idx = start_paragraph_index

    if preserve_lossless:
        for _item_text, is_heading, section_heading, line_start, line_end in raw_items:
            raw_start = line_starts[line_start - 1]
            raw_end = line_ends[line_end - 1]
            exact_slice = normalized[raw_start:raw_end]
            blocks.append(
                ExtractedBlock(
                    text=exact_slice,
                    page_number=page_number,
                    section_heading=section_heading,
                    paragraph_index=para_idx,
                    char_start=start_char_offset + raw_start,
                    char_end=start_char_offset + raw_end,
                    line_start=line_start,
                    line_end=line_end,
                    is_heading=is_heading,
                )
            )
            para_idx += 1
        return blocks, current_heading, para_idx, normalized

    for item_text, is_heading, section_heading, line_start, line_end in raw_items:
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
                line_start=line_start,
                line_end=line_end,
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

        blocks, _, _, assembled_text = parse_structured_paragraphs(
            decoded,
            preserve_lossless=True,
        )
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
            metadata={
                "filename": filename,
                "block_count": len(blocks),
                "preserve_whitespace": True,
            },
        )
