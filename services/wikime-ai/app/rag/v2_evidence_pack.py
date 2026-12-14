"""Stage 9.1 (`P09.S1.T1`–`P09.S1.GATE`) source-preserving evidence pack builder.

Implements bounded, provenance-preserving context packing over reranked v2 chunks:
- `P09.S1.T1`: Fair-share subquestion + rerank-score anchor selection (up to 8 anchors)
  with active `KEEP_BOTH` / contrary-evidence retention so lower-ranked conflicting
  facts are not silently dropped.
- `P09.S1.T2`: Triggered neighbor & parent-block expansion (4 reserved slots out of 12)
  strictly within the same `(build_id, source_revision_id)`, never inheriting anchor
  `rerank_score` onto neighbors, and backfilling unused slots up to `12` passages.
- `P09.S1.T3`: Source-span overlap/containment deduplication on the same
  `source_revision_id`, per-source grouping ordered by `chunk_index ASC`, and
  immutable `E1..En` citation map (`MappingProxyType`).
- `P09.S1.T4`: Hard `10_000`-token budget enforcement including full prompt framing,
  escaped `<retrieved_evidence>` rendering, explicit `SUPERSEDED` / `HISTORICAL` /
  `ACTIVE` assertion warnings, and dated historical evidence annotations.
"""

from __future__ import annotations

import re
import uuid
from collections import defaultdict
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from datetime import date, datetime
from types import MappingProxyType
from typing import Any, Literal, Protocol, runtime_checkable

from app.chunking.chunker import OfflineTiktokenOrFallback, TokenCounter
from app.config import settings
from app.rag.prompts import escape_evidence_tags
from app.rag.v2_reranker import V2RerankedCandidate, V2RerankResult
from app.rag.v2_retriever import HistoricalAssertionCandidate

AssertionStatus = Literal["ACTIVE", "SUPERSEDED", "HISTORICAL", "EXCLUDED"]

_TERMINAL_PUNCTUATION_RE = re.compile(r'[.!?]["\'\u201d\u2019)\]]*\s*$')
_TRAILING_CONTINUATION_CHAR_RE = re.compile(r"[:,\-\u2013\u2014;(\[]\s*$")
_EXCEPTION_OR_DEFINITION_CUE_RE = re.compile(
    r"\b(?:except|unless|however|excluding|definition|see\s+above|see\s+below)\b|\bnote\s*:",
    flags=re.IGNORECASE,
)
_LEADING_EXCEPTION_CUE_RE = re.compile(
    r"^\s*(?:[-*>#]+\s*)?(?:except|unless|however|excluding|note\s*:|see\s+above)\b",
    flags=re.IGNORECASE,
)
_LEADING_PRONOUN_RE = re.compile(
    r"^\s*(?:[-*>#]+\s*)?(?:this|that|it|they|these|those|such)\b",
    flags=re.IGNORECASE,
)
_TABLE_PIPE_ROW_RE = re.compile(r"^\s*\|.*\|\s*$", flags=re.MULTILINE)
_TABLE_HEADER_SEPARATOR_RE = re.compile(
    r"^\s*\|(?:\s*:?-{2,}:?\s*\|)+\s*$",
    flags=re.MULTILINE,
)
_CODE_FENCE_END_RE = re.compile(r"```\s*$")

_CONFLICT_RESCUE_ACTIONS = frozenset({"KEEP_BOTH"})
_CONFLICT_RESCUE_TYPES = frozenset({"CONTRADICTORY", "TEMPORAL_CHANGE"})


@runtime_checkable
class V2EvidenceExpansionStore(Protocol):
    """Narrow repository protocol for same-revision neighbor, parent block, and conflict lookups."""

    async def fetch_neighbor_chunks(
        self,
        *,
        workspace_id: uuid.UUID | str,
        user_id: uuid.UUID | str,
        build_id: uuid.UUID | str,
        source_revision_id: uuid.UUID | str,
        target_indices: Sequence[int],
    ) -> list[dict[str, Any]]: ...

    async def fetch_parent_blocks_for_chunks(
        self,
        *,
        workspace_id: uuid.UUID | str,
        user_id: uuid.UUID | str,
        source_revision_id: uuid.UUID | str,
        block_ids: Sequence[uuid.UUID | str],
    ) -> list[dict[str, Any]]: ...

    async def fetch_chunk_assertions_and_conflicts(
        self,
        *,
        workspace_id: uuid.UUID | str,
        user_id: uuid.UUID | str,
        item_version_ids: Sequence[uuid.UUID | str],
        source_revision_ids: Sequence[uuid.UUID | str],
    ) -> list[dict[str, Any]]: ...


@dataclass(slots=True, frozen=True)
class AssertionAnnotation:
    """Assertion status and temporal metadata attached to a packed passage."""

    assertion_id: str
    assertion_text: str
    status: AssertionStatus | str
    effective_date: str | None = None
    superseded_by_assertion_id: str | None = None
    explicit_time: str | None = None


@dataclass(slots=True, frozen=True)
class ConflictAnnotation:
    """Unresolved or KEEP_BOTH conflict relationship metadata attached to a passage."""

    relationship_id: str
    relationship_type: str
    resolution_action: str | None = None
    explanation: str = ""
    counterpart_item_id: str | None = None
    counterpart_assertion_text: str | None = None
    counterpart_date: str | None = None


@dataclass(slots=True, frozen=True)
class PackedEvidencePassage:
    """Immutable packed evidence passage with citation ID, provenance, and annotations."""

    evidence_id: str
    chunk_id: str
    build_id: str | None
    item_id: str
    item_version_id: str
    source_revision_id: str | None
    chunk_index: int
    title: str
    filename: str | None
    source_url: str | None
    section_heading_path: list[str]
    source_spans: list[dict[str, Any]]
    exact_text: str
    contextual_prefix: str
    retrieval_text: str
    is_context_neighbor: bool
    rerank_score: float | None
    rrf_score: float | None
    parent_header_text: str | None
    covered_subquestions: list[str]
    assertion_annotations: list[AssertionAnnotation]
    conflict_annotations: list[ConflictAnnotation]
    is_historical: bool = False
    historical_date: str | None = None
    formatted_block: str = ""
    formatted_tokens: int = 0


@dataclass(slots=True, frozen=True)
class EvidencePack:
    """Final token-bounded evidence pack with immutable `E1..En` citation lookup."""

    passages: list[PackedEvidencePassage]
    evidence_map: Mapping[str, PackedEvidencePassage]
    historical_assertions: list[HistoricalAssertionCandidate] = field(default_factory=list)
    total_tokens: int = 0
    anchor_count: int = 0
    neighbor_count: int = 0
    conflict_kept_count: int = 0
    superseded_marked_count: int = 0
    deduplicated_overlap_count: int = 0

    def __post_init__(self) -> None:
        if not isinstance(self.evidence_map, MappingProxyType):
            object.__setattr__(
                self,
                "evidence_map",
                MappingProxyType(dict(self.evidence_map)),
            )

    def format_prompt_block(self) -> str:
        """Render all packed passages inside escaped `<retrieved_evidence>` tags."""
        if not self.passages:
            return "<retrieved_evidence>\n</retrieved_evidence>"
        joined = "\n\n".join(p.formatted_block for p in self.passages)
        return f"<retrieved_evidence>\n{joined}\n</retrieved_evidence>"


