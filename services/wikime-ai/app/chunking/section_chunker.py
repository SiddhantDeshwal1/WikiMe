"""Boundary-preserving deterministic section chunker with exact identifier extraction.

Zero LLM calls. Never crosses leaf section boundaries. Prepends deterministic
context ``[Document: <title> | Section: <heading_display>]`` strictly inside
``retrieval_text`` while keeping the verbatim source slice inside ``exact_text``.
"""

from __future__ import annotations

import re
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from typing import Any, Literal

from app.chunking.tokenizer import PinnedLosslessTokenizer

IdentifierKind = Literal[
    "url",
    "email",
    "path",
    "jira_id",
    "version",
    "upper_code",
    "snake_case",
    "camel_case",
]

# Ordered from highest specificity to lowest so overlapping spans resolve deterministically.
_IDENTIFIER_PATTERNS: tuple[tuple[IdentifierKind, re.Pattern[str]], ...] = (
    ("url", re.compile(r"https?://[^\s<>\"'\]\}]+")),
    ("email", re.compile(r"\b[A-Za-z0-9._%+\-]+@[A-Za-z0-9.\-]+\.[A-Za-z]{2,}\b")),
    (
        "path",
        re.compile(
            r"(?<![A-Za-z0-9_:])(?:/[A-Za-z0-9._\-]+){2,}/?"
            r"|(?<![A-Za-z0-9_:])(?:[A-Za-z0-9._\-]+/)+[A-Za-z0-9._\-]+\.[A-Za-z0-9]{1,8}\b"
        ),
    ),
    ("jira_id", re.compile(r"\b[A-Z][A-Z0-9]{1,9}-\d+\b")),
    (
        "version",
        re.compile(r"\bv\d+\.\d+(?:\.\d+)?(?:-[0-9A-Za-z.\-]+)?\b|\b\d+\.\d+\.\d+(?:-[0-9A-Za-z.\-]+)?\b"),
    ),
    ("upper_code", re.compile(r"\b[A-Z][A-Z0-9]*(?:_[A-Z0-9]+)+\b|\b[A-Z]{2,}\d+[A-Z0-9]*\b")),
    ("snake_case", re.compile(r"\b[a-z][a-z0-9]*(?:_[a-z0-9]+)+\b")),
    (
        "camel_case",
        re.compile(r"\b[a-z][a-z0-9]*[A-Z][A-Za-z0-9]*\b|\b[A-Z][a-z]+[A-Z][A-Za-z0-9]*\b"),
    ),
)

_PARAGRAPH_BREAK_RE = re.compile(r"\n\s*\n")
_LINE_BREAK_RE = re.compile(r"\n")
_WHITESPACE_BREAK_RE = re.compile(r"[ \t]+")
_TRAILING_URL_PUNCT = ".,;:!?)"


@dataclass(frozen=True, slots=True)
class ExtractedIdentifier:
    """Exact identifier occurrence with character offsets inside its source string."""

    value: str
    kind: IdentifierKind
    char_start: int
    char_end: int


@dataclass(frozen=True, slots=True)
class SectionInput:
    """Canonical leaf section passed into :func:`chunk_sections`."""

    section_index: int
    heading_display: str
    text: str
    section_id: str | None = None
    char_start: int = 0
    line_start: int = 1
    line_end: int | None = None
    page_number: int | None = None


@dataclass(frozen=True, slots=True)
class SectionChunk:
    """Lossless child chunk constrained strictly to one leaf section."""

    chunk_index: int
    section_chunk_index: int
    section_index: int
    section_id: str | None
    heading_display: str
    document_title: str
    retrieval_prefix: str
    retrieval_text: str
    exact_text: str
    char_start: int
    char_end: int
    line_start: int
    line_end: int
    token_count: int
    identifiers: tuple[ExtractedIdentifier, ...]
    page_number: int | None = None


def _trim_url(raw: str) -> str:
    trimmed = raw
    while trimmed and trimmed[-1] in _TRAILING_URL_PUNCT:
        if trimmed[-1] == ")" and trimmed.count("(") >= trimmed.count(")"):
            break
        trimmed = trimmed[:-1]
    return trimmed


