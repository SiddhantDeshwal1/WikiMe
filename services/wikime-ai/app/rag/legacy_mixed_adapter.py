"""Phase 12 Stage 12.1 (`P12.S1.T2`–`T3`) verified legacy baseline adapter & mixed-corpus merger.

Implements:
- `LegacyChunkVerificationStore`: narrow protocol matching `verify_indexed_chunks`
  against PostgreSQL `memory_chunks` joined with active `items` and `item_versions`.
- `AdaptedMixedCandidate`: unified candidate DTO carrying honest provenance tags
  (`"legacy_baseline_file"`, `"legacy_reconstructed"`, `"v2_authoritative"`),
  `is_legacy`, and `has_exact_span`.
- `LegacyBaselineChunkAdapter`: validates PG-verified legacy `memory_chunks` rows
  (tenant scope, `INDEXED` non-deleted active version, non-empty `chunk_text`, valid
  numeric `chunk_index`, consistent `item_id`/`item_version_id`, and non-fabricated
  spans) and rejects unverified, deleted, wrong-version, empty-text, or fabricated
  candidates.
- `verify_legacy_citation_for_release`: release-gate verification helper ensuring
  unverified, deleted, wrong-version, empty, fabricated-span, or unsupported legacy
  citations can never pass verification.
- `merge_mixed_corpus_candidates`: deduplicates v2 and verified legacy candidates
  strictly by `(item_version_id, chunk_index)` (preferring `v2_authoritative` when
  a memory has been upgraded), labels provenance honestly, and keeps file-baseline
  memories discoverable alongside v2 memories.
"""

from __future__ import annotations

import inspect
import uuid
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Literal, Protocol, runtime_checkable

from app.extraction.deterministic_support import (
    _extract_numeric_tokens,
    _identifier_supported_in_evidence,
    _numeric_token_supported,
    extract_identifiers,
)
from app.rag.v2_retriever import V2RetrievedCandidate

ProvenanceQualityTag = Literal[
    "legacy_baseline_file",
    "legacy_reconstructed",
    "v2_authoritative",
]

_FILE_EXTENSIONS: frozenset[str] = frozenset(
    {
        ".pdf",
        ".docx",
        ".doc",
        ".pptx",
        ".ppt",
        ".xlsx",
        ".xls",
        ".csv",
        ".rtf",
        ".odt",
        ".epub",
        ".txt",
        ".md",
        ".markdown",
    }
)


@runtime_checkable
class LegacyChunkVerificationStore(Protocol):
    """Narrow PostgreSQL verification store matching MemoriesRepository.verify_indexed_chunks."""

    async def verify_indexed_chunks(
        self,
        *,
        workspace_id: uuid.UUID | str,
        user_id: uuid.UUID | str,
        chunk_ids: Sequence[uuid.UUID | str] = (),
        item_version_ids: Sequence[uuid.UUID | str] = (),
    ) -> list[dict[str, Any]]:
        ...


@dataclass(slots=True, frozen=True)
class AdaptedMixedCandidate:
    """Unified mixed-corpus retrieval candidate with explicit provenance honesty."""

    chunk_id: str
    item_id: str
    item_version_id: str
    chunk_index: int
    title: str
    exact_text: str
    retrieval_text: str
    provenance_quality: ProvenanceQualityTag
    is_legacy: bool
    has_exact_span: bool
    build_id: str | None = None
    source_revision_id: str | None = None
    char_start: int | None = None
    char_end: int | None = None
    source_spans: list[dict[str, Any]] = field(default_factory=list)
    filename: str | None = None
    upload_source_id: str | None = None
    source_url: str | None = None
    page_number: int | None = None
    section_heading: str | None = None
    section_heading_path: list[str] = field(default_factory=list)
    contextual_prefix: str = ""
    token_count: int = 0
    rrf_score: float = 0.0
    best_rank: int = 10_000
    workspace_id: str | None = None
    user_id: str | None = None
    verified_against_pg: bool = True
    lifecycle_status: str = "INDEXED"
    version_status: str = "INDEXED"
    current_version_id: str | None = None
    deleted_at: Any | None = None

    @property
    def chunk_text(self) -> str:
        """Primary retrieval text for downstream rerankers and evidence packing."""
        return self.retrieval_text or self.exact_text

    @property
    def dedup_key(self) -> tuple[str, int]:
        """Canonical `(item_version_id, chunk_index)` deduplication key."""
        return (self.item_version_id, self.chunk_index)