@dataclass(slots=True)
class _WorkingPassage:
    """Internal mutable representation while selecting, expanding, and trimming passages."""

    chunk_id: str
    build_id: str | None
    item_id: str
    item_version_id: str
    source_revision_id: str | None
    chunk_index: int
    title: str
    filename: str | None
    source_url: str | None
    section_heading_path: list[str]
    source_spans: list[dict[str, Any]]
    exact_text: str
    contextual_prefix: str
    retrieval_text: str
    parent_block_id: str | None
    is_context_neighbor: bool
    rerank_score: float | None
    rrf_score: float | None
    best_rank: int
    covered_subquestions: list[str] = field(default_factory=list)
    parent_header_text: str | None = None
    assertion_annotations: list[AssertionAnnotation] = field(default_factory=list)
    conflict_annotations: list[ConflictAnnotation] = field(default_factory=list)
    is_historical: bool = False
    historical_date: str | None = None
    candidate_ref: V2RerankedCandidate | None = None
    selection_priority: int = 0  # higher = more important to keep during trimming

    @property
    def canonical_identity(self) -> tuple[str, ...]:
        if self.build_id and self.source_revision_id:
            return (self.build_id, self.source_revision_id, str(self.chunk_index))
        return ("chunk", self.chunk_id)

    @property
    def has_keep_both_or_contrary_conflict(self) -> bool:
        for conflict in self.conflict_annotations:
            action = (conflict.resolution_action or "").upper()
            rel_type = (conflict.relationship_type or "").upper()
            if action in _CONFLICT_RESCUE_ACTIONS or rel_type in _CONFLICT_RESCUE_TYPES:
                return True
        return False


@dataclass(slots=True, frozen=True)
class _ExpansionNeed:
    neighbor_offsets: tuple[int, ...]
    needs_parent_block: bool
    table_header_missing: bool
    has_non_table_prev_trigger: bool


def _clean_id(value: Any) -> str | None:
    if value is None:
        return None
    text = str(value).strip()
    return text or None


def _format_date_str(value: Any) -> str | None:
    if value is None:
        return None
    if isinstance(value, datetime):
        return value.isoformat()
    if isinstance(value, date):
        return value.isoformat()
    text = str(value).strip()
    return text or None


def _row_matches_tenant(
    row: Mapping[str, Any],
    *,
    workspace_id: str,
    user_id: str,
) -> bool:
    row_ws = _clean_id(row.get("workspace_id"))
    if row_ws is not None and row_ws != workspace_id:
        return False
    row_uid = _clean_id(row.get("user_id"))
    return row_uid is None or row_uid == user_id


def _normalize_assertion_status(raw_status: Any, *, is_historical: bool = False) -> str:
    text = str(raw_status or "").strip().upper()
    if text in {"INCLUDED", "ACTIVE"}:
        return "HISTORICAL" if is_historical else "ACTIVE"
    if text == "SUPERSEDED":
        return "SUPERSEDED"
    if text == "HISTORICAL":
        return "HISTORICAL"
    if text == "EXCLUDED":
        return "EXCLUDED"
    return "HISTORICAL" if is_historical else "ACTIVE"


def _extract_span_intervals(source_spans: Sequence[Any]) -> list[tuple[int, int]]:
    """Extract and merge valid `[start, end)` intervals from `source_spans`."""
    raw: list[tuple[int, int]] = []
    for span in source_spans:
        if isinstance(span, Mapping):
            start_val = span.get("start", span.get("char_start"))
            end_val = span.get("end", span.get("char_end"))
        else:
            start_val = getattr(span, "start", getattr(span, "char_start", None))
            end_val = getattr(span, "end", getattr(span, "char_end", None))
        if start_val is None or end_val is None:
            continue
        try:
            start = int(start_val)
            end = int(end_val)
        except (TypeError, ValueError):
            continue
        if end > start >= 0:
            raw.append((start, end))

    if not raw:
        return []
    raw.sort()
    merged: list[tuple[int, int]] = [raw[0]]
    for start, end in raw[1:]:
        prev_start, prev_end = merged[-1]
        if start <= prev_end:
            merged[-1] = (prev_start, max(prev_end, end))
        else:
            merged.append((start, end))
    return merged


def _spans_overlap_exceeds_threshold(
    spans_a: Sequence[Any],
    spans_b: Sequence[Any],
    threshold: float,
) -> bool:
    """Return True if overlap/containment between two span sets reaches `threshold`."""
    intervals_a = _extract_span_intervals(spans_a)
    intervals_b = _extract_span_intervals(spans_b)
    if not intervals_a or not intervals_b:
        return False

    len_a = sum(e - s for s, e in intervals_a)
    len_b = sum(e - s for s, e in intervals_b)
    min_len = min(len_a, len_b)
    if min_len <= 0:
        return False

    overlap = 0
    i = 0
    j = 0
    while i < len(intervals_a) and j < len(intervals_b):
        s_a, e_a = intervals_a[i]
        s_b, e_b = intervals_b[j]
        lo = max(s_a, s_b)
        hi = min(e_a, e_b)
        if hi > lo:
            overlap += hi - lo
        if e_a <= e_b:
            i += 1
        else:
            j += 1

    return (overlap / min_len) >= threshold


def _sections_compatible(anchor_path: Sequence[str], neighbor_path: Sequence[str]) -> bool:
    """Allow same or parent/child section paths; block disjoint unrelated sections."""
    norm_a = [str(s).strip().lower() for s in anchor_path if str(s).strip()]
    norm_b = [str(s).strip().lower() for s in neighbor_path if str(s).strip()]
    if not norm_a or not norm_b:
        return True
    short_len = min(len(norm_a), len(norm_b))
    return norm_a[:short_len] == norm_b[:short_len]


def _detect_expansion_triggers(passage: _WorkingPassage) -> _ExpansionNeed:
    """Inspect an anchor passage for boundary, cue, table-header, and pronoun triggers."""
    text = (passage.exact_text or passage.retrieval_text or "").strip()
    offsets: list[int] = []
    needs_parent_block = False
    table_header_missing = False

    # 1. Table row without header / parent table block link
    has_table_span = any(
        isinstance(span, Mapping) and "table" in str(span.get("block_type", "")).lower()
        for span in passage.source_spans
    )
    has_table_parent = bool(
        passage.parent_block_id and "table" in passage.parent_block_id.lower()
    )
    has_pipe_rows = bool(text and _TABLE_PIPE_ROW_RE.search(text))
    has_table_separator = bool(text and _TABLE_HEADER_SEPARATOR_RE.search(text))

    is_table_without_header = (has_table_span or has_pipe_rows) and not has_table_separator
    if is_table_without_header or has_table_parent:
        table_header_missing = is_table_without_header
        if passage.parent_block_id:
            needs_parent_block = True
        if is_table_without_header:
            offsets.append(-1)

    # 2. Leading unresolved pronoun
    has_non_table_prev_trigger = False
    if text and _LEADING_PRONOUN_RE.search(text):
        offsets.append(-1)
        has_non_table_prev_trigger = True

    # 3. Explicit definition/exception cue
    if text:
        cue_matches = list(_EXCEPTION_OR_DEFINITION_CUE_RE.finditer(text))
        if cue_matches:
            if any("see above" in m.group(0).lower() for m in cue_matches):
                offsets.append(-1)
                has_non_table_prev_trigger = True
            if any("see below" in m.group(0).lower() for m in cue_matches):
                offsets.append(1)
            has_other_cue = any(
                "see above" not in m.group(0).lower()
                and "see below" not in m.group(0).lower()
                for m in cue_matches
            )
            if has_other_cue:
                if _LEADING_EXCEPTION_CUE_RE.search(text):
                    offsets.append(-1)
                    has_non_table_prev_trigger = True
                else:
                    offsets.append(1)
                    offsets.append(-1)
                    has_non_table_prev_trigger = True

    # 4. Continuation at boundary (skip terminal check on clean code fences or table rows)
    if (
        text
        and not has_pipe_rows
        and not _CODE_FENCE_END_RE.search(text)
        and (
            _TRAILING_CONTINUATION_CHAR_RE.search(text)
            or not _TERMINAL_PUNCTUATION_RE.search(text)
        )
    ):
        offsets.append(1)

    deduped_offsets = tuple(dict.fromkeys(offsets))
    if deduped_offsets and passage.parent_block_id:
        needs_parent_block = True

    return _ExpansionNeed(
        neighbor_offsets=deduped_offsets,
        needs_parent_block=needs_parent_block,
        table_header_missing=table_header_missing,
        has_non_table_prev_trigger=has_non_table_prev_trigger,
    )


