"""Multi-route dependency-injected source retriever with RRF, reranking, and batch fetch.

No N+1 full-workspace loading and no query-time re-parsing. Strictly separates
healthy empty results from dependency outages (``degraded=True`` +
``degraded_reason``). Propagates :class:`EmbeddingCompatibilityError` loudly.
"""

from __future__ import annotations

import inspect
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import date, datetime
from typing import Any

from app.chunking.tokenizer import PinnedLosslessTokenizer
from app.rag.question_planner import RequestedPart

_ACTIVE_UNIT_PUBLICATION_STATES: frozenset[str] = frozenset(
    {"AUTO_PUBLISHED", "USER_CONFIRMED"}
)
_ROUTE_TIE_BREAK_PRIORITY: dict[str, int] = {
    "exact": 0,
    "fts": 1,
    "dense": 2,
    "units": 3,
    "heading": 4,
    "summary": 5,
}


def _extract_anchor_tokens(text: str) -> set[str]:
    return {
        tok.strip(".,;:!?()[]{}'\"`").casefold()
        for tok in (text or "").split()
        if len(tok.strip(".,;:!?()[]{}'\"`")) >= 3
    }


def _normalize_chunk_text_map(raw_chunks: Any) -> dict[str, str]:
    """Normalize batch-fetched child chunk payloads to ``{chunk_id: exact_text}``."""
    out: dict[str, str] = {}
    if raw_chunks is None:
        return out
    if isinstance(raw_chunks, Mapping):
        for cid, val in raw_chunks.items():
            if val is None:
                continue
            if isinstance(val, str):
                out[str(cid)] = val
            elif isinstance(val, Mapping):
                txt = str(val.get("exact_text") or val.get("text") or "")
                if txt:
                    out[str(cid)] = txt
            else:
                txt = str(getattr(val, "exact_text", None) or getattr(val, "text", None) or "")
                if txt:
                    out[str(cid)] = txt
        return out
    for item in raw_chunks:
        if isinstance(item, Mapping):
            cid = item.get("chunk_id") or item.get("id")
            txt = str(item.get("exact_text") or item.get("text") or "")
        else:
            cid = getattr(item, "chunk_id", None) or getattr(item, "id", None)
            txt = str(getattr(item, "exact_text", None) or getattr(item, "text", None) or "")
        if cid is not None and txt:
            out[str(cid)] = txt
    return out


def _hit_sort_key(entry: tuple[int, CandidateHit]) -> tuple[int, int, int, int, int]:
    """Rank-based candidate selection key (NEVER compares raw cross-route scores).

    Ordering priority:
    1. Non-summary routes before summary hints.
    2. Passage-bearing hits (non-empty ``text``) before blank/heading-only hits.
    3. Blank hits with a ``chunk_id`` (hydratable child chunk) before hits without one.
    4. Best within-route rank (1 is best).
    5. Deterministic route tie-breaker.
    """
    rank, hit = entry
    is_summary = 1 if hit.route == "summary" else 0
    has_text = 0 if hit.text.strip() else 1
    hydratable = 0 if (has_text == 0 or hit.chunk_id) else 1
    route_prio = _ROUTE_TIE_BREAK_PRIORITY.get(hit.route, 9)
    return (is_summary, has_text, hydratable, rank, route_prio)


def _select_best_hit(entries: Sequence[tuple[int, CandidateHit]]) -> CandidateHit:
    return min(entries, key=_hit_sort_key)[1]


def _find_anchor_char_span(
    section: AuthoritativeSection,
    matched_chunks: Sequence[CandidateHit],
) -> tuple[int, int]:
    """Locate the best matching char span inside ``section.exact_text``."""
    text = section.exact_text
    if not text:
        return (0, 0)

    for hit in matched_chunks:
        if hit.route == "summary":
            continue
        needle = hit.text.strip()
        if needle:
            pos = text.find(needle)
            if pos >= 0:
                return (pos, pos + len(needle))
            # Try a normalized whitespace-collapsed prefix probe when chunk differs only by outer whitespace.
            first_line = next((ln.strip() for ln in needle.splitlines() if ln.strip()), "")
            if first_line and len(first_line) >= 12:
                pos = text.find(first_line)
                if pos >= 0:
                    return (pos, pos + len(first_line))

        raw_cs = hit.metadata.get("char_start")
        raw_ce = hit.metadata.get("char_end")
        if raw_cs is not None and raw_ce is not None:
            try:
                rel_s = int(raw_cs) - section.char_start
                rel_e = int(raw_ce) - section.char_start
                if 0 <= rel_s < rel_e <= len(text):
                    return (rel_s, rel_e)
            except (TypeError, ValueError):
                pass

    # Fallback: best line by token overlap across non-summary matched hits.
    query_tokens: set[str] = set()
    for hit in matched_chunks:
        if hit.route != "summary":
            query_tokens.update(_extract_anchor_tokens(hit.text or hit.heading_display))
    if query_tokens:
        best_score = 0
        best_span = (0, 0)
        offset = 0
        for line in text.splitlines(keepends=True):
            toks = _extract_anchor_tokens(line)
            overlap = len(query_tokens & toks)
            if overlap > best_score:
                best_score = overlap
                best_span = (offset, offset + len(line))
            offset += len(line)
        if best_score > 0:
            return best_span

    return (0, min(len(text), 1))