async def _maybe_await(value: Any) -> Any:
    if inspect.isawaitable(value):
        return await value
    return value


def _clean_str(value: Any) -> str | None:
    if value is None:
        return None
    text = str(value).strip()
    return text or None


def _is_valid_non_bool_int(value: Any, *, min_value: int = 0) -> bool:
    return isinstance(value, int) and not isinstance(value, bool) and value >= min_value


def _is_legacy_file_row(row: Mapping[str, Any]) -> bool:
    source_kind = (_clean_str(row.get("source_kind")) or "").lower()
    if source_kind == "file":
        return True
    if _clean_str(row.get("upload_source_id")) is not None and source_kind != "pasted_text":
        return True
    filename = _clean_str(
        row.get("source_filename")
        or row.get("original_filename")
        or row.get("filename")
    )
    return bool(
        filename
        and Path(filename).suffix.lower() in _FILE_EXTENSIONS
        and source_kind != "pasted_text"
    )


def _validate_legacy_row_integrity(
    row: Mapping[str, Any],
    *,
    expected_workspace_id: str | None = None,
    expected_user_id: str | None = None,
) -> tuple[bool, str | None]:
    """Validate strict tenant, active-version, text, index, and span integrity."""
    if row.get("verified_against_pg") is False or row.get("is_verified") is False:
        return (False, "unverified_row")

    row_ws = _clean_str(row.get("workspace_id"))
    if expected_workspace_id is not None and row_ws is not None and row_ws != expected_workspace_id:
        return (False, "workspace_mismatch")

    row_uid = _clean_str(row.get("user_id"))
    if expected_user_id is not None and row_uid is not None and row_uid != expected_user_id:
        return (False, "user_mismatch")

    if row.get("deleted_at") is not None or row.get("item_deleted_at") is not None:
        return (False, "deleted_item")

    lifecycle = _clean_str(row.get("lifecycle_status") or row.get("item_lifecycle_status"))
    if lifecycle is not None and lifecycle.upper() != "INDEXED":
        return (False, f"invalid_lifecycle:{lifecycle}")

    ver_status = _clean_str(row.get("version_status") or row.get("item_version_status"))
    if ver_status is not None and ver_status.upper() != "INDEXED":
        return (False, f"invalid_version_status:{ver_status}")

    chunk_id = _clean_str(row.get("chunk_id") or row.get("id"))
    item_id = _clean_str(row.get("item_id"))
    item_version_id = _clean_str(row.get("item_version_id"))
    if not chunk_id or not item_id or not item_version_id:
        return (False, "missing_required_identity")

    current_version_id = _clean_str(row.get("current_version_id"))
    if current_version_id is not None and current_version_id != item_version_id:
        return (False, "wrong_version")

    expected_item_id = _clean_str(row.get("expected_item_id"))
    if expected_item_id is not None and expected_item_id != item_id:
        return (False, "item_id_mismatch")

    raw_chunk_index = row.get("chunk_index")
    if not _is_valid_non_bool_int(raw_chunk_index, min_value=0):
        return (False, "invalid_chunk_index")

    chunk_text = row.get("chunk_text")
    if chunk_text is None:
        chunk_text = row.get("exact_text")
    if not isinstance(chunk_text, str) or not chunk_text.strip():
        return (False, "empty_chunk_text")

    char_start = row.get("char_start")
    char_end = row.get("char_end")
    if (char_start is None) != (char_end is None):
        return (False, "fabricated_partial_span")

    if char_start is not None and char_end is not None:
        if not _is_valid_non_bool_int(char_start, min_value=0) or not _is_valid_non_bool_int(
            char_end, min_value=1
        ):
            return (False, "fabricated_non_numeric_span")
        if char_start >= char_end:
            return (False, "fabricated_inverted_span")

        source_doc_text = row.get("source_text")
        if isinstance(source_doc_text, str):
            if char_end > len(source_doc_text):
                return (False, "fabricated_out_of_bounds_span")
            if source_doc_text[char_start:char_end] != chunk_text and chunk_text not in source_doc_text:
                return (False, "fabricated_mismatched_span_text")

    if row.get("has_exact_span") is True and (char_start is None or char_end is None):
        raw_spans = row.get("source_spans")
        if not isinstance(raw_spans, Sequence) or isinstance(raw_spans, (str, bytes)) or not raw_spans:
            return (False, "fabricated_span_flag")

    raw_spans = row.get("source_spans")
    if raw_spans is not None:
        if not isinstance(raw_spans, Sequence) or isinstance(raw_spans, (str, bytes)):
            return (False, "invalid_source_spans_type")
        for span in raw_spans:
            if not isinstance(span, Mapping):
                return (False, "invalid_source_span_entry")
            s_start = span.get("start", span.get("char_start"))
            s_end = span.get("end", span.get("char_end"))
            if not _is_valid_non_bool_int(s_start, min_value=0) or not _is_valid_non_bool_int(
                s_end, min_value=1
            ) or s_start >= s_end:
                return (False, "fabricated_source_span_offsets")
            quotation = span.get("quotation", span.get("text"))
            if isinstance(quotation, str):
                if len(quotation) != (s_end - s_start):
                    return (False, "fabricated_source_span_length")
                if quotation not in chunk_text:
                    return (False, "fabricated_source_span_quotation")

    return (True, None)