def _format_passage_block(
    evidence_id: str,
    passage: _WorkingPassage,
    *,
    body_override: str | None = None,
) -> str:
    """Format a single `[Ek]` evidence block with escaped provenance and status warnings."""
    meta_parts = [f"title={escape_evidence_tags(passage.title or 'Untitled Memory')}"]
    if passage.filename:
        meta_parts.append(f"file={escape_evidence_tags(passage.filename)}")
    if passage.source_url:
        meta_parts.append(f"url={escape_evidence_tags(passage.source_url)}")
    if passage.section_heading_path:
        section_str = " > ".join(passage.section_heading_path)
        meta_parts.append(f"section={escape_evidence_tags(section_str)}")
    meta_parts.append(f"chunk_index={passage.chunk_index}")
    if passage.is_context_neighbor:
        meta_parts.append("role=context_neighbor")
    if passage.is_historical and passage.historical_date:
        meta_parts.append(f"historical_date={escape_evidence_tags(passage.historical_date)}")

    lines: list[str] = [f"[{evidence_id}] ({', '.join(meta_parts)})"]

    if passage.is_historical:
        date_suffix = (
            f" | date={escape_evidence_tags(passage.historical_date)}"
            if passage.historical_date
            else ""
        )
        lines.append(f"[HISTORICAL EVIDENCE{date_suffix}]")

    for ann in passage.assertion_annotations:
        status_upper = str(ann.status).upper()
        parts = [f"status={escape_evidence_tags(status_upper)}"]
        if ann.explicit_time:
            parts.append(f"time={escape_evidence_tags(ann.explicit_time)}")
        elif ann.effective_date:
            parts.append(f"date={escape_evidence_tags(ann.effective_date)}")
        if ann.superseded_by_assertion_id:
            parts.append(
                f"superseded_by={escape_evidence_tags(ann.superseded_by_assertion_id)}"
            )
        label = (
            "SUPERSEDED ASSERTION"
            if status_upper == "SUPERSEDED"
            else f"{status_upper} ASSERTION"
        )
        lines.append(
            f"[{label} | {' | '.join(parts)}] {escape_evidence_tags(ann.assertion_text)}"
        )

    for conflict in passage.conflict_annotations:
        action_label = escape_evidence_tags(conflict.resolution_action or "PENDING")
        rel_label = escape_evidence_tags(conflict.relationship_type)
        meta = [f"type={rel_label}", f"action={action_label}"]
        if conflict.counterpart_date:
            meta.append(f"counterpart_date={escape_evidence_tags(conflict.counterpart_date)}")
        if conflict.counterpart_item_id:
            meta.append(
                f"counterpart_item={escape_evidence_tags(conflict.counterpart_item_id)}"
            )
        detail = conflict.explanation.strip() or (conflict.counterpart_assertion_text or "").strip()
        suffix = f" {escape_evidence_tags(detail)}" if detail else ""
        lines.append(f"[CONFLICT | {' | '.join(meta)}]{suffix}")

    if passage.parent_header_text:
        lines.append(f"Parent Context: {escape_evidence_tags(passage.parent_header_text.strip())}")

    body_text = (
        body_override
        if body_override is not None
        else (passage.exact_text or passage.retrieval_text or "")
    ).strip()

    ctx_prefix = passage.contextual_prefix.strip()
    if ctx_prefix and ctx_prefix != body_text:
        lines.append(f"Context: {escape_evidence_tags(ctx_prefix)}")

    lines.append(escape_evidence_tags(body_text))
    return "\n".join(lines)


def _merge_subquestions(target: _WorkingPassage, incoming: Sequence[str]) -> None:
    existing = set(target.covered_subquestions)
    for sq in incoming:
        if sq and sq not in existing:
            existing.add(sq)
            target.covered_subquestions.append(sq)


def _span_matches_passage(row: Mapping[str, Any], passage: _WorkingPassage) -> bool:
    row_start = row.get("char_start")
    row_end = row.get("char_end")
    if row_start is None or row_end is None or not passage.source_spans:
        return True
    try:
        r_start = int(row_start)
        r_end = int(row_end)
    except (TypeError, ValueError):
        return True
    if r_end <= r_start:
        return True
    for s_start, s_end in _extract_span_intervals(passage.source_spans):
        if min(r_end, s_end) > max(r_start, s_start):
            return True
    return False


def _row_links_to_passage(row: Mapping[str, Any], passage: _WorkingPassage) -> bool:
    row_chunk_id = _clean_id(row.get("chunk_id"))
    if row_chunk_id is not None:
        return row_chunk_id == passage.chunk_id

    row_rev_id = _clean_id(row.get("source_revision_id"))
    row_ver_id = _clean_id(row.get("item_version_id"))
    rev_match = row_rev_id is not None and row_rev_id == passage.source_revision_id
    ver_match = row_ver_id is not None and row_ver_id == passage.item_version_id
    if not (rev_match or ver_match):
        return False
    return _span_matches_passage(row, passage)


def _parse_conflict_dict(raw: Mapping[str, Any]) -> ConflictAnnotation | None:
    rel_id = _clean_id(raw.get("relationship_id") or raw.get("id"))
    rel_type = _clean_id(raw.get("relationship_type"))
    if not rel_type and not rel_id:
        return None
    return ConflictAnnotation(
        relationship_id=rel_id or "",
        relationship_type=rel_type or "CONTRADICTORY",
        resolution_action=_clean_id(raw.get("resolution_action")),
        explanation=str(raw.get("explanation") or ""),
        counterpart_item_id=_clean_id(
            raw.get("counterpart_item_id") or raw.get("other_item_id")
        ),
        counterpart_assertion_text=_clean_id(
            raw.get("counterpart_assertion_text") or raw.get("other_assertion_text")
        ),
        counterpart_date=_format_date_str(
            raw.get("counterpart_date") or raw.get("counterpart_effective_date")
        ),
    )