def extract_bounded_source_window(
    section: AuthoritativeSection,
    matched_chunks: Sequence[CandidateHit],
    *,
    max_tokens: int,
    tokenizer: PinnedLosslessTokenizer,
) -> AuthoritativeSection | None:
    """Extract an exact bounded slice of an oversized section anchored on matched chunks.

    Expands symmetrically by line boundaries up to ``max_tokens`` and recomputes exact
    ``char_start``, ``char_end``, ``line_start``, ``line_end``, and ``token_count``.
    Preserves ``heading_display``, ``source_section_char_start``, ``source_section_line_start``,
    and ``is_partial_source`` while marking ``metadata["is_windowed"] = True``.
    """
    text = section.exact_text
    if max_tokens <= 0 or not text:
        return None

    actual_tokens = tokenizer.count_tokens(text)
    if section.token_count <= max_tokens and actual_tokens <= max_tokens:
        return section

    lines = text.splitlines(keepends=True)
    if not lines:
        return None

    line_spans: list[tuple[int, int]] = []
    pos = 0
    for ln in lines:
        line_spans.append((pos, pos + len(ln)))
        pos += len(ln)

    anchor_start, anchor_end = _find_anchor_char_span(section, matched_chunks)
    anchor_start = max(0, min(anchor_start, len(text) - 1))
    anchor_end = max(anchor_start + 1, min(anchor_end, len(text)))

    start_idx = 0
    end_idx = 0
    found_start = False
    for idx, (ls, le) in enumerate(line_spans):
        if not found_start and ls <= anchor_start < le:
            start_idx = idx
            found_start = True
        if ls < anchor_end <= le:
            end_idx = idx
            break
        if found_start:
            end_idx = idx

    win_rel_start = line_spans[start_idx][0]
    win_rel_end = line_spans[end_idx][1]
    win_tokens = tokenizer.count_tokens(text[win_rel_start:win_rel_end])

    if win_tokens > max_tokens:
        # Anchor span itself exceeds max_tokens (e.g., single giant line). Binary-search a word-friendly slice.
        # Keep the slice centered on the anchor while staying strictly inside [0, len(text)].
        anchor_mid = (anchor_start + anchor_end) // 2
        low = 1
        high = len(text)
        best_slice: tuple[int, int, int] | None = None
        while low <= high:
            mid_len = (low + high) // 2
            s = max(0, anchor_mid - mid_len // 2)
            e = min(len(text), s + mid_len)
            if e - s < mid_len:
                s = max(0, e - mid_len)
            # Nudge start/end inward to whitespace if possible without emptying the slice.
            if s > 0 and not text[s - 1].isspace():
                ws = text.find(" ", s, e)
                if ws != -1 and ws + 1 < e:
                    s = ws + 1
            if e < len(text) and not text[e].isspace():
                ws = text.rfind(" ", s, e)
                if ws > s:
                    e = ws
            if e <= s:
                high = mid_len - 1
                continue
            cand_tokens = tokenizer.count_tokens(text[s:e])
            if cand_tokens <= max_tokens:
                best_slice = (s, e, cand_tokens)
                low = mid_len + 1
            else:
                high = mid_len - 1
        if best_slice is None:
            # Hard fallback for unbroken giant token strings.
            low = 1
            high = min(len(text), max_tokens * 8)
            while low <= high:
                mid_len = (low + high) // 2
                s = max(0, anchor_start)
                e = min(len(text), s + mid_len)
                cand_tokens = tokenizer.count_tokens(text[s:e])
                if cand_tokens <= max_tokens:
                    best_slice = (s, e, cand_tokens)
                    low = mid_len + 1
                else:
                    high = mid_len - 1
        if best_slice is None:
            return None
        win_rel_start, win_rel_end, win_tokens = best_slice
        win_text = text[win_rel_start:win_rel_end]
        new_line_start = section.line_start + text[:win_rel_start].count("\n")
        new_line_end = new_line_start + win_text.rstrip("\n").count("\n")
    else:
        # Expand symmetrically outward by line/paragraph boundaries up to max_tokens.
        can_expand_left = start_idx > 0
        can_expand_right = end_idx < len(line_spans) - 1
        expand_left_next = True
        while can_expand_left or can_expand_right:
            expanded = False
            order = (True, False) if expand_left_next else (False, True)
            for go_left in order:
                if go_left and can_expand_left:
                    cand_s = line_spans[start_idx - 1][0]
                    cand_e = line_spans[end_idx][1]
                    cand_tokens = tokenizer.count_tokens(text[cand_s:cand_e])
                    if cand_tokens <= max_tokens:
                        start_idx -= 1
                        win_rel_start = cand_s
                        win_rel_end = cand_e
                        win_tokens = cand_tokens
                        can_expand_left = start_idx > 0
                        expanded = True
                        break
                    can_expand_left = False
                elif not go_left and can_expand_right:
                    cand_s = line_spans[start_idx][0]
                    cand_e = line_spans[end_idx + 1][1]
                    cand_tokens = tokenizer.count_tokens(text[cand_s:cand_e])
                    if cand_tokens <= max_tokens:
                        end_idx += 1
                        win_rel_start = cand_s
                        win_rel_end = cand_e
                        win_tokens = cand_tokens
                        can_expand_right = end_idx < len(line_spans) - 1
                        expanded = True
                        break
                    can_expand_right = False
            expand_left_next = not expand_left_next
            if not expanded and not (can_expand_left or can_expand_right):
                break
        win_text = text[win_rel_start:win_rel_end]
        new_line_start = section.line_start + start_idx
        new_line_end = section.line_start + end_idx

    meta = dict(section.metadata)
    meta["is_windowed"] = True
    meta["source_section_char_start"] = section.metadata.get("source_section_char_start", section.char_start)
    meta["source_section_line_start"] = section.metadata.get("source_section_line_start", section.line_start)
    meta["source_section_char_end"] = section.metadata.get("source_section_char_end", section.char_end)
    meta["source_section_line_end"] = section.metadata.get("source_section_line_end", section.line_end)
    meta["is_partial_source"] = bool(section.is_partial_source)

    return AuthoritativeSection(
        section_id=section.section_id,
        item_id=section.item_id,
        item_version_id=section.item_version_id,
        source_revision_id=section.source_revision_id,
        heading_display=section.heading_display,
        exact_text=win_text,
        line_start=new_line_start,
        line_end=new_line_end,
        char_start=section.char_start + win_rel_start,
        char_end=section.char_start + win_rel_end,
        document_title=section.document_title,
        source_url=section.source_url,
        unreadable_pages=section.unreadable_pages,
        is_partial_source=section.is_partial_source,
        token_count=win_tokens,
        score=section.score,
        matched_part_ids=section.matched_part_ids,
        matched_units=section.matched_units,
        metadata=meta,
    )


def _iso_or_none(value: Any) -> str | None:
    if value is None:
        return None
    if isinstance(value, (datetime, date)):
        return value.isoformat()
    text = str(value).strip()
    return text or None


def _normalize_matched_unit(raw: Mapping[str, Any]) -> dict[str, Any] | None:
    """Validate publication state and normalize one Layer-2 unit into canonical metadata."""
    pub_state = str(raw.get("publication_state") or "").strip().upper()
    if pub_state not in _ACTIVE_UNIT_PUBLICATION_STATES:
        return None
    unit_id = str(raw.get("unit_id") or raw.get("id") or "").strip()
    return {
        "unit_id": unit_id,
        "unit_type": str(raw.get("unit_type") or ""),
        "subject_scope": str(raw.get("subject_scope") or "unknown"),
        "attributed_speaker": raw.get("attributed_speaker"),
        "epistemic_status": str(raw.get("epistemic_status") or "unknown"),
        "stated_source_date": _iso_or_none(raw.get("stated_source_date")),
        "event_at": _iso_or_none(raw.get("event_at")),
        "due_at": _iso_or_none(raw.get("due_at")),
        "valid_from": _iso_or_none(raw.get("valid_from")),
        "valid_to": _iso_or_none(raw.get("valid_to")),
        "date_precision": str(raw.get("date_precision") or "none"),
        "raw_time_expression": raw.get("raw_time_expression"),
        "exact_text": str(raw.get("exact_text") or ""),
        "publication_state": pub_state,
    }


def _merge_matched_units(
    existing: Sequence[Mapping[str, Any]],
    incoming: Sequence[Mapping[str, Any]],
) -> tuple[dict[str, Any], ...]:
    merged: list[dict[str, Any]] = []
    seen_keys: set[tuple[str, str]] = set()
    for raw in (*existing, *incoming):
        norm = _normalize_matched_unit(raw)
        if norm is None:
            continue
        key = (norm["unit_id"], norm["exact_text"])
        if key in seen_keys:
            continue
        seen_keys.add(key)
        merged.append(norm)
    return tuple(merged)


class EmbeddingCompatibilityError(RuntimeError):
    """Raised when the configured query embedding model/dimension is incompatible with the index."""

    def __init__(
        self,
        message: str = "Embedding model fingerprint is incompatible with the active index.",
        *,
        code: str = "EMBEDDING_COMPATIBILITY_ERROR",
        details: dict[str, Any] | None = None,
    ) -> None:
        super().__init__(message)
        self.code = code
        self.message = message
        self.details = details or {}


@dataclass(frozen=True, slots=True)
class CandidateHit:
    """Single candidate returned by one retrieval route prior to RRF fusion."""

    section_id: str
    item_id: str
    score: float
    route: str
    chunk_id: str | None = None
    text: str = ""
    heading_display: str = ""
    metadata: dict[str, Any] = field(default_factory=dict)


@dataclass(frozen=True, slots=True)
class AuthoritativeSection:
    """Authoritative active parent section batch-fetched from PostgreSQL."""

    section_id: str
    item_id: str
    item_version_id: str
    source_revision_id: str
    heading_display: str
    exact_text: str
    line_start: int
    line_end: int
    char_start: int
    char_end: int
    document_title: str = ""
    source_url: str | None = None
    unreadable_pages: tuple[int, ...] = ()
    is_partial_source: bool = False
    token_count: int = 0
    score: float = 0.0
    matched_part_ids: tuple[str, ...] = ()
    matched_units: tuple[dict[str, Any], ...] = ()
    metadata: dict[str, Any] = field(default_factory=dict)


@dataclass(frozen=True, slots=True)
class RetrievalResult:
    """Structured multi-route retrieval output with explicit outage signaling."""

    sections: tuple[AuthoritativeSection, ...]
    route_counts: dict[str, int]
    degraded: bool
    degraded_reason: str | None
    part_section_ids: dict[str, tuple[str, ...]]


async def _invoke(fn: Callable[..., Any], *args: Any, **kwargs: Any) -> Any:
    result = fn(*args, **kwargs)
    if inspect.isawaitable(result):
        return await result
    return result


def _coerce_hit(raw: CandidateHit | Mapping[str, Any], default_route: str) -> CandidateHit:
    if isinstance(raw, CandidateHit):
        return raw
    return CandidateHit(
        section_id=str(raw["section_id"]),
        item_id=str(raw.get("item_id", "")),
        score=float(raw.get("score", 0.0)),
        route=str(raw.get("route") or default_route),
        chunk_id=(str(raw["chunk_id"]) if raw.get("chunk_id") is not None else None),
        text=str(raw.get("text") or raw.get("exact_text") or ""),
        heading_display=str(raw.get("heading_display") or ""),
        metadata=dict(raw.get("metadata") or {}),
    )


def _coerce_section(
    raw: AuthoritativeSection | Mapping[str, Any],
    *,
    score: float,
    matched_part_ids: tuple[str, ...],
    matched_units: Sequence[Mapping[str, Any]] = (),
    tokenizer: PinnedLosslessTokenizer,
) -> AuthoritativeSection:
    if isinstance(raw, AuthoritativeSection):
        tok_count = raw.token_count if raw.token_count > 0 else tokenizer.count_tokens(raw.exact_text)
        merged_units = _merge_matched_units(
            raw.matched_units or raw.metadata.get("matched_units") or (),
            matched_units,
        )
        is_partial = bool(raw.is_partial_source or raw.unreadable_pages)
        meta = dict(raw.metadata)
        if merged_units:
            meta["matched_units"] = [dict(u) for u in merged_units]
        if is_partial:
            meta["is_partial_source"] = True
        return AuthoritativeSection(
            section_id=raw.section_id,
            item_id=raw.item_id,
            item_version_id=raw.item_version_id,
            source_revision_id=raw.source_revision_id,
            heading_display=raw.heading_display,
            exact_text=raw.exact_text,
            line_start=raw.line_start,
            line_end=raw.line_end,
            char_start=raw.char_start,
            char_end=raw.char_end,
            document_title=raw.document_title,
            source_url=raw.source_url,
            unreadable_pages=raw.unreadable_pages,
            is_partial_source=is_partial,
            token_count=tok_count,
            score=score,
            matched_part_ids=matched_part_ids,
            matched_units=merged_units,
            metadata=meta,
        )

    exact_text = str(raw.get("exact_text") or raw.get("text") or "")
    tok_count = int(raw.get("token_count") or 0) or tokenizer.count_tokens(exact_text)
    meta = dict(raw.get("metadata") or {})
    raw_unreadable = raw.get("unreadable_pages")
    if raw_unreadable is None:
        raw_unreadable = meta.get("unreadable_pages")
    unreadable = tuple(int(p) for p in (raw_unreadable or ()))
    is_partial = bool(
        raw.get("is_partial_source")
        or meta.get("is_partial_source")
        or unreadable
    )
    merged_units = _merge_matched_units(
        raw.get("matched_units") or meta.get("matched_units") or (),
        matched_units,
    )
    if merged_units:
        meta["matched_units"] = [dict(u) for u in merged_units]
    if is_partial:
        meta["is_partial_source"] = True
    return AuthoritativeSection(
        section_id=str(raw["section_id"]),
        item_id=str(raw["item_id"]),
        item_version_id=str(raw.get("item_version_id") or ""),
        source_revision_id=str(raw.get("source_revision_id") or ""),
        heading_display=str(raw.get("heading_display") or ""),
        exact_text=exact_text,
        line_start=int(raw.get("line_start", 1) or 1),
        line_end=int(raw.get("line_end", 1) or 1),
        char_start=int(raw.get("char_start", 0) or 0),
        char_end=int(raw.get("char_end", len(exact_text)) or len(exact_text)),
        document_title=str(raw.get("document_title") or ""),
        source_url=(str(raw["source_url"]) if raw.get("source_url") else None),
        unreadable_pages=unreadable,
        is_partial_source=is_partial,
        token_count=tok_count,
        score=score,
        matched_part_ids=matched_part_ids,
        matched_units=merged_units,
        metadata=meta,
    )


class SourceRetriever:
    """Multi-route hybrid retriever with strict outage isolation and single batch PG fetch."""

    def __init__(
        self,
        *,
        fetch_active_sections_by_ids: Callable[[str, list[str]], Any],
        fetch_chunks_by_ids: Callable[[str, list[str]], Any] | None = None,
        exact_identifier_search: Callable[[str, Sequence[str], int], Any] | None = None,
        heading_fts_search: Callable[[str, str, int], Any] | None = None,
        chunk_fts_search: Callable[[str, str, int], Any] | None = None,
        search_units_fts: Callable[[str, str, str, int], Any] | None = None,
        summary_fts_search: Callable[[str, str, int], Any] | None = None,
        embed_query: Callable[[str], Any] | None = None,
        qdrant_search: Callable[[str, Sequence[float], int], Any] | None = None,
        rerank: Callable[[str, list[CandidateHit]], Any] | None = None,
        rerank_relevance_threshold: float | None = None,
        rrf_k: int = 60,
        rerank_candidate_pool_size: int = 30,
        max_evidence_tokens: int = 6000,
        max_evidence_sections: int = 8,
        route_limit: int = 20,
        tokenizer: PinnedLosslessTokenizer | None = None,
    ) -> None:
        self._fetch_active_sections_by_ids = fetch_active_sections_by_ids
        self._fetch_chunks_by_ids = fetch_chunks_by_ids
        self._exact_identifier_search = exact_identifier_search
        self._heading_fts_search = heading_fts_search
        self._chunk_fts_search = chunk_fts_search
        self._search_units_fts = search_units_fts
        self._summary_fts_search = summary_fts_search
        self._embed_query = embed_query
        self._qdrant_search = qdrant_search
        self._rerank = rerank
        self._rerank_relevance_threshold = rerank_relevance_threshold
        self._rrf_k = max(1, rrf_k)
        self._rerank_candidate_pool_size = max(1, rerank_candidate_pool_size)
        self._max_evidence_tokens = max(1, max_evidence_tokens)
        self._max_evidence_sections = max(1, max_evidence_sections)
        self._route_limit = max(1, route_limit)
        self._tokenizer = tokenizer if tokenizer is not None else PinnedLosslessTokenizer()

    async def retrieve(
        self,
        *,
        workspace_id: str,
        original_query: str,
        requested_parts: Sequence[RequestedPart],
        extra_variants: Sequence[str] = (),
        user_id: str | None = None,
    ) -> RetrievalResult:
        """Execute scoped multi-route retrieval, RRF fusion, rerank, and batch section fetch."""
        route_counts: dict[str, int] = {
            "exact": 0,
            "heading": 0,
            "fts": 0,
            "dense": 0,
            "fused": 0,
            "reranked": 0,
            "selected": 0,
        }
        if self._search_units_fts is not None:
            route_counts["units"] = 0
        if self._summary_fts_search is not None:
            route_counts["summary"] = 0
        degraded_reasons: list[str] = []

        # RRF accumulator per section_id.
        rrf_scores: dict[str, float] = {}
        # Rank-based tracking per (section_id, route) — NEVER compares raw scores across routes.
        best_rank_by_section_route: dict[tuple[str, str], int] = {}
        matched_entries_by_section: dict[str, list[tuple[int, CandidateHit]]] = {}
        sec_part_matches: dict[str, set[str]] = {}
        sec_matched_units: dict[str, list[dict[str, Any]]] = {}
        part_hits: dict[str, set[str]] = {}

        def _record_ranked(route_key: str, part_id: str, raw_hits: Sequence[Any]) -> None:
            coerced = [_coerce_hit(h, route_key) for h in raw_hits]
            route_counts[route_key] += len(coerced)
            for rank, hit in enumerate(coerced, start=1):
                if not hit.section_id:
                    continue
                rrf_scores[hit.section_id] = rrf_scores.get(hit.section_id, 0.0) + (
                    1.0 / (self._rrf_k + rank)
                )
                sr_key = (hit.section_id, route_key)
                prev_rank = best_rank_by_section_route.get(sr_key)
                if prev_rank is None or rank < prev_rank:
                    best_rank_by_section_route[sr_key] = rank
                matched_entries_by_section.setdefault(hit.section_id, []).append((rank, hit))
                sec_part_matches.setdefault(hit.section_id, set()).add(part_id)
                part_hits.setdefault(part_id, set()).add(hit.section_id)

        parts = list(requested_parts) or [RequestedPart(part_id="P1", query=original_query)]

        for part in parts:
            part_hits.setdefault(part.part_id, set())

            # (a) Scoped exact-identifier lookup.
            if self._exact_identifier_search is not None and part.exact_identifiers:
                try:
                    raw = await _invoke(
                        self._exact_identifier_search,
                        workspace_id,
                        part.exact_identifiers,
                        self._route_limit,
                    )
                    _record_ranked("exact", part.part_id, raw or ())
                except Exception as exc:  # noqa: BLE001 - isolate route outage as degraded=True
                    degraded_reasons.append(f"exact_outage:{type(exc).__name__}")

            queries_for_part: list[str] = [part.query]
            for variant in [*part.variants, *extra_variants]:
                clean = " ".join((variant or "").split())
                if clean and clean.casefold() not in {q.casefold() for q in queries_for_part}:
                    queries_for_part.append(clean)
                if len(queries_for_part) >= 5:  # primary + max 4 variants
                    break

            for q in queries_for_part:
                # (b) Section-heading FTS.
                if self._heading_fts_search is not None:
                    try:
                        raw = await _invoke(
                            self._heading_fts_search,
                            workspace_id,
                            q,
                            self._route_limit,
                        )
                        _record_ranked("heading", part.part_id, raw or ())
                    except Exception as exc:  # noqa: BLE001 - isolate route outage as degraded=True
                        degraded_reasons.append(f"heading_fts_outage:{type(exc).__name__}")

                # (c) Chunk lexical FTS.
                if self._chunk_fts_search is not None:
                    try:
                        raw = await _invoke(
                            self._chunk_fts_search,
                            workspace_id,
                            q,
                            self._route_limit,
                        )
                        _record_ranked("fts", part.part_id, raw or ())
                    except Exception as exc:  # noqa: BLE001 - isolate route outage as degraded=True
                        degraded_reasons.append(f"chunk_fts_outage:{type(exc).__name__}")

                # (c2) Layer-2 knowledge_units FTS (active units only; never NEEDS_REVIEW/REJECTED/HISTORICAL).
                if self._search_units_fts is not None:
                    try:
                        raw_units = await _invoke(
                            self._search_units_fts,
                            workspace_id,
                            user_id or "",
                            q,
                            self._route_limit,
                        )
                        unit_hits: list[CandidateHit] = []
                        for raw_unit in raw_units or ():
                            if not isinstance(raw_unit, Mapping):
                                continue
                            norm_unit = _normalize_matched_unit(raw_unit)
                            if norm_unit is None:
                                continue
                            sec_id = raw_unit.get("section_id")
                            if not sec_id:
                                continue
                            sec_id_str = str(sec_id)
                            sec_matched_units.setdefault(sec_id_str, []).append(norm_unit)
                            unit_hits.append(
                                CandidateHit(
                                    section_id=sec_id_str,
                                    item_id=str(raw_unit.get("item_id") or ""),
                                    score=float(
                                        raw_unit.get("fts_score", raw_unit.get("score", 0.0))
                                    ),
                                    route="units",
                                    chunk_id=None,
                                    text=norm_unit["exact_text"],
                                    heading_display=str(raw_unit.get("heading_display") or ""),
                                    metadata={
                                        "unit_id": norm_unit["unit_id"],
                                        "unit_type": norm_unit["unit_type"],
                                    },
                                )
                            )
                        _record_ranked("units", part.part_id, unit_hits)
                    except Exception as exc:  # noqa: BLE001 - isolate route outage as degraded=True
                        degraded_reasons.append(f"units_fts_outage:{type(exc).__name__}")

                # (c3) Measured summary FTS hints ONLY — NEVER store summary text as citable evidence.
                if self._summary_fts_search is not None:
                    try:
                        raw_summaries = await _invoke(
                            self._summary_fts_search,
                            workspace_id,
                            q,
                            self._route_limit,
                        )
                        summary_hits: list[CandidateHit] = []
                        for raw_sum in raw_summaries or ():
                            if isinstance(raw_sum, CandidateHit):
                                sec_id_str = raw_sum.section_id
                                item_id_str = raw_sum.item_id
                                sum_score = raw_sum.score
                                sum_heading = raw_sum.heading_display
                                sum_meta = dict(raw_sum.metadata)
                            elif isinstance(raw_sum, Mapping):
                                sec_id_str = str(raw_sum.get("section_id") or "")
                                item_id_str = str(raw_sum.get("item_id") or "")
                                sum_score = float(raw_sum.get("score", 0.0))
                                sum_heading = str(raw_sum.get("heading_display") or "")
                                sum_meta = dict(raw_sum.get("metadata") or {})
                            else:
                                continue
                            if not sec_id_str:
                                continue
                            sum_meta["is_summary_hint"] = True
                            summary_hits.append(
                                CandidateHit(
                                    section_id=sec_id_str,
                                    item_id=item_id_str,
                                    score=sum_score,
                                    route="summary",
                                    chunk_id=None,
                                    text="",  # Strictly forbid summary text as passage/citation evidence.
                                    heading_display=sum_heading,
                                    metadata=sum_meta,
                                )
                            )
                        _record_ranked("summary", part.part_id, summary_hits)
                    except Exception as exc:  # noqa: BLE001 - isolate route outage as degraded=True
                        degraded_reasons.append(f"summary_fts_outage:{type(exc).__name__}")

                # (d) Qdrant dense child-chunk search.
                if self._embed_query is not None and self._qdrant_search is not None:
                    vector: Sequence[float] | None = None
                    try:
                        vector = await _invoke(self._embed_query, q)
                    except EmbeddingCompatibilityError:
                        raise
                    except Exception as exc:  # noqa: BLE001 - isolate embedding outage as degraded=True
                        degraded_reasons.append(f"embedding_outage:{type(exc).__name__}")

                    if vector is not None:
                        try:
                            raw = await _invoke(
                                self._qdrant_search,
                                workspace_id,
                                vector,
                                self._route_limit,
                            )
                            _record_ranked("dense", part.part_id, raw or ())
                        except Exception as exc:  # noqa: BLE001 - isolate Qdrant outage as degraded=True
                            degraded_reasons.append(f"qdrant_outage:{type(exc).__name__}")

        # Reciprocal Rank Fusion ordering (strictly rank-based).
        fused_ids = sorted(
            rrf_scores.keys(),
            key=lambda sid: (-rrf_scores[sid], sid),
        )
        route_counts["fused"] = len(fused_ids)

        pool_ids = fused_ids[: self._rerank_candidate_pool_size]

        # Order matched hits per section by rank and passage preference.
        matched_hits_by_section: dict[str, list[CandidateHit]] = {
            sid: [hit for _, hit in sorted(entries, key=_hit_sort_key)]
            for sid, entries in matched_entries_by_section.items()
        }
        pool_hits: list[CandidateHit] = [
            _select_best_hit(matched_entries_by_section[sid]) for sid in pool_ids
        ]

        # Batch-fetch child passage text BEFORE reranking for any blank-text chunk hits.
        if self._fetch_chunks_by_ids is not None and pool_hits:
            chunk_ids_to_fetch: list[str] = []
            seen_cids: set[str] = set()
            for hit in pool_hits:
                if not hit.text.strip() and hit.chunk_id and hit.chunk_id not in seen_cids:
                    chunk_ids_to_fetch.append(hit.chunk_id)
                    seen_cids.add(hit.chunk_id)
                elif not hit.text.strip():
                    for alt in matched_hits_by_section.get(hit.section_id, ()):
                        if not alt.text.strip() and alt.chunk_id and alt.chunk_id not in seen_cids:
                            chunk_ids_to_fetch.append(alt.chunk_id)
                            seen_cids.add(alt.chunk_id)
                            break
            if chunk_ids_to_fetch:
                try:
                    raw_chunks = await _invoke(
                        self._fetch_chunks_by_ids,
                        workspace_id,
                        chunk_ids_to_fetch,
                    )
                    chunk_text_map = _normalize_chunk_text_map(raw_chunks)
                    if chunk_text_map:
                        hydrated_entries: dict[str, list[tuple[int, CandidateHit]]] = {}
                        for sid in pool_ids:
                            new_entries: list[tuple[int, CandidateHit]] = []
                            for rank, hit in matched_entries_by_section[sid]:
                                if not hit.text.strip() and hit.chunk_id in chunk_text_map:
                                    hydrated_meta = dict(hit.metadata)
                                    hydrated_meta["hydrated_from_chunk"] = True
                                    hit = CandidateHit(
                                        section_id=hit.section_id,
                                        item_id=hit.item_id,
                                        score=hit.score,
                                        route=hit.route,
                                        chunk_id=hit.chunk_id,
                                        text=chunk_text_map[hit.chunk_id],
                                        heading_display=hit.heading_display,
                                        metadata=hydrated_meta,
                                    )
                                new_entries.append((rank, hit))
                            hydrated_entries[sid] = new_entries
                            matched_entries_by_section[sid] = new_entries
                            matched_hits_by_section[sid] = [
                                h for _, h in sorted(new_entries, key=_hit_sort_key)
                            ]
                        pool_hits = [
                            _select_best_hit(hydrated_entries[sid]) for sid in pool_ids
                        ]
                except Exception as exc:  # noqa: BLE001 - isolate chunk fetch outage as degraded=True
                    degraded_reasons.append(f"chunk_fetch_outage:{type(exc).__name__}")

        # Resolve summary-only hints (or blank-text hits after chunk hydration) back to parent source text
        # before reranking, caching prefetched sections so no section is fetched twice.
        prefetched_sections: dict[str, AuthoritativeSection | Mapping[str, Any]] = {}
        if self._rerank is not None and pool_hits:
            resolve_ids: list[str] = []
            for hit in pool_hits:
                if hit.text.strip():
                    continue
                if hit.route == "summary" or self._fetch_chunks_by_ids is not None:
                    resolve_ids.append(hit.section_id)
            if resolve_ids:
                try:
                    raw_prefetched = await _invoke(
                        self._fetch_active_sections_by_ids,
                        workspace_id,
                        resolve_ids,
                    )
                    for sec in raw_prefetched or ():
                        sec_id = (
                            sec.section_id
                            if isinstance(sec, AuthoritativeSection)
                            else str(sec["section_id"])
                        )
                        prefetched_sections[sec_id] = sec
                except Exception as exc:  # noqa: BLE001 - isolate PG prefetch outage as degraded=True
                    degraded_reasons.append(f"section_fetch_outage:{type(exc).__name__}")

            resolved_pool_hits: list[CandidateHit] = []
            for hit in pool_hits:
                if not hit.text.strip() and hit.section_id in prefetched_sections:
                    parent_sec = prefetched_sections[hit.section_id]
                    parent_text = (
                        parent_sec.exact_text
                        if isinstance(parent_sec, AuthoritativeSection)
                        else str(parent_sec.get("exact_text") or parent_sec.get("text") or "")
                    )
                    parent_heading = (
                        parent_sec.heading_display
                        if isinstance(parent_sec, AuthoritativeSection)
                        else str(parent_sec.get("heading_display") or "")
                    )
                    meta = dict(hit.metadata)
                    meta["resolved_from_parent"] = True
                    meta["has_passage_text"] = bool(parent_text.strip())
                    resolved_pool_hits.append(
                        CandidateHit(
                            section_id=hit.section_id,
                            item_id=hit.item_id,
                            score=hit.score,
                            route=hit.route,
                            chunk_id=hit.chunk_id,
                            text=parent_text,
                            heading_display=hit.heading_display or parent_heading,
                            metadata=meta,
                        )
                    )
                elif not hit.text.strip():
                    meta = dict(hit.metadata)
                    meta["has_passage_text"] = False
                    meta["text_missing"] = True
                    resolved_pool_hits.append(
                        CandidateHit(
                            section_id=hit.section_id,
                            item_id=hit.item_id,
                            score=hit.score,
                            route=hit.route,
                            chunk_id=hit.chunk_id,
                            text="",
                            heading_display=hit.heading_display,
                            metadata=meta,
                        )
                    )
                else:
                    meta = dict(hit.metadata)
                    meta["has_passage_text"] = True
                    resolved_pool_hits.append(
                        CandidateHit(
                            section_id=hit.section_id,
                            item_id=hit.item_id,
                            score=hit.score,
                            route=hit.route,
                            chunk_id=hit.chunk_id,
                            text=hit.text,
                            heading_display=hit.heading_display,
                            metadata=meta,
                        )
                    )
            pool_hits = resolved_pool_hits

        ordered_ids: list[str] = list(pool_ids)
        score_map: dict[str, float] = {sid: rrf_scores[sid] for sid in pool_ids}

        # Cross-encoder rerank over bounded pool.
        if self._rerank is not None and pool_hits:
            try:
                reranked_raw = await _invoke(self._rerank, original_query, pool_hits)
                scored_pairs: list[tuple[str, float]] = []
                for entry in reranked_raw or ():
                    if isinstance(entry, Mapping):
                        idx = int(entry["index"])
                        score = float(entry["score"])
                    else:
                        idx, score = int(entry[0]), float(entry[1])
                    if 0 <= idx < len(pool_hits):
                        scored_pairs.append((pool_hits[idx].section_id, score))
                if scored_pairs:
                    scored_pairs.sort(key=lambda pair: (-pair[1], pair[0]))
                    route_counts["reranked"] = len(scored_pairs)
                    if self._rerank_relevance_threshold is not None:
                        passing = [
                            pair
                            for pair in scored_pairs
                            if pair[1] >= self._rerank_relevance_threshold
                        ]
                        ordered_ids = [sid for sid, _ in passing]
                        score_map = {sid: sc for sid, sc in passing}
                    else:
                        ordered_ids = [sid for sid, _ in scored_pairs]
                        score_map = {sid: sc for sid, sc in scored_pairs}
            except Exception as exc:  # noqa: BLE001 - isolate rerank outage as degraded=True
                degraded_reasons.append(f"rerank_outage:{type(exc).__name__}")

        # Single authoritative batch parent-section fetch (NO N+1).
        selected_sections: list[AuthoritativeSection] = []
        if ordered_ids:
            by_id: dict[str, AuthoritativeSection | Mapping[str, Any]] = dict(prefetched_sections)
            missing_ids = [sid for sid in ordered_ids if sid not in by_id]
            if missing_ids:
                try:
                    raw_sections = await _invoke(
                        self._fetch_active_sections_by_ids,
                        workspace_id,
                        missing_ids,
                    )
                except Exception as exc:  # noqa: BLE001 - isolate PG batch fetch outage as degraded=True
                    degraded_reasons.append(f"section_fetch_outage:{type(exc).__name__}")
                    raw_sections = ()

                for sec in raw_sections or ():
                    sid = sec.section_id if isinstance(sec, AuthoritativeSection) else str(sec["section_id"])
                    by_id[sid] = sec

            used_tokens = 0
            for sid in ordered_ids:
                if len(selected_sections) >= self._max_evidence_sections:
                    break
                raw_sec = by_id.get(sid)
                if raw_sec is None:
                    continue
                coerced = _coerce_section(
                    raw_sec,
                    score=score_map.get(sid, 0.0),
                    matched_part_ids=tuple(sorted(sec_part_matches.get(sid, set()))),
                    matched_units=sec_matched_units.get(sid, ()),
                    tokenizer=self._tokenizer,
                )
                remaining_tokens = self._max_evidence_tokens - used_tokens
                if coerced.token_count > self._max_evidence_tokens and (
                    not selected_sections or remaining_tokens > 0
                ):
                    windowed = extract_bounded_source_window(
                        coerced,
                        matched_hits_by_section.get(sid, ()),
                        max_tokens=(self._max_evidence_tokens if not selected_sections else remaining_tokens),
                        tokenizer=self._tokenizer,
                    )
                    if windowed is None:
                        continue
                    coerced = windowed
                elif selected_sections and used_tokens + coerced.token_count > self._max_evidence_tokens:
                    continue
                elif not selected_sections and coerced.token_count > self._max_evidence_tokens:
                    continue
                selected_sections.append(coerced)
                used_tokens += coerced.token_count

        route_counts["selected"] = len(selected_sections)
        degraded = len(degraded_reasons) > 0
        # Deduplicate degraded reasons preserving order.
        unique_reasons = list(dict.fromkeys(degraded_reasons))
        selected_id_set = {s.section_id for s in selected_sections}
        part_section_ids = {
            pid: tuple(sorted(sids & selected_id_set))
            for pid, sids in part_hits.items()
        }

        return RetrievalResult(
            sections=tuple(selected_sections),
            route_counts=route_counts,
            degraded=degraded,
            degraded_reason=("; ".join(unique_reasons) if unique_reasons else None),
            part_section_ids=part_section_ids,
        )


__all__ = [
    "AuthoritativeSection",
    "CandidateHit",
    "EmbeddingCompatibilityError",
    "RetrievalResult",
    "SourceRetriever",
    "extract_bounded_source_window",
]