def _adapt_single_legacy_row(
    row: Mapping[str, Any],
    *,
    expected_workspace_id: str | None = None,
    expected_user_id: str | None = None,
    score_override: tuple[float, int] | None = None,
) -> AdaptedMixedCandidate | None:
    ok, _ = _validate_legacy_row_integrity(
        row,
        expected_workspace_id=expected_workspace_id,
        expected_user_id=expected_user_id,
    )
    if not ok:
        return None

    chunk_id = str(_clean_str(row.get("chunk_id") or row.get("id")))
    item_id = str(_clean_str(row.get("item_id")))
    item_version_id = str(_clean_str(row.get("item_version_id")))
    chunk_index = int(row["chunk_index"])

    raw_text = row.get("chunk_text")
    if raw_text is None:
        raw_text = row.get("exact_text")
    exact_text = str(raw_text)

    char_start = row.get("char_start")
    char_end = row.get("char_end")
    has_exact_span = char_start is not None and char_end is not None

    is_file = _is_legacy_file_row(row)
    provenance_quality: ProvenanceQualityTag = (
        "legacy_baseline_file" if is_file else "legacy_reconstructed"
    )

    title = str(row.get("item_title") or row.get("title") or "")
    filename = _clean_str(
        row.get("source_filename")
        or row.get("original_filename")
        or row.get("filename")
    )
    section_heading = _clean_str(row.get("section_heading"))
    heading_path = [section_heading] if section_heading else []

    raw_spans = row.get("source_spans")
    source_spans = (
        [dict(s) for s in raw_spans if isinstance(s, Mapping)]
        if isinstance(raw_spans, Sequence) and not isinstance(raw_spans, (str, bytes))
        else []
    )

    rrf_score = float(score_override[0]) if score_override is not None else float(row.get("rrf_score") or 0.0)
    best_rank = int(score_override[1]) if score_override is not None else int(row.get("best_rank") or 10_000)

    raw_token_count = row.get("token_count")
    token_count = (
        int(raw_token_count)
        if _is_valid_non_bool_int(raw_token_count, min_value=0)
        else 0
    )

    raw_page_number = row.get("page_number")
    page_number = (
        int(raw_page_number)
        if _is_valid_non_bool_int(raw_page_number, min_value=0)
        else None
    )

    return AdaptedMixedCandidate(
        chunk_id=chunk_id,
        item_id=item_id,
        item_version_id=item_version_id,
        chunk_index=chunk_index,
        title=title,
        exact_text=exact_text,
        retrieval_text=exact_text,
        provenance_quality=provenance_quality,
        is_legacy=True,
        has_exact_span=has_exact_span,
        build_id=None,
        source_revision_id=None,
        char_start=int(char_start) if char_start is not None else None,
        char_end=int(char_end) if char_end is not None else None,
        source_spans=source_spans,
        filename=filename,
        upload_source_id=_clean_str(row.get("upload_source_id")),
        source_url=_clean_str(row.get("source_url")),
        page_number=page_number,
        section_heading=section_heading,
        section_heading_path=heading_path,
        contextual_prefix="",
        token_count=token_count,
        rrf_score=rrf_score,
        best_rank=best_rank,
        workspace_id=_clean_str(row.get("workspace_id")) or expected_workspace_id,
        user_id=_clean_str(row.get("user_id")) or expected_user_id,
        verified_against_pg=True,
        lifecycle_status=str(_clean_str(row.get("lifecycle_status")) or "INDEXED"),
        version_status=str(_clean_str(row.get("version_status")) or "INDEXED"),
        current_version_id=_clean_str(row.get("current_version_id")) or item_version_id,
        deleted_at=None,
    )


