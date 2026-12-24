"""Pure async Stage 1 indexer orchestrator for ``INGEST_SOURCE_INDEX`` (V1_053).

Zero LLM calls. Responsible for:
- Exact SHA-256, normalized content hash, and approximate fingerprint computation.
- Exact-duplicate short-circuit with zero duplicate vectors written.
- Honest partial-extraction handling (indexes readable pages, sets
  ``is_partial_source=True``, returns ``source_state="needs_review"`` with
  ``reasons=["PARTIAL_EXTRACTION"]`` and exact ``unreadable_pages``).
- Never merging sibling sources (processes strictly one source per invocation).
- Strict PG <-> Qdrant parity verification (fails loudly with ``PARITY_CHECK_FAILED``).
"""

from __future__ import annotations

import hashlib
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from typing import Any, Literal

from app.ingestion.section_builder import (
    SectionBuildResult,
    build_sections_and_structural_units,
)

try:
    from wikime_db.hashing import compute_approx_fingerprint as _db_approx_fingerprint
    from wikime_db.hashing import compute_exact_source_sha256 as _db_exact_sha256
except ImportError:  # pragma: no cover - fallback when wikime_db is not on sys.path
    _db_approx_fingerprint = None
    _db_exact_sha256 = None

ExtractionCompleteness = Literal["complete", "partial", "failed"]
SourceState = Literal["received", "source_searchable", "organizing", "needs_review", "failed"]


def compute_exact_sha256(text: str) -> str:
    """Compute lowercase SHA-256 hex digest of exact UTF-8 source text."""
    if _db_exact_sha256 is not None:
        return _db_exact_sha256(text)
    if not isinstance(text, str):
        raise TypeError(f"text must be str, got {type(text).__name__}")
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def compute_approx_fingerprint(text: str) -> str:
    """Compute SHA-256 fingerprint of trimmed, whitespace-collapsed, casefolded text."""
    if _db_approx_fingerprint is not None:
        return _db_approx_fingerprint(text)
    if text is not None and not isinstance(text, str):
        raise TypeError(f"text must be str, got {type(text).__name__}")
    normalized = " ".join((text or "").strip().split()).casefold()
    return hashlib.sha256(normalized.encode("utf-8")).hexdigest()


def compute_normalized_content_hash(text: str) -> str:
    """Compute canonical normalized content hash matching ``app.conflicts.rules``."""
    return compute_approx_fingerprint(text)


@dataclass(frozen=True, slots=True)
class SourceHashes:
    """Deterministic identity hashes for a single source document."""

    exact_sha256: str
    normalized_content_hash: str
    approx_fingerprint: str


def compute_source_hashes(source_text: str) -> SourceHashes:
    """Return exact, normalized, and approximate hashes for ``source_text``."""
    exact = compute_exact_sha256(source_text)
    normalized = compute_normalized_content_hash(source_text)
    approx = compute_approx_fingerprint(source_text)
    return SourceHashes(
        exact_sha256=exact,
        normalized_content_hash=normalized,
        approx_fingerprint=approx,
    )


@dataclass(frozen=True, slots=True)
class Stage1IndexRequest:
    """Single-source input payload for ``INGEST_SOURCE_INDEX``."""

    source_id: str
    source_text: str
    document_title: str | None = None
    file_extension: str | None = None
    extraction_completeness: ExtractionCompleteness = "complete"
    unreadable_pages: tuple[int, ...] = ()
    extracted_page_count: int | None = None
    page_map: tuple[dict[str, Any], ...] | None = None
    batch_id: str | None = None
    origin_type: str | None = None
    attributed_author: str | None = None
    metadata: dict[str, Any] = field(default_factory=dict)


@dataclass(frozen=True, slots=True)
class Stage1PersistPayload:
    """Validated Stage 1 artifact passed to injected persistence/vector callbacks."""

    request: Stage1IndexRequest
    hashes: SourceHashes
    build_result: SectionBuildResult
    is_partial_source: bool
    unreadable_pages: tuple[int, ...]


@dataclass(frozen=True, slots=True)
class ParityCheckOutcome:
    """Structured parity verification outcome between Postgres and Qdrant."""

    ok: bool
    details: dict[str, Any] = field(default_factory=dict)


