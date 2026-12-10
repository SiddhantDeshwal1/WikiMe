"""Offline token-aware document chunker respecting section, paragraph, and sentence boundaries."""

from __future__ import annotations

import hashlib
import os
import re
from collections.abc import Sequence
from dataclasses import dataclass
from typing import Protocol

from pydantic import BaseModel, Field

from app.extraction.protocols import ExtractedBlock, ExtractionResult
from app.extraction.text_md import parse_structured_paragraphs

_OFFLINE_TOKEN_RE = re.compile(r"\s*[^\s\w]|\s*[A-Za-z0-9_]+|\s+")
_SENTENCE_SPLIT_RE = re.compile(r"(?<=[.!?])\s+")


class TokenCounter(Protocol):
    """Protocol for deterministic offline token counting and splitting."""

    def count_tokens(self, text: str) -> int:
        ...

    def split_text_by_tokens(self, text: str, max_tokens: int) -> list[str]:
        ...


class OfflineRegexTokenizer:
    """Pure-Python deterministic BPE-like tokenizer with zero network dependencies."""

    def __init__(self, subword_chars: int = 4) -> None:
        self._subword_chars = max(2, subword_chars)

    def _tokenize_pieces(self, text: str) -> list[str]:
        if not text:
            return []
        pieces: list[str] = []
        for match in _OFFLINE_TOKEN_RE.finditer(text):
            tok = match.group(0)
            if len(tok) <= self._subword_chars + 2:
                pieces.append(tok)
            else:
                # Preserve leading whitespace on the first subword piece
                idx = 0
                while idx < len(tok):
                    pieces.append(tok[idx : idx + self._subword_chars])
                    idx += self._subword_chars
        return pieces

    def count_tokens(self, text: str) -> int:
        return len(self._tokenize_pieces(text))

    def split_text_by_tokens(self, text: str, max_tokens: int) -> list[str]:
        if max_tokens < 1:
            raise ValueError("max_tokens must be >= 1")
        pieces = self._tokenize_pieces(text)
        if not pieces:
            return []
        chunks: list[str] = []
        for start in range(0, len(pieces), max_tokens):
            chunk_str = "".join(pieces[start : start + max_tokens]).strip()
            if chunk_str:
                chunks.append(chunk_str)
        return chunks


class OfflineTiktokenOrFallback:
    """Uses locally cached tiktoken cl100k_base if present on disk; never fetches over network."""

    _CL100K_URL = "https://openaipublic.blob.core.windows.net/encodings/cl100k_base.tiktoken"

    def __init__(self, allow_cached_tiktoken: bool = True) -> None:
        self._fallback = OfflineRegexTokenizer()
        self._encoding = None
        if allow_cached_tiktoken and self._is_tiktoken_cached_locally():
            try:
                import tiktoken

                self._encoding = tiktoken.get_encoding("cl100k_base")
            except Exception:
                self._encoding = None

    @classmethod
    def _is_tiktoken_cached_locally(cls) -> bool:
        cache_key = hashlib.sha1(cls._CL100K_URL.encode("utf-8")).hexdigest()
        candidate_dirs = [
            os.environ.get("TIKTOKEN_CACHE_DIR", ""),
            os.environ.get("DATA_GYM_CACHE_DIR", ""),
            "/tmp/data-gym-cache",
        ]
        for directory in candidate_dirs:
            if directory and os.path.isfile(os.path.join(directory, cache_key)):
                return True
        return False

    def count_tokens(self, text: str) -> int:
        if not text:
            return 0
        if self._encoding is not None:
            return len(self._encoding.encode(text, disallowed_special=()))
        return self._fallback.count_tokens(text)

    def split_text_by_tokens(self, text: str, max_tokens: int) -> list[str]:
        if max_tokens < 1:
            raise ValueError("max_tokens must be >= 1")
        if not text:
            return []
        if self._encoding is not None:
            token_ids = self._encoding.encode(text, disallowed_special=())
            parts: list[str] = []
            for start in range(0, len(token_ids), max_tokens):
                decoded = self._encoding.decode(token_ids[start : start + max_tokens]).strip()
                if decoded:
                    parts.append(decoded)
            return parts
        return self._fallback.split_text_by_tokens(text, max_tokens)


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
    source_filename: str = ""


@dataclass(frozen=True)
class _AtomicUnit:
    text: str
    token_count: int
    page_number: int | None
    section_heading: str | None
    paragraph_index: int
    char_start: int
    char_end: int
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

    def _split_block_into_units(self, block: ExtractedBlock) -> list[_AtomicUnit]:
        text = block.text.strip()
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
                    is_heading=block.is_heading,
                )
            ]

        # Paragraph exceeds target_tokens: split along sentence boundaries first
        sentences = [s.strip() for s in _SENTENCE_SPLIT_RE.split(text) if s.strip()]
        units: list[_AtomicUnit] = []
        search_cursor = 0

        for sentence in sentences:
            rel_start = text.find(sentence, search_cursor)
            if rel_start == -1:
                rel_start = search_cursor
            rel_end = rel_start + len(sentence)
            search_cursor = rel_end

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
                        is_heading=block.is_heading,
                    )
                )
            else:
                # Single sentence exceeds target_tokens: split by token slices
                sub_parts = self._tokenizer.split_text_by_tokens(sentence, self._target_tokens)
                sub_cursor = 0
                for part in sub_parts:
                    p_rel = sentence.find(part, sub_cursor)
                    if p_rel == -1:
                        p_rel = sub_cursor
                    p_end = min(len(sentence), p_rel + len(part))
                    sub_cursor = p_end
                    units.append(
                        _AtomicUnit(
                            text=part,
                            token_count=self._tokenizer.count_tokens(part),
                            page_number=block.page_number,
                            section_heading=block.section_heading,
                            paragraph_index=block.paragraph_index,
                            char_start=block.char_start + rel_start + p_rel,
                            char_end=block.char_start + rel_start + p_end,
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
            for prev_u, cur_u in zip(unit_list, unit_list[1:]):
                sep = " " if prev_u.paragraph_index == cur_u.paragraph_index else "\n\n"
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
                    source_filename=source_filename,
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
                # Respect section boundary: flush without cross-section overlap bleed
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

    def chunk_extraction(
        self,
        extraction: ExtractionResult,
        *,
        source_filename: str = "",
    ) -> list[TextChunk]:
        """Chunk an ExtractionResult preserving its structural blocks and provenance."""
        resolved_name = source_filename or str(extraction.metadata.get("filename", ""))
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