def adapt_v2_candidate(candidate: V2RetrievedCandidate | AdaptedMixedCandidate | Mapping[str, Any]) -> AdaptedMixedCandidate:
    """Convert a PG-verified v2 candidate into AdaptedMixedCandidate labeled `v2_authoritative`."""
    if isinstance(candidate, AdaptedMixedCandidate):
        if not candidate.is_legacy and candidate.provenance_quality == "v2_authoritative":
            return candidate
        return AdaptedMixedCandidate(
            chunk_id=candidate.chunk_id,
            item_id=candidate.item_id,
            item_version_id=candidate.item_version_id,
            chunk_index=candidate.chunk_index,
            title=candidate.title,
            exact_text=candidate.exact_text,
            retrieval_text=candidate.retrieval_text,
            provenance_quality="v2_authoritative",
            is_legacy=False,
            has_exact_span=candidate.has_exact_span or bool(candidate.source_spans),
            build_id=candidate.build_id,
            source_revision_id=candidate.source_revision_id,
            char_start=candidate.char_start,
            char_end=candidate.char_end,
            source_spans=list(candidate.source_spans),
            filename=candidate.filename,
            upload_source_id=candidate.upload_source_id,
            source_url=candidate.source_url,
            page_number=candidate.page_number,
            section_heading=candidate.section_heading,
            section_heading_path=list(candidate.section_heading_path),
            contextual_prefix=candidate.contextual_prefix,
            token_count=candidate.token_count,
            rrf_score=candidate.rrf_score,
            best_rank=candidate.best_rank,
            workspace_id=candidate.workspace_id,
            user_id=candidate.user_id,
            verified_against_pg=candidate.verified_against_pg,
            lifecycle_status=candidate.lifecycle_status,
            version_status=candidate.version_status,
            current_version_id=candidate.current_version_id,
            deleted_at=candidate.deleted_at,
        )

    if isinstance(candidate, V2RetrievedCandidate):
        return AdaptedMixedCandidate(
            chunk_id=candidate.chunk_id,
            item_id=candidate.item_id,
            item_version_id=candidate.item_version_id,
            chunk_index=candidate.chunk_index,
            title=candidate.title,
            exact_text=candidate.exact_text,
            retrieval_text=candidate.retrieval_text or candidate.exact_text,
            provenance_quality="v2_authoritative",
            is_legacy=False,
            has_exact_span=bool(candidate.source_spans),
            build_id=candidate.build_id,
            source_revision_id=candidate.source_revision_id,
            source_spans=[dict(s) for s in candidate.source_spans],
            filename=candidate.filename,
            upload_source_id=candidate.upload_source_id,
            source_url=candidate.source_url,
            section_heading_path=list(candidate.section_heading_path),
            contextual_prefix=candidate.contextual_prefix,
            token_count=candidate.exact_token_count or candidate.retrieval_token_count,
            rrf_score=candidate.rrf_score,
            best_rank=candidate.best_rank,
            verified_against_pg=True,
        )

    if isinstance(candidate, Mapping):
        exact_text = str(candidate.get("exact_text") or candidate.get("chunk_text") or "")
        retrieval_text = str(candidate.get("retrieval_text") or exact_text)
        raw_spans = candidate.get("source_spans") or []
        spans = [dict(s) for s in raw_spans if isinstance(s, Mapping)]
        return AdaptedMixedCandidate(
            chunk_id=str(candidate.get("chunk_id") or candidate.get("id") or ""),
            item_id=str(candidate.get("item_id") or ""),
            item_version_id=str(candidate.get("item_version_id") or ""),
            chunk_index=int(candidate["chunk_index"]),
            title=str(candidate.get("title") or candidate.get("item_title") or ""),
            exact_text=exact_text,
            retrieval_text=retrieval_text,
            provenance_quality="v2_authoritative",
            is_legacy=False,
            has_exact_span=bool(spans),
            build_id=_clean_str(candidate.get("build_id")),
            source_revision_id=_clean_str(candidate.get("source_revision_id")),
            source_spans=spans,
            filename=_clean_str(candidate.get("filename") or candidate.get("source_filename")),
            upload_source_id=_clean_str(candidate.get("upload_source_id")),
            source_url=_clean_str(candidate.get("source_url")),
            section_heading_path=[str(h) for h in candidate.get("section_heading_path", ())],
            contextual_prefix=str(candidate.get("contextual_prefix") or ""),
            token_count=int(candidate.get("exact_token_count") or candidate.get("token_count") or 0),
            rrf_score=float(candidate.get("rrf_score") or 0.0),
            best_rank=int(candidate.get("best_rank") or 10_000),
            workspace_id=_clean_str(candidate.get("workspace_id")),
            user_id=_clean_str(candidate.get("user_id")),
            verified_against_pg=bool(candidate.get("verified_against_pg", True)),
            current_version_id=_clean_str(candidate.get("current_version_id")),
        )

    raise TypeError(f"Unsupported v2 candidate type: {type(candidate).__name__}")