def extract_identifiers(text: str) -> list[ExtractedIdentifier]:
    """Extract deterministic exact identifiers with non-overlapping character offsets."""
    if not text:
        return []

    occupied: list[tuple[int, int]] = []
    results: list[ExtractedIdentifier] = []

    def _is_free(start: int, end: int) -> bool:
        for occ_start, occ_end in occupied:
            if start < occ_end and end > occ_start:
                return False
        return True

    for kind, pattern in _IDENTIFIER_PATTERNS:
        for match in pattern.finditer(text):
            start = match.start()
            value = match.group(0)
            if kind == "url":
                value = _trim_url(value)
                if not value:
                    continue
            end = start + len(value)
            if not _is_free(start, end):
                continue
            occupied.append((start, end))
            results.append(
                ExtractedIdentifier(
                    value=value,
                    kind=kind,
                    char_start=start,
                    char_end=end,
                )
            )

    results.sort(key=lambda item: (item.char_start, item.char_end))
    return results


def _normalize_section(section: SectionInput | Mapping[str, Any] | Any, fallback_idx: int) -> SectionInput:
    if isinstance(section, SectionInput):
        return section
    if isinstance(section, Mapping):
        text = section.get("exact_text")
        if text is None:
            text = section.get("text", "")
        return SectionInput(
            section_index=int(section.get("section_index", fallback_idx)),
            heading_display=str(section.get("heading_display") or section.get("heading") or "").strip(),
            text=str(text),
            section_id=(str(section["section_id"]) if section.get("section_id") is not None else None),
            char_start=int(section.get("char_start", 0)),
            line_start=int(section.get("line_start", 1) or 1),
            line_end=(int(section["line_end"]) if section.get("line_end") is not None else None),
            page_number=(int(section["page_number"]) if section.get("page_number") is not None else None),
        )
    text = getattr(section, "exact_text", None)
    if text is None:
        text = getattr(section, "text", "")
    sec_id = getattr(section, "section_id", None)
    line_end = getattr(section, "line_end", None)
    page_number = getattr(section, "page_number", None)
    return SectionInput(
        section_index=int(getattr(section, "section_index", fallback_idx)),
        heading_display=str(
            getattr(section, "heading_display", None)
            or getattr(section, "heading", None)
            or ""
        ).strip(),
        text=str(text),
        section_id=(str(sec_id) if sec_id is not None else None),
        char_start=int(getattr(section, "char_start", 0)),
        line_start=int(getattr(section, "line_start", 1) or 1),
        line_end=(int(line_end) if line_end is not None else None),
        page_number=(int(page_number) if page_number is not None else None),
    )


def _split_preserving_delimiters(text: str, pattern: re.Pattern[str]) -> list[str]:
    """Split text into contiguous pieces keeping delimiters attached to the preceding piece."""
    pieces: list[str] = []
    cursor = 0
    for match in pattern.finditer(text):
        end = match.end()
        if end > cursor:
            pieces.append(text[cursor:end])
            cursor = end
    if cursor < len(text):
        pieces.append(text[cursor:])
    return pieces


def _break_oversized_segment(
    segment: str,
    *,
    hard_max_tokens: int,
    tokenizer: PinnedLosslessTokenizer,
) -> list[str]:
    if tokenizer.count_tokens(segment) <= hard_max_tokens:
        return [segment]

    # Step 1: try line boundaries.
    lines = _split_preserving_delimiters(segment, _LINE_BREAK_RE)
    if len(lines) > 1:
        out: list[str] = []
        for line in lines:
            if tokenizer.count_tokens(line) <= hard_max_tokens:
                out.append(line)
            else:
                out.extend(
                    _break_line_segment(
                        line,
                        hard_max_tokens=hard_max_tokens,
                        tokenizer=tokenizer,
                    )
                )
        return out

    return _break_line_segment(segment, hard_max_tokens=hard_max_tokens, tokenizer=tokenizer)


def _break_line_segment(
    segment: str,
    *,
    hard_max_tokens: int,
    tokenizer: PinnedLosslessTokenizer,
) -> list[str]:
    words = _split_preserving_delimiters(segment, _WHITESPACE_BREAK_RE)
    if len(words) <= 1:
        return tokenizer.split_text_lossless(segment, hard_max_tokens)

    out: list[str] = []
    for word in words:
        if tokenizer.count_tokens(word) <= hard_max_tokens:
            out.append(word)
        else:
            out.extend(tokenizer.split_text_lossless(word, hard_max_tokens))
    return out


