"""Lossless bounded v2 chunker with section-scoped overlap and structural metadata.

Implements Phase 3 Stage 3.2 tasks:
- P03.S2.T1: Whole-note preservation when ``source_text <= hard_max_tokens``;
  otherwise pack structural units toward ``target_tokens`` (400) without ever
  exceeding ``hard_max_tokens`` (600) including exact source separators, and
  split oversized blocks losslessly on sentence/line/word/code-point/token
  boundaries.
- P03.S2.T2: Add bounded source-boundary overlap (``<= overlap_tokens``, 50)
  strictly within matching ``heading_path`` sections, mark overlap spans with
  ``is_overlap=True`` for deterministic deduplication, and retain table header
  and fenced-code language metadata separately in ``structural_metadata``
  without mutating ``exact_text``.
"""

from __future__ import annotations

import re
from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any

from pydantic import BaseModel, ConfigDict, Field, model_validator

from app.chunking.tokenizer import LosslessCodePointSplitter, PinnedLosslessTokenizer
from app.extraction.lossless_parser import LosslessBlock, LosslessParsedDocument

_SENTENCE_SPLIT_RE = re.compile(r"(?<=[.!?।。])\s+")
_WORD_SPAN_RE = re.compile(r"\S+\s*|\s+")
_LIST_MARKER_RE = re.compile(r"^[ \t]*(?:[-*+]|\d{1,9}[.)])[ \t]+")


class ChunkSourceSpan(BaseModel):
    """Exact source span reference contributing to a :class:`V2Chunk`."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    block_id: str = Field(min_length=1)
    block_type: str = Field(min_length=1)
    heading_path: list[str] = Field(default_factory=list)
    start: int = Field(ge=0)
    end: int = Field(gt=0)
    text: str = Field(min_length=1)
    is_overlap: bool = False

    @model_validator(mode="after")
    def _validate_span(self) -> ChunkSourceSpan:
        if self.start >= self.end:
            raise ValueError("ChunkSourceSpan requires start < end.")
        if (self.end - self.start) != len(self.text):
            raise ValueError(
                "ChunkSourceSpan (end - start) must equal len(text) in Unicode code points."
            )
        return self


class V2Chunk(BaseModel):
    """Lossless bounded chunk slice with exact source provenance and metadata."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    chunk_index: int = Field(ge=0)
    exact_text: str = Field(min_length=1)
    exact_token_count: int = Field(ge=0)
    overlap_token_count: int = Field(ge=0)
    heading_path: list[str] = Field(default_factory=list)
    parent_block_id: str | None = None
    source_spans: list[ChunkSourceSpan] = Field(default_factory=list)
    structural_metadata: dict[str, Any] = Field(default_factory=dict)
    is_whole_note: bool = False