def _attach_store_annotations(
    passages: Sequence[_WorkingPassage],
    rows: Sequence[Mapping[str, Any]],
    *,
    workspace_id: str,
    user_id: str,
) -> None:
    """Attach assertion statuses and conflict relationships onto matching working passages."""
    if not passages or not rows:
        return

    seen_assertions: dict[tuple[str, ...], set[str]] = defaultdict(set)
    seen_conflicts: dict[tuple[str, ...], set[tuple[str, str]]] = defaultdict(set)

    for row in rows:
        if not isinstance(row, Mapping):
            continue
        if not _row_matches_tenant(row, workspace_id=workspace_id, user_id=user_id):
            continue

        row_kind = str(row.get("row_type") or "").strip().lower()
        assertion_id = _clean_id(row.get("assertion_id") or (row.get("id") if row_kind != "conflict" and row_kind != "relationship" else None))
        assertion_text = str(row.get("assertion_text") or "").strip()

        nested_conflicts: list[ConflictAnnotation] = []
        for key in ("conflicts", "relationships"):
            raw_list = row.get(key)
            if isinstance(raw_list, Sequence) and not isinstance(raw_list, (str, bytes)):
                for item in raw_list:
                    if isinstance(item, Mapping):
                        parsed = _parse_conflict_dict(item)
                        if parsed is not None:
                            nested_conflicts.append(parsed)

        direct_conflict = (
            _parse_conflict_dict(row)
            if (row_kind in {"conflict", "relationship"} or row.get("relationship_type"))
            else None
        )
        if direct_conflict is not None:
            nested_conflicts.append(direct_conflict)

        for passage in passages:
            if not _row_links_to_passage(row, passage):
                continue
            p_key = passage.canonical_identity

            if assertion_id and assertion_text:
                is_hist = bool(row.get("is_historical", False))
                raw_status = (
                    row.get("status")
                    or row.get("inclusion_status")
                    or row.get("assertion_status")
                    or "ACTIVE"
                )
                norm_status = _normalize_assertion_status(raw_status, is_historical=is_hist)
                if assertion_id not in seen_assertions[p_key]:
                    seen_assertions[p_key].add(assertion_id)
                    eff_date = _format_date_str(
                        row.get("effective_date")
                        or row.get("effective_to")
                        or row.get("effective_from")
                        or row.get("decision_at")
                        or row.get("created_at")
                    )
                    explicit_time = _clean_id(row.get("explicit_time"))
                    passage.assertion_annotations.append(
                        AssertionAnnotation(
                            assertion_id=assertion_id,
                            assertion_text=assertion_text,
                            status=norm_status,
                            effective_date=eff_date,
                            superseded_by_assertion_id=_clean_id(
                                row.get("superseded_by_assertion_id")
                            ),
                            explicit_time=explicit_time,
                        )
                    )
                    if norm_status == "HISTORICAL":
                        passage.is_historical = True
                        if not passage.historical_date:
                            passage.historical_date = explicit_time or eff_date

            for conflict in nested_conflicts:
                c_key = (conflict.relationship_id, conflict.relationship_type)
                if c_key not in seen_conflicts[p_key]:
                    seen_conflicts[p_key].add(c_key)
                    passage.conflict_annotations.append(conflict)


def _attach_historical_candidates(
    passages: Sequence[_WorkingPassage],
    historical_assertions: Sequence[HistoricalAssertionCandidate],
) -> None:
    """Annotate passages that correspond to explicit `HistoricalAssertionCandidate` entries."""
    if not passages or not historical_assertions:
        return

    existing_ids: dict[tuple[str, ...], set[str]] = {
        p.canonical_identity: {a.assertion_id for a in p.assertion_annotations}
        for p in passages
    }

    for hist in historical_assertions:
        hist_date = hist.explicit_time or _format_date_str(
            hist.effective_to or hist.effective_from or hist.created_at
        )
        for passage in passages:
            matches_rev = bool(
                hist.source_revision_id
                and passage.source_revision_id
                and hist.source_revision_id == passage.source_revision_id
            )
            matches_ver = bool(
                hist.item_version_id and hist.item_version_id == passage.item_version_id
            )
            matches_item = bool(hist.item_id and hist.item_id == passage.item_id)
            if not (matches_rev or matches_ver or matches_item):
                continue

            passage.is_historical = True
            if hist_date and not passage.historical_date:
                passage.historical_date = hist_date

            p_key = passage.canonical_identity
            if hist.assertion_id not in existing_ids[p_key]:
                existing_ids[p_key].add(hist.assertion_id)
                norm_status = _normalize_assertion_status(
                    hist.assertion_status,
                    is_historical=hist.is_historical,
                )
                passage.assertion_annotations.append(
                    AssertionAnnotation(
                        assertion_id=hist.assertion_id,
                        assertion_text=hist.assertion_text,
                        status=norm_status,
                        effective_date=_format_date_str(
                            hist.effective_to or hist.effective_from or hist.created_at
                        ),
                        superseded_by_assertion_id=hist.superseded_by_assertion_id,
                        explicit_time=hist.explicit_time,
                    )
                )


def _candidate_to_working(cand: V2RerankedCandidate) -> _WorkingPassage:
    return _WorkingPassage(
        chunk_id=cand.chunk_id,
        build_id=cand.build_id,
        item_id=cand.item_id,
        item_version_id=cand.item_version_id,
        source_revision_id=cand.source_revision_id,
        chunk_index=cand.chunk_index,
        title=cand.title,
        filename=cand.filename,
        source_url=cand.source_url,
        section_heading_path=list(cand.section_heading_path),
        source_spans=[dict(s) for s in cand.source_spans],
        exact_text=cand.exact_text,
        contextual_prefix=cand.contextual_prefix,
        retrieval_text=cand.retrieval_text,
        parent_block_id=cand.parent_block_id,
        is_context_neighbor=False,
        rerank_score=cand.rerank_score,
        rrf_score=cand.rrf_score,
        best_rank=cand.best_rank,
        covered_subquestions=list(cand.covered_subquestions),
        candidate_ref=cand,
    )


def _neighbor_row_to_working(
    row: Mapping[str, Any],
    *,
    anchor: _WorkingPassage,
) -> _WorkingPassage | None:
    chunk_id = _clean_id(row.get("id") or row.get("chunk_id"))
    if not chunk_id:
        return None
    try:
        chunk_index = int(row["chunk_index"])
    except (KeyError, TypeError, ValueError):
        return None

    exact_text = str(row.get("exact_text") or "")
    contextual_prefix = str(row.get("contextual_prefix") or "")
    retrieval_text = str(row.get("retrieval_text") or "")
    if not retrieval_text and exact_text:
        retrieval_text = (
            f"{contextual_prefix}\n{exact_text}".strip() if contextual_prefix else exact_text
        )

    raw_headings = row.get("section_heading_path") or []
    section_heading_path = [str(h) for h in raw_headings if str(h).strip()]
    if not _sections_compatible(anchor.section_heading_path, section_heading_path):
        return None

    raw_spans = row.get("source_spans") or []
    source_spans = [dict(s) for s in raw_spans if isinstance(s, Mapping)]

    return _WorkingPassage(
        chunk_id=chunk_id,
        build_id=anchor.build_id,
        item_id=_clean_id(row.get("item_id")) or anchor.item_id,
        item_version_id=_clean_id(row.get("item_version_id")) or anchor.item_version_id,
        source_revision_id=anchor.source_revision_id,
        chunk_index=chunk_index,
        title=str(row.get("item_title") or row.get("title") or anchor.title or "Untitled Memory"),
        filename=_clean_id(row.get("source_filename") or row.get("filename")) or anchor.filename,
        source_url=_clean_id(row.get("canonical_url") or row.get("source_url"))
        or anchor.source_url,
        section_heading_path=section_heading_path,
        source_spans=source_spans,
        exact_text=exact_text,
        contextual_prefix=contextual_prefix,
        retrieval_text=retrieval_text,
        parent_block_id=_clean_id(row.get("parent_block_id")),
        is_context_neighbor=True,
        rerank_score=None,
        rrf_score=None,
        best_rank=anchor.best_rank,
        covered_subquestions=[],
    )