@dataclass(frozen=True, slots=True)
class Stage1IndexResult:
    """Result returned by :meth:`Stage1SourceIndexer.index_source`."""

    source_id: str
    status: str
    source_state: SourceState
    enrichment_status: str
    exact_sha256: str
    normalized_content_hash: str
    approx_fingerprint: str
    is_partial_source: bool
    unreadable_pages: tuple[int, ...]
    reasons: list[str]
    section_count: int
    structural_unit_count: int
    vector_count: int
    enqueue_enrichment: bool
    duplicate_of_id: str | None = None
    parity_ok: bool | None = None
    parity_details: dict[str, Any] = field(default_factory=dict)
    sections: tuple[dict[str, Any], ...] = ()
    structural_units: tuple[dict[str, Any], ...] = ()
    batch_id: str | None = None
    persistence_ref: Any | None = None


DuplicateLookupFn = Callable[[str, str], Awaitable[Any]]
PersistStage1Fn = Callable[[Stage1PersistPayload], Awaitable[Any]]
PublishVectorsFn = Callable[[Stage1PersistPayload, Any], Awaitable[int]]
CheckParityFn = Callable[[Stage1PersistPayload, Any, int], Awaitable[ParityCheckOutcome | dict[str, Any] | bool]]


def _extract_duplicate_id(match: Any) -> str | None:
    if isinstance(match, str):
        return match
    if isinstance(match, dict):
        for key in ("id", "source_id", "item_id", "source_revision_id"):
            val = match.get(key)
            if val is not None:
                return str(val)
    return None


def _normalize_parity_outcome(raw: ParityCheckOutcome | dict[str, Any] | bool) -> ParityCheckOutcome:
    if isinstance(raw, ParityCheckOutcome):
        return raw
    if isinstance(raw, bool):
        return ParityCheckOutcome(ok=raw)
    if isinstance(raw, dict):
        return ParityCheckOutcome(ok=bool(raw.get("ok")), details=dict(raw))
    return ParityCheckOutcome(ok=bool(raw))


