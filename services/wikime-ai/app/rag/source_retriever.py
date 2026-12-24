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
        exact_identifier_search: Callable[[str, Sequence[str], int], Any] | None = None,
        heading_fts_search: Callable[[str, str, int], Any] | None = None,
        chunk_fts_search: Callable[[str, str, int], Any] | None = None,
        search_units_fts: Callable[[str, str, str, int], Any] | None = None,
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
        self._exact_identifier_search = exact_identifier_search
        self._heading_fts_search = heading_fts_search
        self._chunk_fts_search = chunk_fts_search
        self._search_units_fts = search_units_fts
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
        degraded_reasons: list[str] = []

        # RRF accumulator per section_id.
        rrf_scores: dict[str, float] = {}
        best_hit: dict[str, CandidateHit] = {}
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
                prev = best_hit.get(hit.section_id)
                if prev is None or hit.score > prev.score:
                    best_hit[hit.section_id] = hit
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

        # Reciprocal Rank Fusion ordering.
        fused_ids = sorted(
            rrf_scores.keys(),
            key=lambda sid: (-rrf_scores[sid], sid),
        )
        route_counts["fused"] = len(fused_ids)

        pool_ids = fused_ids[: self._rerank_candidate_pool_size]
        pool_hits = [best_hit[sid] for sid in pool_ids]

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
            try:
                raw_sections = await _invoke(
                    self._fetch_active_sections_by_ids,
                    workspace_id,
                    ordered_ids,
                )
            except Exception as exc:  # noqa: BLE001 - isolate PG batch fetch outage as degraded=True
                degraded_reasons.append(f"section_fetch_outage:{type(exc).__name__}")
                raw_sections = ()

            by_id: dict[str, AuthoritativeSection | Mapping[str, Any]] = {}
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
                if selected_sections and used_tokens + coerced.token_count > self._max_evidence_tokens:
                    continue
                if not selected_sections and coerced.token_count > self._max_evidence_tokens:
                    # Respect strict token budget even on first section.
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
]