class V2ChunkingResult(BaseModel):
    """Complete deterministic v2 chunking output for a parsed document."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    source_text: str
    source_sha256: str = Field(pattern=r"^[0-9a-f]{64}$")
    target_tokens: int = Field(gt=0)
    hard_max_tokens: int = Field(gt=0)
    overlap_tokens: int = Field(ge=0)
    chunks: tuple[V2Chunk, ...] = ()


@dataclass(frozen=True, slots=True)
class _AtomicUnit:
    block: LosslessBlock
    start: int
    end: int
    text: str

    @property
    def heading_path(self) -> list[str]:
        return self.block.heading_path

    @property
    def block_type(self) -> str:
        return self.block.block_type

    def to_source_span(self, *, is_overlap: bool = False) -> ChunkSourceSpan:
        return ChunkSourceSpan(
            block_id=self.block.block_id,
            block_type=self.block.block_type,
            heading_path=list(self.block.heading_path),
            start=self.start,
            end=self.end,
            text=self.text,
            is_overlap=is_overlap,
        )


def _read_setting(settings_obj: Any, lower_name: str, upper_name: str, default: int) -> int:
    if isinstance(settings_obj, Mapping):
        if lower_name in settings_obj:
            return int(settings_obj[lower_name])
        if upper_name in settings_obj:
            return int(settings_obj[upper_name])
        return default
    if hasattr(settings_obj, lower_name):
        return int(getattr(settings_obj, lower_name))
    if hasattr(settings_obj, upper_name):
        return int(getattr(settings_obj, upper_name))
    return default


def _sentence_relative_spans(text: str) -> list[tuple[int, int]]:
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


def _line_relative_spans(text: str) -> list[tuple[int, int]]:
    spans: list[tuple[int, int]] = []
    cursor = 0
    for line in text.splitlines(keepends=True):
        end = cursor + len(line)
        spans.append((cursor, end))
        cursor = end
    return spans


def _list_item_relative_spans(text: str) -> list[tuple[int, int]]:
    line_spans = _line_relative_spans(text)
    if len(line_spans) <= 1:
        return line_spans
    items: list[tuple[int, int]] = []
    cur_start, cur_end = line_spans[0]
    for line_start, line_end in line_spans[1:]:
        if _LIST_MARKER_RE.match(text[line_start:line_end]):
            items.append((cur_start, cur_end))
            cur_start, cur_end = line_start, line_end
        else:
            cur_end = line_end
    items.append((cur_start, cur_end))
    return items


def _word_relative_spans(text: str) -> list[tuple[int, int]]:
    spans = [(m.start(), m.end()) for m in _WORD_SPAN_RE.finditer(text) if m.end() > m.start()]
    return spans or [(0, len(text))]


def _build_structural_metadata(blocks: list[LosslessBlock]) -> dict[str, Any]:
    """Collect deduplicated table-header and code-language metadata for a chunk."""
    seen_tables: set[str] = set()
    seen_codes: set[str] = set()
    table_headers: list[dict[str, Any]] = []
    code_languages: list[dict[str, Any]] = []

    for block in blocks:
        if block.block_type == "table" and block.block_id not in seen_tables:
            seen_tables.add(block.block_id)
            table_headers.append(
                {
                    "block_id": block.block_id,
                    "header_lines": list(block.metadata.get("header_lines", [])),
                    "delimiter_line": block.metadata.get("delimiter_line", ""),
                    "columns": list(block.metadata.get("columns", [])),
                }
            )
        elif block.block_type == "code" and block.block_id not in seen_codes:
            seen_codes.add(block.block_id)
            code_languages.append(
                {
                    "block_id": block.block_id,
                    "language": block.metadata.get("language"),
                }
            )

    metadata: dict[str, Any] = {}
    if table_headers:
        metadata["table_headers"] = table_headers
    if code_languages:
        metadata["code_languages"] = code_languages

    sibling_headings: list[str] = []
    inline_subheaders: list[str] = []
    has_links = False
    has_struck = False
    has_empty_slots = False
    for block in blocks:
        for h in block.metadata.get("preceding_empty_sibling_headings") or ():
            if isinstance(h, str) and h.strip() and h.strip() not in sibling_headings:
                sibling_headings.append(h.strip())
        single_sib = block.metadata.get("preceding_empty_sibling_heading")
        if isinstance(single_sib, str) and single_sib.strip() and single_sib.strip() not in sibling_headings:
            sibling_headings.append(single_sib.strip())
        inline_hdr = block.metadata.get("inline_subheader_title")
        if isinstance(inline_hdr, str) and inline_hdr.strip() and inline_hdr.strip() not in inline_subheaders:
            inline_subheaders.append(inline_hdr.strip())
        if block.metadata.get("links"):
            has_links = True
        if block.metadata.get("strikethrough_spans") or block.metadata.get("has_struck_through_items"):
            has_struck = True
        if block.metadata.get("empty_slot_markers"):
            has_empty_slots = True

    if sibling_headings:
        metadata["preceding_empty_sibling_headings"] = sibling_headings
    if inline_subheaders:
        metadata["inline_subheaders"] = inline_subheaders
    if has_links:
        metadata["has_links"] = True
    if has_struck:
        metadata["has_strikethrough"] = True
    if has_empty_slots:
        metadata["has_empty_list_slots"] = True
    return metadata


class V2BoundedChunker:
    """Lossless token-bounded chunker operating on :class:`LosslessParsedDocument`."""

    def __init__(
        self,
        target_tokens: int = 400,
        hard_max_tokens: int = 600,
        overlap_tokens: int = 50,
        tokenizer: PinnedLosslessTokenizer | None = None,
    ) -> None:
        if target_tokens < 1:
            raise ValueError("target_tokens must be > 0.")
        if target_tokens > hard_max_tokens:
            raise ValueError("target_tokens must be <= hard_max_tokens.")
        if overlap_tokens < 0 or overlap_tokens >= target_tokens:
            raise ValueError("overlap_tokens must satisfy 0 <= overlap_tokens < target_tokens.")

        self.target_tokens = target_tokens
        self.hard_max_tokens = hard_max_tokens
        self.overlap_tokens = overlap_tokens
        self.tokenizer = tokenizer or PinnedLosslessTokenizer()
        self._codepoint_fallback = LosslessCodePointSplitter()

    @classmethod
    def from_settings(
        cls,
        settings: Any,
        *,
        tokenizer: PinnedLosslessTokenizer | None = None,
    ) -> V2BoundedChunker:
        """Construct a chunker from application settings or a mapping."""
        return cls(
            target_tokens=_read_setting(settings, "chunk_target_tokens", "CHUNK_TARGET_TOKENS", 400),
            hard_max_tokens=_read_setting(
                settings, "chunk_hard_max_tokens", "CHUNK_HARD_MAX_TOKENS", 600
            ),
            overlap_tokens=_read_setting(
                settings, "chunk_overlap_tokens", "CHUNK_OVERLAP_TOKENS", 50
            ),
            tokenizer=tokenizer,
        )

    def _split_unbreakable_span(
        self, text: str, base_offset: int
    ) -> list[tuple[int, int, str]]:
        """Split a span with no usable whitespace/line breaks strictly by tokens/code points."""
        budget = min(self.target_tokens, self.hard_max_tokens)
        raw_parts = self.tokenizer.split_text_lossless(text, budget)
        verified_parts: list[str] = []

        for part in raw_parts:
            if self.tokenizer.count_tokens(part) <= self.hard_max_tokens:
                verified_parts.append(part)
                continue
            # Defensive fallback if BPE re-encoding of a sub-slice ever exceeds hard_max_tokens.
            sub_budget = max(1, budget // 2)
            sub_parts = self._codepoint_fallback.split_text_lossless(part, sub_budget)
            for sub in sub_parts:
                if self.tokenizer.count_tokens(sub) <= self.hard_max_tokens:
                    verified_parts.append(sub)
                else:
                    verified_parts.extend(self._codepoint_fallback.split_text_lossless(sub, 1))

        result: list[tuple[int, int, str]] = []
        cursor = base_offset
        for part in verified_parts:
            if not part:
                continue
            end = cursor + len(part)
            result.append((cursor, end, part))
            cursor = end
        return result

    def _pack_relative_spans(
        self,
        text: str,
        rel_spans: list[tuple[int, int]],
        base_offset: int,
        oversized_splitter: Any,
    ) -> list[tuple[int, int, str]]:
        """Greedily pack contiguous relative spans toward ``target_tokens``."""
        packed: list[tuple[int, int, str]] = []
        cur_start: int | None = None
        cur_end: int | None = None

        for rel_start, rel_end in rel_spans:
            piece = text[rel_start:rel_end]
            if cur_start is None:
                if self.tokenizer.count_tokens(piece) <= self.hard_max_tokens:
                    cur_start, cur_end = rel_start, rel_end
                else:
                    packed.extend(oversized_splitter(piece, base_offset + rel_start))
                continue

            candidate = text[cur_start:rel_end]
            cand_tokens = self.tokenizer.count_tokens(candidate)
            if cand_tokens <= self.target_tokens:
                cur_end = rel_end
            else:
                packed.append(
                    (
                        base_offset + cur_start,
                        base_offset + cur_end,  # type: ignore[operator]
                        text[cur_start:cur_end],
                    )
                )
                if self.tokenizer.count_tokens(piece) <= self.hard_max_tokens:
                    cur_start, cur_end = rel_start, rel_end
                else:
                    cur_start, cur_end = None, None
                    packed.extend(oversized_splitter(piece, base_offset + rel_start))

        if cur_start is not None and cur_end is not None:
            packed.append(
                (base_offset + cur_start, base_offset + cur_end, text[cur_start:cur_end])
            )
        return packed

    def _split_line_span(self, text: str, base_offset: int) -> list[tuple[int, int, str]]:
        word_spans = _word_relative_spans(text)
        if len(word_spans) == 1:
            return self._split_unbreakable_span(text, base_offset)
        return self._pack_relative_spans(text, word_spans, base_offset, self._split_unbreakable_span)

    def _split_prose_span(self, text: str, base_offset: int) -> list[tuple[int, int, str]]:
        line_spans = _line_relative_spans(text)
        if len(line_spans) == 1:
            return self._split_line_span(text, base_offset)
        return self._pack_relative_spans(text, line_spans, base_offset, self._split_line_span)

    def _split_block_into_units(
        self, block: LosslessBlock, source_text: str
    ) -> list[_AtomicUnit]:
        if self.tokenizer.count_tokens(block.text) <= self.hard_max_tokens:
            return [
                _AtomicUnit(
                    block=block,
                    start=block.start,
                    end=block.end,
                    text=block.text,
                )
            ]

        if block.block_type in ("table", "code"):
            slices = self._pack_relative_spans(
                block.text,
                _line_relative_spans(block.text),
                block.start,
                self._split_line_span,
            )
        elif block.block_type == "list":
            slices = self._pack_relative_spans(
                block.text,
                _list_item_relative_spans(block.text),
                block.start,
                self._split_prose_span,
            )
        else:
            slices = self._pack_relative_spans(
                block.text,
                _sentence_relative_spans(block.text),
                block.start,
                self._split_prose_span,
            )

        units: list[_AtomicUnit] = []
        for start, end, text in slices:
            if source_text[start:end] != text:  # pragma: no cover - defensive invariant
                raise ValueError(
                    f"Split slice mismatch for block {block.block_id!r}: [{start}:{end}]"
                )
            units.append(_AtomicUnit(block=block, start=start, end=end, text=text))
        return units

    def _trailing_overlap_spans(
        self,
        prev_primary: list[_AtomicUnit],
        curr_primary: list[_AtomicUnit],
        source_text: str,
    ) -> tuple[list[ChunkSourceSpan], int]:
        """Select up to ``overlap_tokens`` from ``prev_primary`` sharing ``heading_path``."""
        if self.overlap_tokens <= 0 or not prev_primary:
            return [], 0

        curr_first = curr_primary[0]
        curr_end = curr_primary[-1].end
        curr_heading = tuple(curr_first.heading_path)

        selected_units: list[_AtomicUnit] = []
        prev_end = prev_primary[-1].end

        for cand in reversed(prev_primary):
            if tuple(cand.heading_path) != curr_heading:
                break
            overlap_slice = source_text[cand.start : prev_end]
            if self.tokenizer.count_tokens(overlap_slice) > self.overlap_tokens:
                break
            candidate_exact = source_text[cand.start : curr_end]
            if self.tokenizer.count_tokens(candidate_exact) > self.hard_max_tokens:
                break
            selected_units.append(cand)

        if selected_units:
            selected_units.reverse()
            overlap_text = source_text[selected_units[0].start : selected_units[-1].end]
            return (
                [u.to_source_span(is_overlap=True) for u in selected_units],
                self.tokenizer.count_tokens(overlap_text),
            )

        # Whole trailing unit exceeded overlap_tokens; fall back to trailing sub-slice
        # of the last unit if its heading_path matches.
        last_u = prev_primary[-1]
        if tuple(last_u.heading_path) != curr_heading:
            return [], 0

        tail_span = self._trailing_sub_span(last_u, curr_end, source_text)
        if tail_span is None:
            return [], 0
        return [tail_span], self.tokenizer.count_tokens(tail_span.text)

    def _trailing_sub_span(
        self,
        unit: _AtomicUnit,
        curr_end: int,
        source_text: str,
    ) -> ChunkSourceSpan | None:
        text = unit.text
        n = len(text)
        if n <= 1:
            return None

        def _fits(rel_start: int) -> bool:
            if rel_start <= 0 or rel_start >= n:
                return False
            sub = text[rel_start:]
            if not sub.strip():
                return False
            if self.tokenizer.count_tokens(sub) > self.overlap_tokens:
                return False
            cand_exact = source_text[unit.start + rel_start : curr_end]
            return self.tokenizer.count_tokens(cand_exact) <= self.hard_max_tokens

        def _best_from_candidates(starts: list[int]) -> int | None:
            best: int | None = None
            for rel_start in reversed(starts):
                if _fits(rel_start):
                    best = rel_start
                elif best is not None:
                    break
            return best

        sentence_starts = [s for s, _ in _sentence_relative_spans(text)]
        best_start = _best_from_candidates(sentence_starts)

        if best_start is None:
            line_starts = [s for s, _ in _line_relative_spans(text)]
            best_start = _best_from_candidates(line_starts)

        if best_start is None:
            word_starts = [s for s, _ in _word_relative_spans(text)]
            best_start = _best_from_candidates(word_starts)

        if best_start is None:
            parts = self.tokenizer.split_text_lossless(text, self.overlap_tokens)
            if len(parts) > 1:
                cand_rel = n - len(parts[-1])
                if _fits(cand_rel):
                    best_start = cand_rel

        if best_start is None:
            return None

        abs_start = unit.start + best_start
        return ChunkSourceSpan(
            block_id=unit.block.block_id,
            block_type=unit.block.block_type,
            heading_path=list(unit.block.heading_path),
            start=abs_start,
            end=unit.end,
            text=source_text[abs_start : unit.end],
            is_overlap=True,
        )

    def chunk_document(self, document: LosslessParsedDocument) -> V2ChunkingResult:
        """Chunk a :class:`LosslessParsedDocument` losslessly within token bounds."""
        source_text = document.source_text
        if not document.blocks:
            return V2ChunkingResult(
                source_text=source_text,
                source_sha256=document.source_sha256,
                target_tokens=self.target_tokens,
                hard_max_tokens=self.hard_max_tokens,
                overlap_tokens=self.overlap_tokens,
                chunks=(),
            )

        total_tokens = self.tokenizer.count_tokens(source_text)
        if total_tokens <= self.hard_max_tokens:
            first_block = document.blocks[0]
            spans = [
                ChunkSourceSpan(
                    block_id=block.block_id,
                    block_type=block.block_type,
                    heading_path=list(block.heading_path),
                    start=block.start,
                    end=block.end,
                    text=block.text,
                    is_overlap=False,
                )
                for block in document.blocks
            ]
            struct_meta = _build_structural_metadata(list(document.blocks))
            all_paths: list[list[str]] = []
            seen_paths: set[tuple[str, ...]] = set()
            for blk in document.blocks:
                hp = [str(seg).strip() for seg in blk.heading_path if str(seg).strip()]
                if hp and tuple(hp) not in seen_paths:
                    seen_paths.add(tuple(hp))
                    all_paths.append(hp)
            if len(all_paths) > 1:
                struct_meta["all_heading_paths"] = all_paths
            primary_leaf = (
                first_block.heading_path[-1].strip().casefold()
                if first_block.heading_path
                else ""
            )
            if "preceding_empty_sibling_headings" in struct_meta and primary_leaf:
                dedup_sibs = [
                    h
                    for h in struct_meta["preceding_empty_sibling_headings"]
                    if h.strip().casefold() != primary_leaf
                ]
                if dedup_sibs:
                    struct_meta["preceding_empty_sibling_headings"] = dedup_sibs
                else:
                    struct_meta.pop("preceding_empty_sibling_headings", None)
            whole_chunk = V2Chunk(
                chunk_index=0,
                exact_text=source_text,
                exact_token_count=total_tokens,
                overlap_token_count=0,
                heading_path=list(first_block.heading_path),
                parent_block_id=first_block.parent_block_id,
                source_spans=spans,
                structural_metadata=struct_meta,
                is_whole_note=True,
            )
            return V2ChunkingResult(
                source_text=source_text,
                source_sha256=document.source_sha256,
                target_tokens=self.target_tokens,
                hard_max_tokens=self.hard_max_tokens,
                overlap_tokens=self.overlap_tokens,
                chunks=(whole_chunk,),
            )

        units: list[_AtomicUnit] = []
        for block in document.blocks:
            units.extend(self._split_block_into_units(block, source_text))

        primary_groups: list[list[_AtomicUnit]] = []
        current: list[_AtomicUnit] = []

        for unit in units:
            if not current:
                current.append(unit)
                continue

            same_section = tuple(unit.heading_path) == tuple(current[0].heading_path)
            if unit.block_type == "heading" or not same_section:
                primary_groups.append(current)
                current = [unit]
                continue

            candidate_text = source_text[current[0].start : unit.end]
            candidate_tokens = self.tokenizer.count_tokens(candidate_text)
            heading_only = all(u.block_type == "heading" for u in current)

            if candidate_tokens <= self.target_tokens or (
                heading_only and candidate_tokens <= self.hard_max_tokens
            ):
                current.append(unit)
            else:
                primary_groups.append(current)
                current = [unit]

        if current:
            primary_groups.append(current)

        chunks: list[V2Chunk] = []
        for idx, primary in enumerate(primary_groups):
            overlap_spans, overlap_tok_count = (
                self._trailing_overlap_spans(primary_groups[idx - 1], primary, source_text)
                if idx > 0
                else ([], 0)
            )
            primary_spans = [u.to_source_span(is_overlap=False) for u in primary]
            all_spans = overlap_spans + primary_spans

            chunk_start = all_spans[0].start
            chunk_end = all_spans[-1].end
            exact_text = source_text[chunk_start:chunk_end]
            exact_token_count = self.tokenizer.count_tokens(exact_text)

            # Collect unique blocks referenced by either overlap or primary spans
            # so table headers and code languages are preserved on continuations too.
            blocks_by_id = {u.block.block_id: u.block for u in primary}
            if idx > 0:
                for u in primary_groups[idx - 1]:
                    blocks_by_id.setdefault(u.block.block_id, u.block)
            referenced_blocks: list[LosslessBlock] = []
            seen_block_ids: set[str] = set()
            for span in all_spans:
                if span.block_id not in seen_block_ids and span.block_id in blocks_by_id:
                    seen_block_ids.add(span.block_id)
                    referenced_blocks.append(blocks_by_id[span.block_id])

            chunks.append(
                V2Chunk(
                    chunk_index=idx,
                    exact_text=exact_text,
                    exact_token_count=exact_token_count,
                    overlap_token_count=overlap_tok_count,
                    heading_path=list(primary[0].heading_path),
                    parent_block_id=primary[0].block.parent_block_id,
                    source_spans=all_spans,
                    structural_metadata=_build_structural_metadata(referenced_blocks),
                    is_whole_note=False,
                )
            )

        return V2ChunkingResult(
            source_text=source_text,
            source_sha256=document.source_sha256,
            target_tokens=self.target_tokens,
            hard_max_tokens=self.hard_max_tokens,
            overlap_tokens=self.overlap_tokens,
            chunks=tuple(chunks),
        )


__all__ = [
    "ChunkSourceSpan",
    "V2BoundedChunker",
    "V2Chunk",
    "V2ChunkingResult",
]