def _working_sort_key(passage: _WorkingPassage) -> tuple[float, float, int, tuple[str, ...]]:
    return (
        -(passage.rerank_score if passage.rerank_score is not None else -1.0),
        -(passage.rrf_score if passage.rrf_score is not None else -1.0),
        passage.best_rank,
        passage.canonical_identity,
    )


def _group_and_order_passages(passages: Sequence[_WorkingPassage]) -> list[_WorkingPassage]:
    """Group passages by `(item_id, source_revision_id)` and sort each group by `chunk_index ASC`."""
    if not passages:
        return []
    groups: dict[tuple[str, str], list[_WorkingPassage]] = defaultdict(list)
    for passage in passages:
        groups[(passage.item_id, passage.source_revision_id or "")].append(passage)

    def _group_rank_key(item: tuple[tuple[str, str], list[_WorkingPassage]]) -> tuple[float, float, str, str]:
        group_key, items = item
        best_rerank = max(
            (p.rerank_score for p in items if p.rerank_score is not None),
            default=-1.0,
        )
        best_rrf = max(
            (p.rrf_score for p in items if p.rrf_score is not None),
            default=-1.0,
        )
        return (-best_rerank, -best_rrf, group_key[0], group_key[1])

    ordered: list[_WorkingPassage] = []
    for _, items in sorted(groups.items(), key=_group_rank_key):
        items.sort(key=lambda p: (p.chunk_index, p.is_context_neighbor, p.chunk_id))
        ordered.extend(items)
    return ordered