class LegacyBaselineChunkAdapter:
    """Verified baseline adapter for legacy v1 `memory_chunks` rows."""

    def __init__(
        self,
        memory_store: LegacyChunkVerificationStore | None = None,
    ) -> None:
        self._memory_store = memory_store

    def adapt_verified_rows(
        self,
        rows: Sequence[Mapping[str, Any]],
        *,
        workspace_id: uuid.UUID | str | None = None,
        user_id: uuid.UUID | str | None = None,
        scores_by_chunk_id: Mapping[str, tuple[float, int]] | None = None,
        scores_by_version_chunk: Mapping[tuple[str, int], tuple[float, int]] | None = None,
    ) -> list[AdaptedMixedCandidate]:
        """Strictly validate PG rows and adapt only verified legacy chunks."""
        ws_id = _clean_str(workspace_id)
        uid = _clean_str(user_id)
        adapted: list[AdaptedMixedCandidate] = []
        seen: set[tuple[str, int]] = set()

        for row in rows:
            cid = _clean_str(row.get("chunk_id") or row.get("id"))
            ver_id = _clean_str(row.get("item_version_id"))
            raw_idx = row.get("chunk_index")

            score_override: tuple[float, int] | None = None
            if cid and scores_by_chunk_id and cid in scores_by_chunk_id:
                score_override = scores_by_chunk_id[cid]
            elif (
                ver_id
                and _is_valid_non_bool_int(raw_idx, min_value=0)
                and scores_by_version_chunk
                and (ver_id, int(raw_idx)) in scores_by_version_chunk
            ):
                score_override = scores_by_version_chunk[(ver_id, int(raw_idx))]

            candidate = _adapt_single_legacy_row(
                row,
                expected_workspace_id=ws_id,
                expected_user_id=uid,
                score_override=score_override,
            )
            if candidate is None:
                continue
            if candidate.dedup_key in seen:
                continue
            seen.add(candidate.dedup_key)
            adapted.append(candidate)

        return adapted

    async def verify_and_adapt(
        self,
        *,
        workspace_id: uuid.UUID | str,
        user_id: uuid.UUID | str,
        raw_candidates: Sequence[Mapping[str, Any]],
    ) -> list[AdaptedMixedCandidate]:
        """Verify candidate IDs strictly against PG `verify_indexed_chunks` and adapt."""
        if self._memory_store is None:
            raise ValueError(
                "LegacyBaselineChunkAdapter requires memory_store for verify_and_adapt."
            )

        ws_id = str(workspace_id)
        uid = str(user_id)
        chunk_ids: list[str] = []
        item_version_ids: list[str] = []
        scores_by_chunk_id: dict[str, tuple[float, int]] = {}
        scores_by_version_chunk: dict[tuple[str, int], tuple[float, int]] = {}

        for cand in raw_candidates:
            cid = _clean_str(cand.get("chunk_id") or cand.get("id"))
            ver_id = _clean_str(cand.get("item_version_id"))
            raw_idx = cand.get("chunk_index")
            score = (
                float(cand.get("rrf_score") or 0.0),
                int(cand.get("best_rank") or 10_000),
            )
            if cid:
                chunk_ids.append(cid)
                scores_by_chunk_id[cid] = score
            if ver_id:
                item_version_ids.append(ver_id)
                if _is_valid_non_bool_int(raw_idx, min_value=0):
                    scores_by_version_chunk[(ver_id, int(raw_idx))] = score

        if not chunk_ids and not item_version_ids:
            return []

        verified_rows = await _maybe_await(
            self._memory_store.verify_indexed_chunks(
                workspace_id=ws_id,
                user_id=uid,
                chunk_ids=chunk_ids,
                item_version_ids=item_version_ids,
            )
        )
        return self.adapt_verified_rows(
            verified_rows,
            workspace_id=ws_id,
            user_id=uid,
            scores_by_chunk_id=scores_by_chunk_id,
            scores_by_version_chunk=scores_by_version_chunk,
        )


