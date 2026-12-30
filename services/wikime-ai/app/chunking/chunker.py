"""Offline token-aware document chunker respecting section, paragraph, and sentence boundaries."""

from __future__ import annotations

import itertools
import re
from collections.abc import Sequence
from dataclasses import dataclass
from typing import Protocol

from pydantic import BaseModel, Field

from app.chunking.tokenizer import LosslessCodePointSplitter, PinnedLosslessTokenizer
from app.extraction.code_text import (
    CODE_STRUCTURED_MIMES,
    build_code_blocks,
    split_lines_keepends,
)
from app.extraction.protocols import ExtractedBlock, ExtractionResult
from app.extraction.text_md import parse_structured_paragraphs

_SENTENCE_SPLIT_RE = re.compile(r"(?<=[.!?])\s+")


class TokenCounter(Protocol):
    """Protocol for deterministic offline token counting and splitting."""

    def count_tokens(self, text: str) -> int:
        ...

    def split_text_by_tokens(self, text: str, max_tokens: int) -> list[str]:
        ...


class OfflineRegexTokenizer:
    """Pure-Python deterministic lossless subword tokenizer with zero network dependencies."""

    def __init__(self, subword_chars: int = 4) -> None:
        self._subword_chars = max(2, subword_chars)
        self._splitter = LosslessCodePointSplitter()

    def count_tokens(self, text: str) -> int:
        if not text:
            return 0
        return len(self._splitter.split_text_lossless(text, self._subword_chars))

    def split_text_by_tokens(self, text: str, max_tokens: int) -> list[str]:
        if max_tokens < 1:
            raise ValueError("max_tokens must be >= 1")
        if not text:
            return []
        pieces = self._splitter.split_text_lossless(text, self._subword_chars)
        return [
            "".join(pieces[start : start + max_tokens])
            for start in range(0, len(pieces), max_tokens)
        ]


class OfflineTiktokenOrFallback:
    """Uses locally cached tiktoken cl100k_base if present on disk; never fetches over network."""

    def __init__(self, allow_cached_tiktoken: bool = True) -> None:
        self._tokenizer = PinnedLosslessTokenizer(allow_cached_tiktoken=allow_cached_tiktoken)

    def count_tokens(self, text: str) -> int:
        return self._tokenizer.count_tokens(text)

    def split_text_by_tokens(self, text: str, max_tokens: int) -> list[str]:
        return self._tokenizer.split_text_by_tokens(text, max_tokens)


class TextChunk(BaseModel):
    """Chunked memory segment with complete provenance metadata."""

    chunk_index: int = Field(..., ge=0)
    text: str
    token_count: int = Field(..., ge=0)
    page_number: int | None = None
    section_heading: str | None = None
    paragraph_start: int = Field(..., ge=0)
    paragraph_end: int = Field(..., ge=0)
    char_start: int = Field(..., ge=0)
    char_end: int = Field(..., ge=0)
    line_start: int | None = Field(default=None, ge=1)
    line_end: int | None = Field(default=None, ge=1)
    source_filename: str = ""
    retrieval_text: str | None = None


@dataclass(frozen=True)
class _AtomicUnit:
    text: str
    token_count: int
    page_number: int | None
    section_heading: str | None
    paragraph_index: int
    char_start: int
    char_end: int
    line_start: int | None = None
    line_end: int | None = None
    is_heading: bool = False