class V2EvidencePackBuilder:
    """Builds a source-preserving, token-bounded Stage 9 `EvidencePack` from reranked chunks."""

    def __init__(
        self,
        *,
        expansion_store: V2EvidenceExpansionStore | None = None,
        tokenizer: TokenCounter | None = None,
        max_passages: int = settings.MAX_EVIDENCE_PASSAGES,
        initial_anchor_limit: int = 8,
        reserved_neighbor_slots: int = 4,
        max_tokens: int = settings.MAX_EVIDENCE_TOKENS,
        span_overlap_threshold: float = 0.70,
    ) -> None:
        if max_passages < 1:
            raise ValueError("max_passages must be >= 1")
        if initial_anchor_limit < 1:
            raise ValueError("initial_anchor_limit must be >= 1")
        if reserved_neighbor_slots < 0:
            raise ValueError("reserved_neighbor_slots must be >= 0")
        if max_tokens < 1:
            raise ValueError("max_tokens must be >= 1")
        if not 0.0 < span_overlap_threshold <= 1.0:
            raise ValueError("span_overlap_threshold must be in (0.0, 1.0]")

        self._expansion_store = expansion_store
        self._tokenizer: TokenCounter = tokenizer or OfflineTiktokenOrFallback()
        self._max_passages = int(max_passages)
        self._initial_anchor_limit = min(int(initial_anchor_limit), self._max_passages)
        self._reserved_neighbor_slots = min(int(reserved_neighbor_slots), self._max_passages)
        self._max_tokens = int(max_tokens)
        self._span_overlap_threshold = float(span_overlap_threshold)

    def _deduplicate_by_identity(
        self,
        candidates: Sequence[V2RerankedCandidate],
    ) -> list[_WorkingPassage]:
        by_id: dict[tuple[str, ...], _WorkingPassage] = {}
        ordered_candidates = sorted(
            candidates,
            key=lambda c: (
                -c.rerank_score,
                -c.raw_rerank_score,
                -c.rrf_score,
                c.best_rank,
                c.canonical_identity,
            ),
        )
        for cand in ordered_candidates:
            ident = cand.canonical_identity
            if ident in by_id:
                _merge_subquestions(by_id[ident], cand.covered_subquestions)
                continue
            by_id[ident] = _candidate_to_working(cand)
        return list(by_id.values())

    def _overlaps_any(
        self,
        candidate: _WorkingPassage,
        existing: Sequence[_WorkingPassage],
    ) -> _WorkingPassage | None:
        if not candidate.source_revision_id or not candidate.source_spans:
            return None
        for kept in existing:
            if kept.source_revision_id != candidate.source_revision_id:
                continue
            if _spans_overlap_exceeds_threshold(
                candidate.source_spans,
                kept.source_spans,
                self._span_overlap_threshold,
            ):
                return kept
        return None

    def _deduplicate_pool_spans(
        self,
        pool: Sequence[_WorkingPassage],
    ) -> tuple[list[_WorkingPassage], int]:
        kept: list[_WorkingPassage] = []
        dropped = 0
        for item in sorted(pool, key=_working_sort_key):
            overlapping = self._overlaps_any(item, kept)
            if overlapping is not None:
                _merge_subquestions(overlapping, item.covered_subquestions)
                dropped += 1
                continue
            kept.append(item)
        return kept, dropped

    def _select_initial_anchors(
        self,
        primary_pool: Sequence[_WorkingPassage],
        secondary_pool: Sequence[_WorkingPassage],
        subquestions: Sequence[str],
    ) -> list[_WorkingPassage]:
        limit = self._initial_anchor_limit
        selected: list[_WorkingPassage] = []
        selected_ids: set[tuple[str, ...]] = set()

        normalized_sqs = list(
            dict.fromkeys(sq for sq in subquestions if isinstance(sq, str) and sq.strip())
        )
        if normalized_sqs:
            buckets = [
                [p for p in primary_pool if sq in p.covered_subquestions]
                for sq in normalized_sqs
            ]
            buckets = [b for b in buckets if b]
            if buckets:
                per_sq_quota = max(1, limit // len(buckets))
                cursors = [0] * len(buckets)
                picked_counts = [0] * len(buckets)
                while len(selected) < limit:
                    progressed = False
                    for idx, bucket in enumerate(buckets):
                        if len(selected) >= limit:
                            break
                        if picked_counts[idx] >= per_sq_quota:
                            continue
                        while cursors[idx] < len(bucket):
                            item = bucket[cursors[idx]]
                            cursors[idx] += 1
                            if item.canonical_identity in selected_ids:
                                continue
                            selected_ids.add(item.canonical_identity)
                            selected.append(item)
                            picked_counts[idx] += 1
                            progressed = True
                            break
                    if not progressed:
                        break

        for item in primary_pool:
            if len(selected) >= limit:
                break
            if item.canonical_identity in selected_ids:
                continue
            selected_ids.add(item.canonical_identity)
            selected.append(item)

        # Conflict-rescue pass: ensure lower-ranked KEEP_BOTH / contrary evidence is retained.
        contrary_pool = [
            item
            for item in [*primary_pool, *secondary_pool]
            if item.has_keep_both_or_contrary_conflict
            and item.canonical_identity not in selected_ids
        ]
        if not contrary_pool:
            return selected

        # Track subquestions covered exclusively by a single selected anchor so we don't drop it.
        for contrary in contrary_pool:
            if self._overlaps_any(contrary, selected) is not None:
                continue
            if len(selected) < limit:
                selected_ids.add(contrary.canonical_identity)
                selected.append(contrary)
                continue

            sq_counts: dict[str, int] = defaultdict(int)
            for item in selected:
                for sq in item.covered_subquestions:
                    sq_counts[sq] += 1

            replaceable_idx: int | None = None
            for idx in range(len(selected) - 1, -1, -1):
                candidate = selected[idx]
                if candidate.has_keep_both_or_contrary_conflict:
                    continue
                if any(sq_counts[sq] <= 1 for sq in candidate.covered_subquestions):
                    continue
                replaceable_idx = idx
                break

            if replaceable_idx is None:
                for idx in range(len(selected) - 1, -1, -1):
                    if not selected[idx].has_keep_both_or_contrary_conflict:
                        replaceable_idx = idx
                        break

            if replaceable_idx is not None:
                removed = selected.pop(replaceable_idx)
                selected_ids.discard(removed.canonical_identity)
                selected_ids.add(contrary.canonical_identity)
                selected.append(contrary)

        return selected

    async def _attach_parent_blocks(
        self,
        *,
        workspace_id: str,
        user_id: str,
        passages: Sequence[_WorkingPassage],
    ) -> None:
        if self._expansion_store is None or not passages:
            return
        by_rev: dict[str, list[_WorkingPassage]] = defaultdict(list)
        for p in passages:
            if p.source_revision_id and p.parent_block_id:
                by_rev[p.source_revision_id].append(p)

        for source_revision_id, items in by_rev.items():
            block_ids = list(dict.fromkeys(p.parent_block_id for p in items if p.parent_block_id))
            if not block_ids:
                continue
            rows = await self._expansion_store.fetch_parent_blocks_for_chunks(
                workspace_id=workspace_id,
                user_id=user_id,
                source_revision_id=source_revision_id,
                block_ids=block_ids,
            )
            block_map: dict[str, str] = {}
            requested_set = set(block_ids)
            for row in rows:
                if not isinstance(row, Mapping):
                    continue
                if not _row_matches_tenant(row, workspace_id=workspace_id, user_id=user_id):
                    continue
                row_rev = _clean_id(row.get("source_revision_id"))
                if row_rev is not None and row_rev != source_revision_id:
                    continue
                bid = _clean_id(row.get("id") or row.get("block_id"))
                if not bid or bid not in requested_set:
                    continue
                header_text = str(
                    row.get("header_text")
                    or row.get("block_text")
                    or row.get("text")
                    or ""
                ).strip()
                if header_text:
                    block_map[bid] = header_text

            for p in items:
                if p.parent_block_id and p.parent_block_id in block_map and not p.parent_header_text:
                    p.parent_header_text = block_map[p.parent_block_id]

    async def _expand_neighbors(
        self,
        *,
        workspace_id: str,
        user_id: str,
        anchors: Sequence[_WorkingPassage],
        already_selected: Sequence[_WorkingPassage],
    ) -> tuple[list[_WorkingPassage], int]:
        """Expand triggered anchors into up to `reserved_neighbor_slots` neighbors."""
        if self._expansion_store is None or self._reserved_neighbor_slots <= 0:
            return [], 0

        remaining_total_slots = max(0, self._max_passages - len(anchors))
        neighbor_budget = min(self._reserved_neighbor_slots, remaining_total_slots)
        if neighbor_budget <= 0:
            return [], 0

        needs_by_anchor: list[tuple[_WorkingPassage, _ExpansionNeed]] = []
        parent_candidates: list[_WorkingPassage] = []
        for anchor in sorted(anchors, key=_working_sort_key):
            need = _detect_expansion_triggers(anchor)
            if need.needs_parent_block:
                parent_candidates.append(anchor)
            if need.neighbor_offsets or need.needs_parent_block:
                needs_by_anchor.append((anchor, need))

        if parent_candidates:
            await self._attach_parent_blocks(
                workspace_id=workspace_id,
                user_id=user_id,
                passages=parent_candidates,
            )

        selected_identities = {p.canonical_identity for p in already_selected}
        # Group fetch targets by (build_id, source_revision_id) to batch store queries cleanly.
        fetch_requests: dict[tuple[str, str], list[tuple[_WorkingPassage, int]]] = defaultdict(list)
        seen_target_keys: set[tuple[str, str, int]] = set()

        for anchor, need in needs_by_anchor:
            if not anchor.build_id or not anchor.source_revision_id:
                continue
            for offset in need.neighbor_offsets:
                # If table header was resolved from parent_block_id, skip redundant -1 fetch
                # unless a non-table trigger also requested -1.
                if (
                    offset == -1
                    and need.table_header_missing
                    and anchor.parent_header_text
                    and not need.has_non_table_prev_trigger
                ):
                    continue
                target_idx = anchor.chunk_index + offset
                if target_idx < 0:
                    continue
                identity = (anchor.build_id, anchor.source_revision_id, str(target_idx))
                if identity in selected_identities:
                    continue
                req_key = (anchor.build_id, anchor.source_revision_id, target_idx)
                if req_key in seen_target_keys:
                    continue
                seen_target_keys.add(req_key)
                fetch_requests[(anchor.build_id, anchor.source_revision_id)].append(
                    (anchor, target_idx)
                )

        if not fetch_requests:
            return [], 0

        fetched_rows_by_key: dict[tuple[str, str, int], Mapping[str, Any]] = {}
        for (build_id, source_revision_id), anchor_targets in fetch_requests.items():
            target_indices = [idx for _, idx in anchor_targets]
            rows = await self._expansion_store.fetch_neighbor_chunks(
                workspace_id=workspace_id,
                user_id=user_id,
                build_id=build_id,
                source_revision_id=source_revision_id,
                target_indices=target_indices,
            )
            target_set = set(target_indices)
            for row in rows:
                if not isinstance(row, Mapping):
                    continue
                if not _row_matches_tenant(row, workspace_id=workspace_id, user_id=user_id):
                    continue
                row_build_id = _clean_id(row.get("build_id"))
                row_rev_id = _clean_id(row.get("source_revision_id"))
                if row_build_id != build_id or row_rev_id != source_revision_id:
                    continue
                try:
                    row_idx = int(row["chunk_index"])
                except (KeyError, TypeError, ValueError):
                    continue
                if row_idx not in target_set:
                    continue
                fetched_rows_by_key[(build_id, source_revision_id, row_idx)] = row

        neighbors: list[_WorkingPassage] = []
        dedup_dropped = 0
        for anchor, need in needs_by_anchor:
            if len(neighbors) >= neighbor_budget:
                break
            if not anchor.build_id or not anchor.source_revision_id:
                continue
            for offset in need.neighbor_offsets:
                if len(neighbors) >= neighbor_budget:
                    break
                if (
                    offset == -1
                    and need.table_header_missing
                    and anchor.parent_header_text
                    and not need.has_non_table_prev_trigger
                ):
                    continue
                target_idx = anchor.chunk_index + offset
                row = fetched_rows_by_key.get(
                    (anchor.build_id, anchor.source_revision_id, target_idx)
                )
                if row is None:
                    continue
                neighbor = _neighbor_row_to_working(row, anchor=anchor)
                if neighbor is None or neighbor.canonical_identity in selected_ids_set(
                    already_selected, neighbors
                ):
                    continue
                if self._overlaps_any(neighbor, [*already_selected, *neighbors]) is not None:
                    dedup_dropped += 1
                    continue
                neighbors.append(neighbor)

        return neighbors, dedup_dropped

    def _render_and_trim_to_token_budget(
        self,
        passages: Sequence[_WorkingPassage],
    ) -> list[PackedEvidencePassage]:
        """Group, order, format, and trim passages so rendered prompt tokens stay `<= max_tokens`."""
        if not passages:
            return []

        working = list(passages)
        anchors = [p for p in working if not p.is_context_neighbor]
        top_anchor_id = (
            min(anchors, key=_working_sort_key).canonical_identity if anchors else None
        )
        conflict_ids = [
            p.canonical_identity for p in working if p.has_keep_both_or_contrary_conflict
        ]
        primary_conflict_id = conflict_ids[0] if conflict_ids else None

        def _render_group(items: Sequence[_WorkingPassage]) -> tuple[list[tuple[_WorkingPassage, str, str]], int]:
            ordered = _group_and_order_passages(items)
            rendered_items: list[tuple[_WorkingPassage, str, str]] = []
            for idx, item in enumerate(ordered, start=1):
                eid = f"E{idx}"
                rendered_items.append((item, eid, _format_passage_block(eid, item)))
            full_text = (
                "<retrieved_evidence>\n"
                + "\n\n".join(block for _, _, block in rendered_items)
                + "\n</retrieved_evidence>"
            )
            return rendered_items, self._tokenizer.count_tokens(full_text)

        def _drop_rank(item: _WorkingPassage) -> tuple[int, int, float, float]:
            is_top = int(item.canonical_identity == top_anchor_id)
            is_conflict = int(item.canonical_identity == primary_conflict_id)
            is_any_conflict = int(item.has_keep_both_or_contrary_conflict)
            is_anchor = int(not item.is_context_neighbor)
            score = item.rerank_score if item.rerank_score is not None else -1.0
            rrf = item.rrf_score if item.rrf_score is not None else -1.0
            # Lower tuple is dropped earlier.
            return (is_top, is_conflict, is_any_conflict, is_anchor, score, rrf)

        _, total_tokens = _render_group(working)
        while total_tokens > self._max_tokens and len(working) > 1:
            # Never drop the top anchor while other passages exist; protect primary conflict too
            # unless only top anchor + primary conflict remain and they still exceed budget.
            droppable = [
                p
                for p in working
                if p.canonical_identity != top_anchor_id
                and (len(working) <= 2 or p.canonical_identity != primary_conflict_id)
            ]
            if not droppable:
                droppable = [p for p in working if p.canonical_identity != top_anchor_id]
            if not droppable:
                break
            victim = min(droppable, key=_drop_rank)
            working.remove(victim)
            _, total_tokens = _render_group(working)

        rendered_items, total_tokens = _render_group(working)
        if total_tokens <= self._max_tokens:
            return [
                PackedEvidencePassage(
                    evidence_id=eid,
                    chunk_id=item.chunk_id,
                    build_id=item.build_id,
                    item_id=item.item_id,
                    item_version_id=item.item_version_id,
                    source_revision_id=item.source_revision_id,
                    chunk_index=item.chunk_index,
                    title=item.title,
                    filename=item.filename,
                    source_url=item.source_url,
                    section_heading_path=list(item.section_heading_path),
                    source_spans=[dict(s) for s in item.source_spans],
                    exact_text=item.exact_text,
                    contextual_prefix=item.contextual_prefix,
                    retrieval_text=item.retrieval_text,
                    is_context_neighbor=item.is_context_neighbor,
                    rerank_score=None if item.is_context_neighbor else item.rerank_score,
                    rrf_score=item.rrf_score,
                    parent_header_text=item.parent_header_text,
                    covered_subquestions=list(item.covered_subquestions),
                    assertion_annotations=list(item.assertion_annotations),
                    conflict_annotations=list(item.conflict_annotations),
                    is_historical=item.is_historical,
                    historical_date=item.historical_date,
                    formatted_block=block,
                    formatted_tokens=self._tokenizer.count_tokens(block),
                )
                for item, eid, block in rendered_items
            ]

        # Single remaining passage exceeds max_tokens: truncate body cleanly to satisfy bound.
        item, eid, _ = rendered_items[0]
        empty_body_block = _format_passage_block(eid, item, body_override="")
        wrapper_and_overhead = self._tokenizer.count_tokens(
            f"<retrieved_evidence>\n{empty_body_block}\n</retrieved_evidence>"
        )
        suffix = " [truncated]"
        suffix_tokens = self._tokenizer.count_tokens(suffix)
        allowed_body_tokens = max(1, self._max_tokens - wrapper_and_overhead - suffix_tokens - 4)
        raw_body = (item.exact_text or item.retrieval_text or "").strip()
        slices = self._tokenizer.split_text_by_tokens(raw_body, allowed_body_tokens)
        truncated_body = f"{slices[0].rstrip()}{suffix}" if slices else ""
        final_block = _format_passage_block(eid, item, body_override=truncated_body)
        while (
            self._tokenizer.count_tokens(
                f"<retrieved_evidence>\n{final_block}\n</retrieved_evidence>"
            )
            > self._max_tokens
            and allowed_body_tokens > 1
        ):
            allowed_body_tokens = max(1, allowed_body_tokens - 16)
            slices = self._tokenizer.split_text_by_tokens(raw_body, allowed_body_tokens)
            truncated_body = f"{slices[0].rstrip()}{suffix}" if slices else ""
            final_block = _format_passage_block(eid, item, body_override=truncated_body)
        if (
            self._tokenizer.count_tokens(
                f"<retrieved_evidence>\n{final_block}\n</retrieved_evidence>"
            )
            > self._max_tokens
        ):
            final_block = empty_body_block

        return [
            PackedEvidencePassage(
                evidence_id=eid,
                chunk_id=item.chunk_id,
                build_id=item.build_id,
                item_id=item.item_id,
                item_version_id=item.item_version_id,
                source_revision_id=item.source_revision_id,
                chunk_index=item.chunk_index,
                title=item.title,
                filename=item.filename,
                source_url=item.source_url,
                section_heading_path=list(item.section_heading_path),
                source_spans=[dict(s) for s in item.source_spans],
                exact_text=item.exact_text,
                contextual_prefix=item.contextual_prefix,
                retrieval_text=item.retrieval_text,
                is_context_neighbor=item.is_context_neighbor,
                rerank_score=None if item.is_context_neighbor else item.rerank_score,
                rrf_score=item.rrf_score,
                parent_header_text=item.parent_header_text,
                covered_subquestions=list(item.covered_subquestions),
                assertion_annotations=list(item.assertion_annotations),
                conflict_annotations=list(item.conflict_annotations),
                is_historical=item.is_historical,
                historical_date=item.historical_date,
                formatted_block=final_block,
                formatted_tokens=self._tokenizer.count_tokens(final_block),
            )
        ]

    async def build(
        self,
        *,
        workspace_id: uuid.UUID | str,
        user_id: uuid.UUID | str,
        rerank_result: V2RerankResult | None = None,
        candidates: Sequence[V2RerankedCandidate] = (),
        all_scored_candidates: Sequence[V2RerankedCandidate] = (),
        subquestions: Sequence[str] = (),
        historical_assertions: Sequence[HistoricalAssertionCandidate] = (),
        time_scope: str = "current",
    ) -> EvidencePack:
        """Select, expand, annotate, deduplicate, and token-pack Stage 9 evidence."""
        del time_scope  # Reserved for downstream stage callers; historical matching uses explicit assertions.
        ws_str = str(workspace_id)
        uid_str = str(user_id)

        if rerank_result is not None:
            raw_primary = list(rerank_result.passed_candidates)
            raw_all = list(rerank_result.all_scored_candidates or raw_primary)
        else:
            raw_primary = [c for c in candidates if c.passed_threshold]
            raw_all = list(all_scored_candidates) if all_scored_candidates else list(candidates)

        primary_working = self._deduplicate_by_identity(raw_primary)
        primary_ids = {p.canonical_identity for p in primary_working}
        secondary_working = [
            p
            for p in self._deduplicate_by_identity(raw_all)
            if p.canonical_identity not in primary_ids
        ]

        all_working = [*primary_working, *secondary_working]
        assertion_rows: list[dict[str, Any]] = []
        if self._expansion_store is not None and all_working:
            item_version_ids = list(
                dict.fromkeys(p.item_version_id for p in all_working if p.item_version_id)
            )
            source_revision_ids = list(
                dict.fromkeys(p.source_revision_id for p in all_working if p.source_revision_id)
            )
            assertion_rows = await self._expansion_store.fetch_chunk_assertions_and_conflicts(
                workspace_id=ws_str,
                user_id=uid_str,
                item_version_ids=item_version_ids,
                source_revision_ids=source_revision_ids,
            )
            _attach_store_annotations(
                all_working,
                assertion_rows,
                workspace_id=ws_str,
                user_id=uid_str,
            )

        _attach_historical_candidates(all_working, historical_assertions)

        deduped_primary, dedup_dropped = self._deduplicate_pool_spans(primary_working)
        deduped_secondary: list[_WorkingPassage] = []
        for item in sorted(secondary_working, key=_working_sort_key):
            if self._overlaps_any(item, [*deduped_primary, *deduped_secondary]) is not None:
                dedup_dropped += 1
                continue
            deduped_secondary.append(item)

        if not deduped_primary and not any(
            p.has_keep_both_or_contrary_conflict for p in deduped_secondary
        ):
            return EvidencePack(
                passages=[],
                evidence_map=MappingProxyType({}),
                historical_assertions=list(historical_assertions),
                total_tokens=self._tokenizer.count_tokens(
                    "<retrieved_evidence>\n</retrieved_evidence>"
                ),
                anchor_count=0,
                neighbor_count=0,
                conflict_kept_count=0,
                superseded_marked_count=0,
                deduplicated_overlap_count=dedup_dropped,
            )

        selected_anchors = self._select_initial_anchors(
            deduped_primary,
            deduped_secondary,
            subquestions,
        )

        neighbors, neighbor_dedup_dropped = await self._expand_neighbors(
            workspace_id=ws_str,
            user_id=uid_str,
            anchors=selected_anchors,
            already_selected=selected_anchors,
        )
        dedup_dropped += neighbor_dedup_dropped

        if neighbors:
            if assertion_rows:
                _attach_store_annotations(
                    neighbors,
                    assertion_rows,
                    workspace_id=ws_str,
                    user_id=uid_str,
                )
            elif self._expansion_store is not None:
                n_ver_ids = list(
                    dict.fromkeys(p.item_version_id for p in neighbors if p.item_version_id)
                )
                n_rev_ids = list(
                    dict.fromkeys(p.source_revision_id for p in neighbors if p.source_revision_id)
                )
                if n_ver_ids or n_rev_ids:
                    n_rows = await self._expansion_store.fetch_chunk_assertions_and_conflicts(
                        workspace_id=ws_str,
                        user_id=uid_str,
                        item_version_ids=n_ver_ids,
                        source_revision_ids=n_rev_ids,
                    )
                    _attach_store_annotations(
                        neighbors,
                        n_rows,
                        workspace_id=ws_str,
                        user_id=uid_str,
                    )
            _attach_historical_candidates(neighbors, historical_assertions)

        selected_all: list[_WorkingPassage] = [*selected_anchors, *neighbors]
        selected_ids = {p.canonical_identity for p in selected_all}

        # Backfill unused slots (up to max_passages=12) with remaining top-ranked relevant anchors.
        if len(selected_all) < self._max_passages:
            backfill_pool = sorted(
                [
                    p
                    for p in [*deduped_primary]
                    if p.canonical_identity not in selected_ids
                ],
                key=lambda p: (
                    not p.has_keep_both_or_contrary_conflict,
                    *_working_sort_key(p),
                ),
            )
            for candidate in backfill_pool:
                if len(selected_all) >= self._max_passages:
                    break
                if self._overlaps_any(candidate, selected_all) is not None:
                    dedup_dropped += 1
                    continue
                selected_ids.add(candidate.canonical_identity)
                selected_all.append(candidate)

        packed_passages = self._render_and_trim_to_token_budget(selected_all)
        evidence_map = MappingProxyType({p.evidence_id: p for p in packed_passages})

        anchor_count = sum(1 for p in packed_passages if not p.is_context_neighbor)
        neighbor_count = sum(1 for p in packed_passages if p.is_context_neighbor)
        superseded_marked_count = sum(
            1
            for p in packed_passages
            for ann in p.assertion_annotations
            if str(ann.status).upper() == "SUPERSEDED"
        )
        unique_conflict_keys: set[tuple[str, str]] = set()
        for p in packed_passages:
            for c_idx, conflict in enumerate(p.conflict_annotations):
                unique_conflict_keys.add(
                    (
                        conflict.relationship_id or f"{p.chunk_id}:{c_idx}",
                        conflict.relationship_type,
                    )
                )

        pack = EvidencePack(
            passages=packed_passages,
            evidence_map=evidence_map,
            historical_assertions=list(historical_assertions),
            total_tokens=0,
            anchor_count=anchor_count,
            neighbor_count=neighbor_count,
            conflict_kept_count=len(unique_conflict_keys),
            superseded_marked_count=superseded_marked_count,
            deduplicated_overlap_count=dedup_dropped,
        )
        total_tokens = self._tokenizer.count_tokens(pack.format_prompt_block())
        return EvidencePack(
            passages=pack.passages,
            evidence_map=pack.evidence_map,
            historical_assertions=pack.historical_assertions,
            total_tokens=total_tokens,
            anchor_count=pack.anchor_count,
            neighbor_count=pack.neighbor_count,
            conflict_kept_count=pack.conflict_kept_count,
            superseded_marked_count=pack.superseded_marked_count,
            deduplicated_overlap_count=pack.deduplicated_overlap_count,
        )


def selected_ids_set(
    base: Sequence[_WorkingPassage],
    extra: Sequence[_WorkingPassage],
) -> set[tuple[str, ...]]:
    return {p.canonical_identity for p in (*base, *extra)}