def _candidate_to_mapping(
    candidate: AdaptedMixedCandidate | Mapping[str, Any],
) -> dict[str, Any]:
    if isinstance(candidate, AdaptedMixedCandidate):
        return {
            "chunk_id": candidate.chunk_id,
            "item_id": candidate.item_id,
            "item_version_id": candidate.item_version_id,
            "chunk_index": candidate.chunk_index,
            "exact_text": candidate.exact_text,
            "chunk_text": candidate.exact_text,
            "char_start": candidate.char_start,
            "char_end": candidate.char_end,
            "has_exact_span": candidate.has_exact_span,
            "source_spans": candidate.source_spans,
            "workspace_id": candidate.workspace_id,
            "user_id": candidate.user_id,
            "verified_against_pg": candidate.verified_against_pg,
            "lifecycle_status": candidate.lifecycle_status,
            "version_status": candidate.version_status,
            "current_version_id": candidate.current_version_id,
            "deleted_at": candidate.deleted_at,
        }
    return dict(candidate)


def verify_legacy_citation_for_release(
    candidate: AdaptedMixedCandidate | Mapping[str, Any],
    *,
    claim_text: str | None = None,
    quoted_span: str | None = None,
    verified_chunk_rows: Sequence[Mapping[str, Any]] | None = None,
    expected_workspace_id: uuid.UUID | str | None = None,
    expected_user_id: uuid.UUID | str | None = None,
) -> bool:
    """Strictly verify a legacy citation before release; reject unverified or fabricated claims."""
    if candidate is None:
        return False

    row = _candidate_to_mapping(candidate)
    ws_id = _clean_str(expected_workspace_id)
    uid = _clean_str(expected_user_id)

    ok, _ = _validate_legacy_row_integrity(
        row,
        expected_workspace_id=ws_id,
        expected_user_id=uid,
    )
    if not ok:
        return False

    exact_text = str(row.get("exact_text") or row.get("chunk_text") or "")

    if verified_chunk_rows is not None:
        cid = _clean_str(row.get("chunk_id") or row.get("id"))
        ver_id = _clean_str(row.get("item_version_id"))
        c_idx = row.get("chunk_index")
        matched_row: Mapping[str, Any] | None = None
        for pg_row in verified_chunk_rows:
            pg_cid = _clean_str(pg_row.get("chunk_id") or pg_row.get("id"))
            pg_ver = _clean_str(pg_row.get("item_version_id"))
            pg_idx = pg_row.get("chunk_index")
            if (cid and pg_cid == cid) or (
                ver_id and pg_ver == ver_id and pg_idx == c_idx
            ):
                matched_row = pg_row
                break

        if matched_row is None:
            return False

        pg_ok, _ = _validate_legacy_row_integrity(
            matched_row,
            expected_workspace_id=ws_id,
            expected_user_id=uid,
        )
        if not pg_ok:
            return False

        if _clean_str(matched_row.get("item_id")) != _clean_str(row.get("item_id")):
            return False
        if _clean_str(matched_row.get("item_version_id")) != ver_id:
            return False

        pg_text = str(
            matched_row.get("chunk_text") or matched_row.get("exact_text") or ""
        )
        if pg_text != exact_text:
            return False

    if quoted_span is not None:
        if not isinstance(quoted_span, str) or not quoted_span.strip():
            return False
        if quoted_span not in exact_text:
            return False

    if claim_text is not None:
        if not isinstance(claim_text, str) or not claim_text.strip():
            return False
        evidence_lower = exact_text.casefold()
        evidence_num_tokens = _extract_numeric_tokens(exact_text)
        for ident in extract_identifiers(claim_text):
            if not _identifier_supported_in_evidence(ident, exact_text, evidence_lower):
                return False
        for num_tok in _extract_numeric_tokens(claim_text):
            if not _numeric_token_supported(num_tok, evidence_num_tokens):
                return False

    return True