class Stage1SourceIndexer:
    """Zero-LLM orchestrator for single-source Stage 1 indexing and parity gating."""

    def __init__(
        self,
        *,
        find_exact_duplicate: DuplicateLookupFn | None = None,
        persist_stage1: PersistStage1Fn | None = None,
        publish_vectors: PublishVectorsFn | None = None,
        check_parity: CheckParityFn | None = None,
    ) -> None:
        self._find_exact_duplicate = find_exact_duplicate
        self._persist_stage1 = persist_stage1
        self._publish_vectors = publish_vectors
        self._check_parity = check_parity

    async def index_source(self, request: Stage1IndexRequest) -> Stage1IndexResult:
        """Index one source independently without calling any LLM or merging siblings."""
        hashes = compute_source_hashes(request.source_text)
        unreadable = tuple(int(p) for p in request.unreadable_pages)

        # Failed extraction (e.g., all-scanned image-only PDF): honest needs_review, zero vectors
        if request.extraction_completeness == "failed":
            reasons = ["EXTRACTION_FAILED"]
            error_code = request.metadata.get("error_code")
            if error_code:
                reasons.append(str(error_code))
            return Stage1IndexResult(
                source_id=request.source_id,
                status="needs_review",
                source_state="needs_review",
                enrichment_status="skipped",
                exact_sha256=hashes.exact_sha256,
                normalized_content_hash=hashes.normalized_content_hash,
                approx_fingerprint=hashes.approx_fingerprint,
                is_partial_source=bool(unreadable),
                unreadable_pages=unreadable,
                reasons=reasons,
                section_count=0,
                structural_unit_count=0,
                vector_count=0,
                enqueue_enrichment=False,
                batch_id=request.batch_id,
            )

        # Exact-duplicate gate: zero duplicate vectors ever written
        if self._find_exact_duplicate is not None:
            dup_match = await self._find_exact_duplicate(
                hashes.exact_sha256,
                hashes.normalized_content_hash,
            )
            if dup_match:
                return Stage1IndexResult(
                    source_id=request.source_id,
                    status="needs_review",
                    source_state="needs_review",
                    enrichment_status="skipped",
                    exact_sha256=hashes.exact_sha256,
                    normalized_content_hash=hashes.normalized_content_hash,
                    approx_fingerprint=hashes.approx_fingerprint,
                    is_partial_source=(request.extraction_completeness == "partial"),
                    unreadable_pages=unreadable,
                    reasons=["EXACT_DUPLICATE"],
                    section_count=0,
                    structural_unit_count=0,
                    vector_count=0,
                    enqueue_enrichment=False,
                    duplicate_of_id=_extract_duplicate_id(dup_match),
                    batch_id=request.batch_id,
                )

        # Pure deterministic section & structural unit extraction (0 LLM calls)
        build_result = build_sections_and_structural_units(
            request.source_text,
            document_title=request.document_title,
            file_extension=request.file_extension,
            page_map=request.page_map,
        )
        is_partial = request.extraction_completeness == "partial"

        payload = Stage1PersistPayload(
            request=request,
            hashes=hashes,
            build_result=build_result,
            is_partial_source=is_partial,
            unreadable_pages=unreadable,
        )

        persistence_ref: Any | None = None
        if self._persist_stage1 is not None:
            persistence_ref = await self._persist_stage1(payload)

        vector_count = 0
        if self._publish_vectors is not None:
            vector_count = int(await self._publish_vectors(payload, persistence_ref))

        # Loud parity gate
        parity_ok: bool | None = None
        parity_details: dict[str, Any] = {}
        if self._check_parity is not None:
            outcome = _normalize_parity_outcome(
                await self._check_parity(payload, persistence_ref, vector_count)
            )
            parity_ok = outcome.ok
            parity_details = dict(outcome.details)
            if not parity_ok:
                reasons = ["PARITY_CHECK_FAILED"]
                if is_partial:
                    reasons.append("PARTIAL_EXTRACTION")
                return Stage1IndexResult(
                    source_id=request.source_id,
                    status="failed",
                    source_state="failed",
                    enrichment_status="failed",
                    exact_sha256=hashes.exact_sha256,
                    normalized_content_hash=hashes.normalized_content_hash,
                    approx_fingerprint=hashes.approx_fingerprint,
                    is_partial_source=is_partial,
                    unreadable_pages=unreadable,
                    reasons=reasons,
                    section_count=len(build_result.sections),
                    structural_unit_count=len(build_result.structural_units),
                    vector_count=vector_count,
                    enqueue_enrichment=False,
                    parity_ok=False,
                    parity_details=parity_details,
                    sections=build_result.sections,
                    structural_units=build_result.structural_units,
                    batch_id=request.batch_id,
                    persistence_ref=persistence_ref,
                )

        if is_partial:
            return Stage1IndexResult(
                source_id=request.source_id,
                status="needs_review",
                source_state="needs_review",
                enrichment_status="skipped",
                exact_sha256=hashes.exact_sha256,
                normalized_content_hash=hashes.normalized_content_hash,
                approx_fingerprint=hashes.approx_fingerprint,
                is_partial_source=True,
                unreadable_pages=unreadable,
                reasons=["PARTIAL_EXTRACTION"],
                section_count=len(build_result.sections),
                structural_unit_count=len(build_result.structural_units),
                vector_count=vector_count,
                enqueue_enrichment=False,
                parity_ok=parity_ok,
                parity_details=parity_details,
                sections=build_result.sections,
                structural_units=build_result.structural_units,
                batch_id=request.batch_id,
                persistence_ref=persistence_ref,
            )

        return Stage1IndexResult(
            source_id=request.source_id,
            status="indexed",
            source_state="source_searchable",
            enrichment_status="pending",
            exact_sha256=hashes.exact_sha256,
            normalized_content_hash=hashes.normalized_content_hash,
            approx_fingerprint=hashes.approx_fingerprint,
            is_partial_source=False,
            unreadable_pages=(),
            reasons=[],
            section_count=len(build_result.sections),
            structural_unit_count=len(build_result.structural_units),
            vector_count=vector_count,
            enqueue_enrichment=True,
            parity_ok=parity_ok,
            parity_details=parity_details,
            sections=build_result.sections,
            structural_units=build_result.structural_units,
            batch_id=request.batch_id,
            persistence_ref=persistence_ref,
        )


__all__ = [
    "ExtractionCompleteness",
    "ParityCheckOutcome",
    "SourceHashes",
    "SourceState",
    "Stage1IndexRequest",
    "Stage1IndexResult",
    "Stage1PersistPayload",
    "Stage1SourceIndexer",
    "compute_approx_fingerprint",
    "compute_exact_sha256",
    "compute_normalized_content_hash",
    "compute_source_hashes",
]