class TokenAwareChunker:
    """Splits extracted documents into ~400-token overlapping chunks respecting boundaries."""

    def __init__(
        self,
        *,
        target_tokens: int = 400,
        overlap_tokens: int = 50,
        tokenizer: TokenCounter | None = None,
    ) -> None:
        if target_tokens < 1:
            raise ValueError("target_tokens must be >= 1")
        if overlap_tokens < 0 or overlap_tokens >= target_tokens:
            raise ValueError("overlap_tokens must be >= 0 and < target_tokens")
        self._target_tokens = target_tokens
        self._overlap_tokens = overlap_tokens
        self._tokenizer: TokenCounter = tokenizer or OfflineTiktokenOrFallback()

    @staticmethod
    def _sentence_spans(text: str) -> list[tuple[int, int]]:
        """Return contiguous [start, end) sentence spans covering ``text``."""
        spans: list[tuple[int, int]] = []
        cursor = 0
        for match in _SENTENCE_SPLIT_RE.finditer(text):
            end = match.end()
            if end > cursor:
                spans.append((cursor, end))
                cursor = end
        if cursor < len(text):
            spans.append((cursor, len(text)))
        return spans

    def _split_block_into_units(self, block: ExtractedBlock) -> list[_AtomicUnit]:
        text = block.text
        if not text.strip():
            return []

        tok_count = self._tokenizer.count_tokens(text)
        if tok_count <= self._target_tokens:
            return [
                _AtomicUnit(
                    text=text,
                    token_count=tok_count,
                    page_number=block.page_number,
                    section_heading=block.section_heading,
                    paragraph_index=block.paragraph_index,
                    char_start=block.char_start,
                    char_end=block.char_end,
                    line_start=block.line_start,
                    line_end=block.line_end,
                    is_heading=block.is_heading,
                )
            ]

        # Paragraph exceeds target_tokens: split along exact sentence [start, end) spans first
        units: list[_AtomicUnit] = []
        for rel_start, rel_end in self._sentence_spans(text):
            sentence = text[rel_start:rel_end]
            s_tokens = self._tokenizer.count_tokens(sentence)
            if s_tokens <= self._target_tokens:
                units.append(
                    _AtomicUnit(
                        text=sentence,
                        token_count=s_tokens,
                        page_number=block.page_number,
                        section_heading=block.section_heading,
                        paragraph_index=block.paragraph_index,
                        char_start=block.char_start + rel_start,
                        char_end=block.char_start + rel_end,
                        line_start=block.line_start,
                        line_end=block.line_end,
                        is_heading=block.is_heading,
                    )
                )
            else:
                # Single sentence exceeds target_tokens: split into contiguous token slices
                sub_parts = self._tokenizer.split_text_by_tokens(sentence, self._target_tokens)
                if "".join(sub_parts) != sentence:
                    sub_parts = LosslessCodePointSplitter().split_text_lossless(
                        sentence, self._target_tokens
                    )
                sub_cursor = 0
                for part in sub_parts:
                    p_rel = sub_cursor
                    p_end = sub_cursor + len(part)
                    sub_cursor = p_end
                    exact_part = text[rel_start + p_rel : rel_start + p_end]
                    units.append(
                        _AtomicUnit(
                            text=exact_part,
                            token_count=self._tokenizer.count_tokens(exact_part),
                            page_number=block.page_number,
                            section_heading=block.section_heading,
                            paragraph_index=block.paragraph_index,
                            char_start=block.char_start + rel_start + p_rel,
                            char_end=block.char_start + rel_start + p_end,
                            line_start=block.line_start,
                            line_end=block.line_end,
                            is_heading=False,
                        )
                    )

        return units

    def _split_code_block_into_units(self, block: ExtractedBlock) -> list[_AtomicUnit]:
        """Split a code/structured-text block along line boundaries without stripping."""
        text = block.text
        if not text:
            return []

        tok_count = self._tokenizer.count_tokens(text)
        if tok_count <= self._target_tokens:
            return [
                _AtomicUnit(
                    text=text,
                    token_count=tok_count,
                    page_number=block.page_number,
                    section_heading=block.section_heading,
                    paragraph_index=block.paragraph_index,
                    char_start=block.char_start,
                    char_end=block.char_end,
                    line_start=block.line_start,
                    line_end=block.line_end,
                    is_heading=False,
                )
            ]

        units: list[_AtomicUnit] = []
        lines = split_lines_keepends(text)
        base_line = block.line_start if block.line_start is not None else 1
        rel_cursor = 0
        for line_offset, line in enumerate(lines):
            line_no = base_line + line_offset
            line_start_char = block.char_start + rel_cursor
            line_end_char = line_start_char + len(line)
            rel_cursor += len(line)

            l_tokens = self._tokenizer.count_tokens(line)
            if l_tokens <= self._target_tokens:
                units.append(
                    _AtomicUnit(
                        text=line,
                        token_count=l_tokens,
                        page_number=block.page_number,
                        section_heading=block.section_heading,
                        paragraph_index=block.paragraph_index,
                        char_start=line_start_char,
                        char_end=line_end_char,
                        line_start=line_no,
                        line_end=line_no,
                        is_heading=False,
                    )
                )
            else:
                sub_parts = self._tokenizer.split_text_by_tokens(line, self._target_tokens)
                if "".join(sub_parts) != line:
                    sub_parts = LosslessCodePointSplitter().split_text_lossless(
                        line, self._target_tokens
                    )
                sub_cursor = 0
                for part in sub_parts:
                    p_start = line_start_char + sub_cursor
                    p_end = p_start + len(part)
                    sub_cursor += len(part)
                    exact_part = line[p_start - line_start_char : p_end - line_start_char]
                    units.append(
                        _AtomicUnit(
                            text=exact_part,
                            token_count=self._tokenizer.count_tokens(exact_part),
                            page_number=block.page_number,
                            section_heading=block.section_heading,
                            paragraph_index=block.paragraph_index,
                            char_start=p_start,
                            char_end=p_end,
                            line_start=line_no,
                            line_end=line_no,
                            is_heading=False,
                        )
                    )
        return units

    def chunk_blocks(
        self,
        blocks: Sequence[ExtractedBlock],
        *,
        source_filename: str = "",
    ) -> list[TextChunk]:
        """Chunk ordered structural blocks into overlapping TextChunk objects."""
        if not blocks:
            return []

        units: list[_AtomicUnit] = []
        for block in blocks:
            units.extend(self._split_block_into_units(block))

        if not units:
            return []

        chunks: list[TextChunk] = []
        current_units: list[_AtomicUnit] = []
        current_tokens = 0
        current_section: str | None = units[0].section_heading

        def _join_units(unit_list: Sequence[_AtomicUnit]) -> str:
            if not unit_list:
                return ""
            parts: list[str] = [unit_list[0].text]
            for prev_u, cur_u in itertools.pairwise(unit_list):
                if (
                    prev_u.paragraph_index == cur_u.paragraph_index
                    and prev_u.char_end == cur_u.char_start
                ):
                    sep = ""
                elif prev_u.paragraph_index == cur_u.paragraph_index:
                    sep = " "
                else:
                    sep = "\n\n"
                parts.append(sep)
                parts.append(cur_u.text)
            return "".join(parts)

        def _flush_chunk() -> None:
            nonlocal current_units, current_tokens
            if not current_units:
                return
            joined = _join_units(current_units)
            token_count = self._tokenizer.count_tokens(joined)
            page_num = next((u.page_number for u in current_units if u.page_number is not None), None)
            retrieval_text = None
            if current_section and current_section.strip():
                clean_sec = current_section.strip()
                prefix_marker = f"[Section: {clean_sec}]"
                first_line = joined.lstrip().splitlines()[0] if joined.strip() else ""
                if clean_sec.casefold() not in first_line.casefold():
                    retrieval_text = f"{prefix_marker}\n{joined}"
            chunks.append(
                TextChunk(
                    chunk_index=len(chunks),
                    text=joined,
                    token_count=token_count,
                    page_number=page_num,
                    section_heading=current_section,
                    paragraph_start=min(u.paragraph_index for u in current_units),
                    paragraph_end=max(u.paragraph_index for u in current_units),
                    char_start=current_units[0].char_start,
                    char_end=current_units[-1].char_end,
                    line_start=min(
                        (u.line_start for u in current_units if u.line_start is not None),
                        default=None,
                    ),
                    line_end=max(
                        (u.line_end for u in current_units if u.line_end is not None),
                        default=None,
                    ),
                    source_filename=source_filename,
                    retrieval_text=retrieval_text,
                )
            )

        def _build_overlap_tail(previous_units: list[_AtomicUnit]) -> tuple[list[_AtomicUnit], int]:
            if self._overlap_tokens <= 0 or not previous_units:
                return [], 0
            tail: list[_AtomicUnit] = []
            for unit in reversed(previous_units):
                candidate = [unit, *tail]
                candidate_tokens = self._tokenizer.count_tokens(_join_units(candidate))
                if candidate_tokens > self._overlap_tokens:
                    break
                tail = candidate
            return tail, self._tokenizer.count_tokens(_join_units(tail)) if tail else 0

        for unit in units:
            section_changed = unit.section_heading != current_section
            if section_changed and current_units:
                # Skip emitting orphaned heading-only chunks when an empty heading
                # immediately precedes another heading with zero body content.
                if not all(u.is_heading for u in current_units):
                    _flush_chunk()
                current_units = []
                current_tokens = 0
                current_section = unit.section_heading
            elif not current_units:
                current_section = unit.section_heading

            if current_units:
                projected_tokens = self._tokenizer.count_tokens(_join_units([*current_units, unit]))
                if projected_tokens > self._target_tokens:
                    previous = list(current_units)
                    _flush_chunk()
                    overlap_units, overlap_tok = _build_overlap_tail(previous)
                    # Ensure adding the new unit stays <= target_tokens (drop overlap if needed)
                    if overlap_units:
                        with_overlap = self._tokenizer.count_tokens(
                            _join_units([*overlap_units, unit])
                        )
                        if with_overlap > self._target_tokens:
                            overlap_units = []
                            overlap_tok = 0
                    current_units = overlap_units
                    current_tokens = overlap_tok

            current_units.append(unit)
            current_tokens = self._tokenizer.count_tokens(_join_units(current_units))

        if current_units:
            _flush_chunk()

        return chunks

    def chunk_code_blocks(
        self,
        blocks: Sequence[ExtractedBlock],
        *,
        source_filename: str = "",
    ) -> list[TextChunk]:
        """Chunk code/structured-text blocks preserving exact whitespace and line ranges."""
        if not blocks:
            return []

        units: list[_AtomicUnit] = []
        for block in blocks:
            units.extend(self._split_code_block_into_units(block))

        if not units:
            return []

        chunks: list[TextChunk] = []
        current_units: list[_AtomicUnit] = []

        def _join_code_units(unit_list: Sequence[_AtomicUnit]) -> str:
            if not unit_list:
                return ""
            parts: list[str] = [unit_list[0].text]
            for prev_u, cur_u in itertools.pairwise(unit_list):
                if prev_u.char_end == cur_u.char_start:
                    parts.append(cur_u.text)
                else:
                    parts.append("\n")
                    parts.append(cur_u.text)
            return "".join(parts)

        def _flush_code_chunk() -> None:
            if not current_units:
                return
            joined = _join_code_units(current_units)
            token_count = self._tokenizer.count_tokens(joined)
            line_starts = [u.line_start for u in current_units if u.line_start is not None]
            line_ends = [u.line_end for u in current_units if u.line_end is not None]
            chunks.append(
                TextChunk(
                    chunk_index=len(chunks),
                    text=joined,
                    token_count=token_count,
                    page_number=None,
                    section_heading=None,
                    paragraph_start=min(u.paragraph_index for u in current_units),
                    paragraph_end=max(u.paragraph_index for u in current_units),
                    char_start=current_units[0].char_start,
                    char_end=current_units[-1].char_end,
                    line_start=min(line_starts) if line_starts else None,
                    line_end=max(line_ends) if line_ends else None,
                    source_filename=source_filename,
                )
            )

        def _build_code_overlap_tail(previous_units: list[_AtomicUnit]) -> list[_AtomicUnit]:
            if self._overlap_tokens <= 0 or not previous_units:
                return []
            tail: list[_AtomicUnit] = []
            for unit in reversed(previous_units):
                candidate = [unit, *tail]
                if self._tokenizer.count_tokens(_join_code_units(candidate)) > self._overlap_tokens:
                    break
                tail = candidate
            return tail

        for unit in units:
            if current_units:
                projected_tokens = self._tokenizer.count_tokens(
                    _join_code_units([*current_units, unit])
                )
                if projected_tokens > self._target_tokens:
                    previous = list(current_units)
                    _flush_code_chunk()
                    overlap_units = _build_code_overlap_tail(previous)
                    if overlap_units and (
                        self._tokenizer.count_tokens(_join_code_units([*overlap_units, unit]))
                        > self._target_tokens
                    ):
                        overlap_units = []
                    current_units = overlap_units
            current_units.append(unit)

        if current_units:
            _flush_code_chunk()

        return chunks

    def chunk_extraction(
        self,
        extraction: ExtractionResult,
        *,
        source_filename: str = "",
    ) -> list[TextChunk]:
        """Chunk an ExtractionResult preserving its structural blocks and provenance."""
        resolved_name = source_filename or str(extraction.metadata.get("filename", ""))
        is_code = bool(
            extraction.metadata.get("is_code")
            or extraction.detected_mime in CODE_STRUCTURED_MIMES
        )
        if is_code:
            if extraction.blocks:
                return self.chunk_code_blocks(extraction.blocks, source_filename=resolved_name)
            if not extraction.text.strip():
                return []
            return self.chunk_code_blocks(
                build_code_blocks(extraction.text),
                source_filename=resolved_name,
            )
        if extraction.blocks:
            return self.chunk_blocks(extraction.blocks, source_filename=resolved_name)
        if not extraction.text.strip():
            return []
        return self.chunk_text(extraction.text, source_filename=resolved_name)

    def chunk_text(
        self,
        text: str,
        *,
        source_filename: str = "",
        page_number: int | None = None,
    ) -> list[TextChunk]:
        """Convenience helper to parse raw text/Markdown into structured blocks and chunk."""
        if not text.strip():
            return []
        blocks, _, _, _ = parse_structured_paragraphs(text, page_number=page_number)
        return self.chunk_blocks(blocks, source_filename=source_filename)