def merge_mixed_corpus_candidates(
    v2_candidates: Sequence[V2RetrievedCandidate | AdaptedMixedCandidate | Mapping[str, Any]],
    legacy_candidates: Sequence[AdaptedMixedCandidate | Mapping[str, Any]],
    *,
    max_total: int = 80,
    expected_workspace_id: uuid.UUID | str | None = None,
    expected_user_id: uuid.UUID | str | None = None,
) -> list[AdaptedMixedCandidate]:
    """Merge v2 and verified legacy candidates, deduplicating by `(item_version_id, chunk_index)`."""
    if isinstance(max_total, bool) or int(max_total) < 1:
        raise ValueError("max_total must be a positive integer.")

    ws_id = _clean_str(expected_workspace_id)
    uid = _clean_str(expected_user_id)
    by_key: dict[tuple[str, int], AdaptedMixedCandidate] = {}

    for raw_v2 in v2_candidates:
        cand = adapt_v2_candidate(raw_v2)
        if not cand.chunk_id or not cand.item_id or not cand.item_version_id:
            continue
        if not cand.exact_text.strip():
            continue
        if cand.deleted_at is not None:
            continue
        key = cand.dedup_key
        existing = by_key.get(key)
        if existing is None or (cand.rrf_score, -cand.best_rank) > (
            existing.rrf_score,
            -existing.best_rank,
        ):
            by_key[key] = cand

    for raw_legacy in legacy_candidates:
        if isinstance(raw_legacy, AdaptedMixedCandidate):
            if not raw_legacy.is_legacy:
                cand = adapt_v2_candidate(raw_legacy)
                key = cand.dedup_key
                if key not in by_key:
                    by_key[key] = cand
                continue
            if not verify_legacy_citation_for_release(
                raw_legacy,
                expected_workspace_id=ws_id,
                expected_user_id=uid,
            ):
                continue
            cand = raw_legacy
        elif isinstance(raw_legacy, Mapping):
            adapted = _adapt_single_legacy_row(
                raw_legacy,
                expected_workspace_id=ws_id,
                expected_user_id=uid,
            )
            if adapted is None:
                continue
            cand = adapted
        else:
            continue

        key = cand.dedup_key
        existing = by_key.get(key)
        # Always prefer v2 authoritative build over legacy adapter for the same (item_version_id, chunk_index).
        if existing is not None and not existing.is_legacy:
            continue
        if existing is None or (cand.rrf_score, -cand.best_rank) > (
            existing.rrf_score,
            -existing.best_rank,
        ):
            by_key[key] = cand

    merged = sorted(
        by_key.values(),
        key=lambda c: (
            -c.rrf_score,
            c.best_rank,
            0 if not c.is_legacy else 1,
            c.item_version_id,
            c.chunk_index,
        ),
    )
    return merged[: int(max_total)]


__all__ = [
    "AdaptedMixedCandidate",
    "LegacyBaselineChunkAdapter",
    "LegacyChunkVerificationStore",
    "ProvenanceQualityTag",
    "adapt_v2_candidate",
    "merge_mixed_corpus_candidates",
    "verify_legacy_citation_for_release",
]