def _pack_units(
    units: list[str],
    *,
    target_tokens: int,
    hard_max_tokens: int,
    tokenizer: PinnedLosslessTokenizer,
) -> list[str]:
    chunks: list[str] = []
    buf: list[str] = []
    buf_tokens = 0

    for unit in units:
        if not unit:
            continue
        unit_tokens = tokenizer.count_tokens(unit)
        if not buf:
            buf.append(unit)
            buf_tokens = unit_tokens
            continue

        if buf_tokens >= target_tokens or buf_tokens + unit_tokens > hard_max_tokens:
            chunks.append("".join(buf))
            buf = [unit]
            buf_tokens = unit_tokens
        else:
            buf.append(unit)
            buf_tokens += unit_tokens

    if buf:
        chunks.append("".join(buf))
    return chunks


def _compute_line_span(slice_text: str, start_line: int) -> tuple[int, int]:
    if not slice_text:
        return start_line, start_line
    newline_count = slice_text.count("\n")
    if slice_text.endswith("\n") and newline_count > 0:
        line_end = start_line + newline_count - 1
    else:
        line_end = start_line + newline_count
    return start_line, max(start_line, line_end)


def _format_retrieval_prefix(document_title: str, heading_display: str) -> str:
    clean_title = " ".join((document_title or "").split())
    clean_heading = " ".join((heading_display or "").split())
    parts: list[str] = []
    if clean_title:
        parts.append(f"Document: {clean_title}")
    if clean_heading and clean_heading.casefold() != clean_title.casefold():
        parts.append(f"Section: {clean_heading}")
    elif not parts and clean_heading:
        parts.append(f"Section: {clean_heading}")
    if not parts:
        return ""
    return f"[{' | '.join(parts)}]"


def chunk_sections(
    sections: Sequence[SectionInput | Mapping[str, Any] | Any],
    *,
    document_title: str = "",
    target_tokens: int = 400,
    hard_max_tokens: int = 600,
    tokenizer: PinnedLosslessTokenizer | None = None,
) -> list[SectionChunk]:
    """Deterministically chunk leaf sections without ever crossing section boundaries.

    Guarantees for every non-empty section ``s`` that concatenating ``exact_text``
    across all emitted chunks belonging to ``s`` reproduces ``s.text`` verbatim.
    """
    if target_tokens < 1:
        raise ValueError("target_tokens must be >= 1")
    if hard_max_tokens < target_tokens:
        raise ValueError("hard_max_tokens must be >= target_tokens")

    tok = tokenizer if tokenizer is not None else PinnedLosslessTokenizer()
    emitted: list[SectionChunk] = []
    global_chunk_index = 0

    for fallback_idx, raw_section in enumerate(sections):
        sec = _normalize_section(raw_section, fallback_idx)
        if not sec.text or not sec.text.strip():
            continue

        paragraphs = _split_preserving_delimiters(sec.text, _PARAGRAPH_BREAK_RE)
        units: list[str] = []
        for para in paragraphs:
            units.extend(
                _break_oversized_segment(
                    para,
                    hard_max_tokens=hard_max_tokens,
                    tokenizer=tok,
                )
            )

        slices = _pack_units(
            units,
            target_tokens=target_tokens,
            hard_max_tokens=hard_max_tokens,
            tokenizer=tok,
        )

        prefix = _format_retrieval_prefix(document_title, sec.heading_display)
        cursor_local = 0
        cursor_line = sec.line_start

        for section_chunk_idx, exact_text in enumerate(slices):
            local_start = cursor_local
            local_end = local_start + len(exact_text)
            line_start, line_end = _compute_line_span(exact_text, cursor_line)

            retrieval_text = f"{prefix}\n{exact_text}" if prefix else exact_text
            identifiers = tuple(extract_identifiers(exact_text))
            emitted.append(
                SectionChunk(
                    chunk_index=global_chunk_index,
                    section_chunk_index=section_chunk_idx,
                    section_index=sec.section_index,
                    section_id=sec.section_id,
                    heading_display=sec.heading_display,
                    document_title=document_title,
                    retrieval_prefix=prefix,
                    retrieval_text=retrieval_text,
                    exact_text=exact_text,
                    char_start=sec.char_start + local_start,
                    char_end=sec.char_start + local_end,
                    line_start=line_start,
                    line_end=line_end,
                    token_count=tok.count_tokens(exact_text),
                    identifiers=identifiers,
                    page_number=sec.page_number,
                )
            )
            global_chunk_index += 1
            cursor_local = local_end
            cursor_line = sec.line_start + sec.text[:local_end].count("\n")

    return emitted


__all__ = [
    "ExtractedIdentifier",
    "IdentifierKind",
    "SectionChunk",
    "SectionInput",
    "chunk_sections",
    "extract_identifiers",
]
