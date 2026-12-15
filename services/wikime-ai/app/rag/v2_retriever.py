"""Stage 8.1 (`P08.S1.T1`–`P08.S1.T5`) V2 hybrid retriever with PG verification and RRF fusion.

Implements bounded multi-route evidence retrieval over v2 Knowledge Index Builds:
- `P08.S1.T1`: Bounded multi-variant dense chunk search + PG dual-tsvector FTS.
- `P08.S1.T2`: Exact & case-folded identifier lookup (`knowledge_chunk_identifiers`).
- `P08.S1.T3`: Summary-to-child routing (summary vectors nominate documents only;
  child chunks fetched via bounded dense + lexical child search without mapping
  summaries to chunk 0 or exposing summary text as chunk evidence).
- `P08.S1.T4`: Canonical build/source/chunk deduplication and deterministic RRF fusion
  (`k=60`) with route rank, matched route, variant, and subquestion coverage tracking.
- `P08.S1.T5`: Authoritative PostgreSQL chunk verification before exposing any text
  downstream, single bounded overfetch pass on stale-vector crowding, and explicit
  historical assertion lookup strictly gated on historical `time_scope`.
"""

from __future__ import annotations

import asyncio
import inspect
import re
import uuid
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any, Protocol, runtime_checkable

from wikime_db.contracts import QueryPlan
from wikime_db.embedding_fingerprint import EmbeddingFingerprint
from wikime_db.tags import normalize_tags
from wikime_db.vector_store import VectorIndex, VectorSearchHit

from app.config import embedding_fingerprint_from_settings, settings
from app.nvidia.protocols import EmbeddingModel
from app.rag.query_planner import extract_deterministic_exact_terms

ROUTE_DENSE_CHUNK = "dense_chunk"
ROUTE_FTS = "fts"
ROUTE_EXACT_IDENTIFIER = "exact_identifier"
ROUTE_SUMMARY_CHILD_DENSE = "summary_child_dense"
ROUTE_SUMMARY_CHILD_LEXICAL = "summary_child_lexical"

_CURRENT_TIME_SCOPES = frozenset(
    {"", "current", "active", "latest", "now", "present", "today", "current_only"}
)
_HISTORICAL_SCOPE_KEYWORD_RE = re.compile(
    r"(?<![a-z0-9])(?:historical|history|past|previous|previously|prior|former|"
    r"formerly|earlier|superseded|old|archived|timeline|evolution|originally|"
    r"changelog|all[-_ ]time|before)(?![a-z0-9])",
    flags=re.IGNORECASE,
)
_YEAR_OR_RANGE_RE = re.compile(r"\b(?:19|20)\d{2}\b")
_TOKEN_RE = re.compile(r"[A-Za-z0-9_.-]+|[^\W\d_]+", flags=re.UNICODE)
_STOPWORDS = frozenset(
    {
        "a",
        "an",
        "and",
        "are",
        "as",
        "at",
        "be",
        "been",
        "by",
        "did",
        "do",
        "does",
        "for",
        "from",
        "how",
        "in",
        "is",
        "it",
        "of",
        "on",
        "or",
        "that",
        "the",
        "this",
        "to",
        "was",
        "were",
        "what",
        "when",
        "where",
        "which",
        "who",
        "why",
        "with",
    }
)


class EmbeddingCompatibilityError(RuntimeError):
    """Raised fail-closed when active build embedding fingerprints are missing or incompatible."""

    def __init__(
        self,
        message: str,
        *,
        code: str = "EMBEDDING_INCOMPATIBLE",
        details: Mapping[str, Any] | None = None,
    ) -> None:
        super().__init__(message)
        self.code: str = code
        self.details: dict[str, Any] = dict(details or {})


@runtime_checkable
class V2EvidenceRetrievalStore(Protocol):
    """Narrow PostgreSQL repository protocol for Stage 8 v2 retrieval and verification."""

    async def search_active_chunks_fts(
        self,
        *,
        workspace_id: uuid.UUID | str,
        user_id: uuid.UUID | str,
        query_text: str,
        limit: int = 40,
    ) -> list[dict[str, Any]]: ...

    async def search_exact_identifiers(
        self,
        *,
        workspace_id: uuid.UUID | str,
        user_id: uuid.UUID | str,
        terms: Sequence[str],
        limit: int = 20,
    ) -> list[dict[str, Any]]: ...

    async def search_child_chunks_for_versions(
        self,
        *,
        workspace_id: uuid.UUID | str,
        user_id: uuid.UUID | str,
        item_version_ids: Sequence[uuid.UUID | str],
        query_text: str = "",
        per_document_limit: int = 8,
        build_ids: Sequence[uuid.UUID | str] = (),
    ) -> list[dict[str, Any]]: ...

    async def verify_v2_chunks(
        self,
        *,
        workspace_id: uuid.UUID | str,
        user_id: uuid.UUID | str,
        chunk_ids: Sequence[uuid.UUID | str] = (),
        chunk_keys: Sequence[tuple[uuid.UUID | str, uuid.UUID | str, int]] = (),
    ) -> list[dict[str, Any]]: ...

    async def search_historical_assertions(
        self,
        *,
        workspace_id: uuid.UUID | str,
        user_id: uuid.UUID | str,
        query_text: str,
        terms: Sequence[str] = (),
        limit: int = 20,
    ) -> list[dict[str, Any]]: ...


@dataclass(slots=True, frozen=True)
class V2RetrievedCandidate:
    """Authoritative PG-verified v2 chunk candidate with deterministic RRF provenance."""

    chunk_id: str
    build_id: str | None
    item_id: str
    item_version_id: str
    source_revision_id: str | None
    chunk_index: int
    title: str
    exact_text: str
    contextual_prefix: str
    retrieval_text: str
    exact_token_count: int = 0
    retrieval_token_count: int = 0
    parent_block_id: str | None = None
    section_heading_path: list[str] = field(default_factory=list)
    source_spans: list[dict[str, Any]] = field(default_factory=list)
    filename: str | None = None
    upload_source_id: str | None = None
    source_url: str | None = None
    manifest_fingerprint: str | None = None
    rrf_score: float = 0.0
    best_rank: int = 10_000
    route_ranks: dict[str, int] = field(default_factory=dict)
    matched_routes: list[str] = field(default_factory=list)
    covered_subquestions: list[str] = field(default_factory=list)
    covered_variants: list[str] = field(default_factory=list)

    @property
    def chunk_text(self) -> str:
        """Primary retrieval text for downstream rerankers and context packing."""
        return self.retrieval_text or self.exact_text

    @property
    def canonical_identity(self) -> tuple[str, ...]:
        """Canonical build-scoped identity when present, otherwise version/chunk fallback."""
        if self.build_id and self.source_revision_id:
            return (self.build_id, self.source_revision_id, str(self.chunk_index))
        return ("chunk", self.chunk_id)


@dataclass(slots=True, frozen=True)
class HistoricalAssertionCandidate:
    """Superseded/historical assertion surfaced strictly for explicit historical queries."""

    assertion_id: str
    source_revision_id: str | None
    assertion_text: str
    assertion_kind: str = "fact"
    subject: str | None = None
    relation: str | None = None
    value: str | None = None
    polarity: str = "affirmative"
    explicit_time: str | None = None
    item_id: str | None = None
    item_version_id: str | None = None
    is_historical: bool = True
    assertion_status: str = "SUPERSEDED"
    created_at: datetime | str | None = None
    updated_at: datetime | str | None = None
    effective_from: datetime | str | None = None
    effective_to: datetime | str | None = None
    superseded_by_assertion_id: str | None = None
    source_title: str | None = None


@dataclass(slots=True)
class V2RetrievalDiagnostics:
    """Operational telemetry and ablation diagnostics for V2HybridRetriever."""

    variants_used: list[str] = field(default_factory=list)
    subquestions: list[str] = field(default_factory=list)
    exact_terms_used: list[str] = field(default_factory=list)
    time_scope: str = "current"
    historical_route_executed: bool = False
    dense_hits: int = 0
    fts_hits: int = 0
    identifier_hits: int = 0
    summary_hits: int = 0
    summary_child_dense_hits: int = 0
    summary_child_lexical_hits: int = 0
    summary_routing_doc_ids: list[str] = field(default_factory=list)
    fused_candidates_count: int = 0
    verified_candidates_count: int = 0
    stale_rejected_count: int = 0
    overfetch_attempted: bool = False
    overfetch_recovered_count: int = 0
    historical_assertions_count: int = 0
    enabled_routes: dict[str, bool] = field(default_factory=dict)


@dataclass(slots=True)
class V2RetrievalResult:
    """Combined active chunk candidates, optional historical assertions, and diagnostics."""

    candidates: list[V2RetrievedCandidate] = field(default_factory=list)
    historical_assertions: list[HistoricalAssertionCandidate] = field(default_factory=list)
    diagnostics: V2RetrievalDiagnostics = field(default_factory=V2RetrievalDiagnostics)


@dataclass(slots=True)
class _FusedStub:
    """Unverified candidate stub holding IDs and RRF metadata only (never payload text)."""

    identity: tuple[str, ...]
    chunk_id: str | None = None
    build_id: str | None = None
    source_revision_id: str | None = None
    item_id: str | None = None
    item_version_id: str | None = None
    chunk_index: int | None = None
    route_ranks: dict[str, int] = field(default_factory=dict)
    covered_variants: list[str] = field(default_factory=list)
    from_dense_chunk: bool = False


@dataclass(slots=True, frozen=True)
class _NominatedSummaryDoc:
    item_version_id: str
    build_id: str | None
    source_revision_id: str | None


@dataclass(slots=True)
class _VariantRouteOutput:
    variant: str
    dense_hits: list[VectorSearchHit] = field(default_factory=list)
    fts_rows: list[dict[str, Any]] = field(default_factory=list)
    identifier_rows: list[dict[str, Any]] = field(default_factory=list)
    exact_terms: list[str] = field(default_factory=list)
    summary_hits_count: int = 0
    nominated_docs: list[_NominatedSummaryDoc] = field(default_factory=list)
    summary_child_dense_lists: list[list[VectorSearchHit]] = field(default_factory=list)
    summary_child_lexical_rows: list[dict[str, Any]] = field(default_factory=list)


def _is_historical_time_scope(time_scope: str | None) -> bool:
    """Return True only when time_scope explicitly targets historical/past state."""
    if not time_scope or not time_scope.strip():
        return False
    normalized = time_scope.strip().lower()
    if normalized in _CURRENT_TIME_SCOPES:
        return False
    if _HISTORICAL_SCOPE_KEYWORD_RE.search(normalized):
        return True
    return bool(_YEAR_OR_RANGE_RE.search(normalized))


def _clean_id(value: Any) -> str | None:
    if value is None:
        return None
    text = str(value).strip()
    return text if text else None


def _clean_non_empty_list(items: Sequence[str], *, limit: int | None = None) -> list[str]:
    seen: set[str] = set()
    result: list[str] = []
    for raw in items:
        cleaned = (raw or "").strip()
        if not cleaned or cleaned in seen:
            continue
        seen.add(cleaned)
        result.append(cleaned)
        if limit is not None and len(result) >= limit:
            break
    return result


def _parse_chunk_index(raw: Any) -> int | None:
    if raw is None or isinstance(raw, bool):
        return None
    try:
        idx = int(raw)
    except (TypeError, ValueError):
        return None
    return idx if idx >= 0 else None


def _canonical_identity_from_fields(
    *,
    build_id: str | None,
    source_revision_id: str | None,
    chunk_index: int | None,
    chunk_id: str | None,
    item_version_id: str | None,
) -> tuple[str, ...] | None:
    if build_id and source_revision_id and chunk_index is not None:
        return ("build", build_id, source_revision_id, str(chunk_index))
    if chunk_id:
        return ("chunk", chunk_id)
    if item_version_id and chunk_index is not None:
        return ("version", item_version_id, str(chunk_index))
    return None


def _build_source_url(
    item_id: str,
    upload_source_id: str | None,
    canonical_url: Any = None,
) -> str | None:
    if upload_source_id:
        return f"/api/v1/memories/{item_id}/sources/{upload_source_id}"
    if canonical_url is not None and str(canonical_url).strip():
        return str(canonical_url).strip()
    return None


def _content_tokens(text: str) -> set[str]:
    tokens: set[str] = set()
    for match in _TOKEN_RE.finditer(text or ""):
        tok = match.group(0).strip(".,:;!?()[]{}").casefold()
        if len(tok) >= 2 and tok not in _STOPWORDS:
            tokens.add(tok)
    return tokens


def _matches_subquestion(
    subquestion: str,
    *,
    candidate_text: str,
    candidate_tokens: set[str],
    covered_variants: Sequence[str],
) -> bool:
    sq_exact = extract_deterministic_exact_terms(subquestion)
    cand_folded = candidate_text.casefold()
    exact_hits = sum(
        1 for term in sq_exact if term in candidate_text or term.casefold() in cand_folded
    )

    sq_tokens = _content_tokens(subquestion)
    token_hits = len(sq_tokens & candidate_tokens)

    if sq_exact and exact_hits >= 1 and (token_hits >= 1 or len(sq_tokens) <= 1):
        return True
    if sq_tokens and (
        token_hits >= min(2, len(sq_tokens))
        or (token_hits / len(sq_tokens)) >= 0.4
    ):
        return True

    # Fallback only when a non-empty retrieval variant closely mirrors the subquestion
    # and shares at least one content token with the candidate text.
    if token_hits >= 1:
        for variant in covered_variants:
            if variant.strip().casefold() == subquestion.strip().casefold():
                return True
    return False


def _accepts_kwarg(fn: Any, kwarg_name: str) -> bool:
    """Return True when callable accepts ``kwarg_name`` explicitly or via **kwargs."""
    try:
        sig = inspect.signature(fn)
    except (TypeError, ValueError):
        return False
    params = sig.parameters
    if any(p.kind == inspect.Parameter.VAR_KEYWORD for p in params.values()):
        return True
    return kwarg_name in params


def _detect_search_kwargs(vector_index: VectorIndex) -> tuple[bool, bool, bool]:
    """Inspect whether vector_index.search accepts build_id, source_revision_ids, and tags."""
    search_fn = getattr(vector_index, "search", None)
    return (
        _accepts_kwarg(search_fn, "build_id"),
        _accepts_kwarg(search_fn, "source_revision_ids"),
        _accepts_kwarg(search_fn, "tags"),
    )


def _row_matches_tenant(
    row: Mapping[str, Any],
    *,
    workspace_id: str,
    user_id: str,
) -> bool:
    row_ws = _clean_id(row.get("workspace_id"))
    row_uid = _clean_id(row.get("user_id"))
    if row_ws is not None and row_ws != workspace_id:
        return False
    if row_uid is not None and row_uid != user_id:
        return False
    build_state = _clean_id(row.get("build_state"))
    if build_state is not None and build_state.upper() != "ACTIVE":
        return False
    return row.get("deleted_at") is None and row.get("source_deleted_at") is None


class V2HybridRetriever:
    """Bounded multi-variant hybrid retriever with summary routing, RRF, and PG verification."""

    def __init__(
        self,
        *,
        embedding_model: EmbeddingModel,
        vector_index: VectorIndex,
        evidence_store: V2EvidenceRetrievalStore,
        embedding_model_name: str | None = None,
        max_retrieval_variants: int = settings.MAX_RETRIEVAL_VARIANTS,
        max_subquestions: int = settings.MAX_SUBQUESTIONS,
        dense_limit: int = settings.DENSE_CANDIDATES_PER_VARIANT,
        lexical_limit: int = settings.LEXICAL_CANDIDATES_PER_VARIANT,
        identifier_limit: int = settings.IDENTIFIER_CANDIDATES_PER_VARIANT,
        summary_limit: int = settings.SUMMARY_CANDIDATES_PER_VARIANT,
        child_limit_per_summary: int = settings.CHILD_CANDIDATES_PER_SUMMARY,
        rrf_k: int = settings.RRF_K,
        max_candidates: int = settings.MAX_RERANK_CANDIDATES,
        historical_limit: int = 20,
        min_verified_target: int = 5,
        dense_overfetch_factor: int = 1,
        overfetch_on_stale: bool = True,
        expected_embedding_fingerprint: EmbeddingFingerprint | None = None,
    ) -> None:
        self._embedding_model = embedding_model
        self._vector_index = vector_index
        self._evidence_store = evidence_store
        self._embedding_model_name = embedding_model_name
        if expected_embedding_fingerprint is not None:
            self._expected_embedding_fingerprint = expected_embedding_fingerprint
        else:
            vec_dim = getattr(vector_index, "dimension", None)
            resolved_dim = (
                int(vec_dim)
                if isinstance(vec_dim, int)
                and not isinstance(vec_dim, bool)
                and vec_dim > 0
                else settings.EMBEDDING_DIMENSION
            )
            resolved_model = (
                embedding_model_name.strip()
                if isinstance(embedding_model_name, str)
                and embedding_model_name.strip()
                else settings.EMBEDDING_MODEL
            )
            self._expected_embedding_fingerprint = embedding_fingerprint_from_settings(
                settings,
                model=resolved_model,
                model_version=resolved_model,
                dimension=resolved_dim,
            )

        self._max_dense_cap = int(settings.DENSE_CANDIDATES_PER_VARIANT)
        self._max_retrieval_variants = max(
            1, min(int(max_retrieval_variants), int(settings.MAX_RETRIEVAL_VARIANTS))
        )
        self._max_subquestions = max(
            1, min(int(max_subquestions), int(settings.MAX_SUBQUESTIONS))
        )
        self._dense_limit = max(1, min(int(dense_limit), self._max_dense_cap))
        self._lexical_limit = max(
            1, min(int(lexical_limit), int(settings.LEXICAL_CANDIDATES_PER_VARIANT))
        )
        self._identifier_limit = max(
            1, min(int(identifier_limit), int(settings.IDENTIFIER_CANDIDATES_PER_VARIANT))
        )
        self._summary_limit = max(
            1, min(int(summary_limit), int(settings.SUMMARY_CANDIDATES_PER_VARIANT))
        )
        self._child_limit_per_summary = max(
            1, min(int(child_limit_per_summary), int(settings.CHILD_CANDIDATES_PER_SUMMARY))
        )
        self._rrf_k = max(1, int(rrf_k))
        self._max_candidates = max(
            1, min(int(max_candidates), int(settings.MAX_RERANK_CANDIDATES))
        )
        self._historical_limit = max(1, int(historical_limit))
        self._min_verified_target = max(1, int(min_verified_target))
        self._dense_overfetch_factor = max(1, int(dense_overfetch_factor))
        self._overfetch_on_stale = bool(overfetch_on_stale)
        self._supports_build_id, self._supports_source_rev_ids, self._supports_tags = (
            _detect_search_kwargs(vector_index)
        )
        self._store_tag_support = {
            name: _accepts_kwarg(getattr(evidence_store, name, None), "required_tags")
            for name in (
                "search_active_chunks_fts",
                "search_exact_identifiers",
                "search_child_chunks_for_versions",
                "verify_v2_chunks",
            )
        }

    @property
    def expected_embedding_fingerprint(self) -> EmbeddingFingerprint:
        return self._expected_embedding_fingerprint

    async def _assert_embedding_compatibility(
        self,
        *,
        workspace_id: uuid.UUID | str,
        user_id: uuid.UUID | str,
    ) -> None:
        """Fail closed before any dense search if active builds lack or mismatch fingerprint."""
        list_fn = getattr(
            self._evidence_store, "list_active_build_embedding_fingerprints", None
        )
        if not callable(list_fn):
            return

        raw_groups = list_fn(workspace_id=workspace_id, user_id=user_id)
        if inspect.isawaitable(raw_groups):
            raw_groups = await raw_groups
        groups = list(raw_groups or [])
        if not groups:
            return

        expected = self._expected_embedding_fingerprint
        expected_gen = expected.generation_fingerprint
        mismatches: list[dict[str, Any]] = []
        missing_count = 0

        for group in groups:
            group_map = dict(group)
            actual_fp = _clean_id(group_map.get("embedding_fingerprint"))
            if actual_fp is None:
                missing_count += int(group_map.get("build_count") or 1)
                mismatches.append(
                    {
                        "embedding_fingerprint": None,
                        "build_count": int(group_map.get("build_count") or 1),
                        "sample_build_id": group_map.get("sample_build_id"),
                        "reason": "missing_fingerprint",
                    }
                )
                continue

            if actual_fp != expected_gen:
                diff_fields: list[str] = []
                manifest_embedding = group_map.get("manifest_embedding")
                if isinstance(manifest_embedding, Mapping):
                    try:
                        actual_obj = EmbeddingFingerprint.from_manifest_dict(
                            manifest_embedding
                        )
                        diff_fields = expected.differences(actual_obj)
                    except Exception:  # noqa: BLE001
                        diff_fields = []
                mismatches.append(
                    {
                        "embedding_fingerprint": actual_fp,
                        "build_count": int(group_map.get("build_count") or 1),
                        "sample_build_id": group_map.get("sample_build_id"),
                        "differing_fields": diff_fields,
                        "reason": "fingerprint_mismatch",
                    }
                )

        if mismatches:
            if missing_count > 0 and len(mismatches) == 1:
                reason_msg = (
                    "Active index build(s) are missing an embedding fingerprint "
                    f"(expected {expected.generation_label})."
                )
            else:
                diff_summary = sorted(
                    {
                        field
                        for item in mismatches
                        for field in item.get("differing_fields", ())
                    }
                )
                field_note = (
                    f" (differing fields: {', '.join(diff_summary)})"
                    if diff_summary
                    else ""
                )
                reason_msg = (
                    "Active index build embedding fingerprint does not match query "
                    f"configuration {expected.generation_label}{field_note}."
                )
            raise EmbeddingCompatibilityError(
                reason_msg,
                code="EMBEDDING_INCOMPATIBLE",
                details={
                    "expected_fingerprint": expected_gen,
                    "expected": expected.to_manifest_dict(),
                    "mismatches": mismatches,
                },
            )

    async def _search_summary_children_dense(
        self,
        *,
        query_vector: Sequence[float],
        workspace_id: uuid.UUID | str,
        user_id: uuid.UUID | str,
        doc: _NominatedSummaryDoc,
        required_tags: Sequence[str] = (),
    ) -> list[VectorSearchHit]:
        kwargs: dict[str, Any] = {
            "query_vector": query_vector,
            "workspace_id": workspace_id,
            "user_id": user_id,
            "limit": self._child_limit_per_summary,
            "vector_roles": ["chunk"],
            "status": "INDEXED",
        }
        if self._supports_build_id and doc.build_id is not None:
            kwargs["build_id"] = doc.build_id
        if self._supports_source_rev_ids and doc.source_revision_id is not None:
            kwargs["source_revision_ids"] = [doc.source_revision_id]
        if self._supports_tags and required_tags:
            kwargs["tags"] = list(required_tags)

        hits = await self._vector_index.search(**kwargs)
        filtered: list[VectorSearchHit] = []
        for hit in hits:
            payload = hit.payload or {}
            role = str(payload.get("vector_role") or "chunk").strip().lower()
            if role == "summary":
                continue
            hit_vid = _clean_id(payload.get("item_version_id"))
            hit_bid = _clean_id(payload.get("build_id"))
            if doc.build_id and hit_bid and hit_bid != doc.build_id:
                continue
            if hit_vid and hit_vid != doc.item_version_id:
                continue
            filtered.append(hit)
            if len(filtered) >= self._child_limit_per_summary:
                break
        return filtered

    async def _run_variant_routes(
        self,
        *,
        variant: str,
        variant_vector: Sequence[float] | None,
        workspace_id: uuid.UUID | str,
        user_id: uuid.UUID | str,
        plan_exact_terms: Sequence[str],
        dense_limit: int,
        enable_dense: bool,
        enable_lexical: bool,
        enable_identifier: bool,
        enable_summary_routing: bool,
        required_tags: Sequence[str] = (),
    ) -> _VariantRouteOutput:
        output = _VariantRouteOutput(variant=variant)

        # Combine QueryPlan exact terms + deterministic terms extracted from variant.
        variant_terms = _clean_non_empty_list(
            [*plan_exact_terms, *extract_deterministic_exact_terms(variant)]
        )
        output.exact_terms = variant_terms

        async def _empty_list() -> list[Any]:
            return []

        tag_hint_kwargs = (
            {"tags": list(required_tags)} if (self._supports_tags and required_tags) else {}
        )
        dense_coro = (
            self._vector_index.search(
                query_vector=variant_vector,
                workspace_id=workspace_id,
                user_id=user_id,
                limit=dense_limit,
                vector_roles=["chunk"],
                status="INDEXED",
                **tag_hint_kwargs,
            )
            if (enable_dense and variant_vector is not None)
            else _empty_list()
        )
        fts_tag_kwargs = (
            {"required_tags": list(required_tags)}
            if (required_tags and self._store_tag_support.get("search_active_chunks_fts"))
            else {}
        )
        fts_coro = (
            self._evidence_store.search_active_chunks_fts(
                workspace_id=workspace_id,
                user_id=user_id,
                query_text=variant,
                limit=self._lexical_limit,
                **fts_tag_kwargs,
            )
            if enable_lexical
            else _empty_list()
        )
        ident_tag_kwargs = (
            {"required_tags": list(required_tags)}
            if (required_tags and self._store_tag_support.get("search_exact_identifiers"))
            else {}
        )
        ident_coro = (
            self._evidence_store.search_exact_identifiers(
                workspace_id=workspace_id,
                user_id=user_id,
                terms=variant_terms,
                limit=self._identifier_limit,
                **ident_tag_kwargs,
            )
            if (enable_identifier and variant_terms)
            else _empty_list()
        )
        summary_coro = (
            self._vector_index.search(
                query_vector=variant_vector,
                workspace_id=workspace_id,
                user_id=user_id,
                limit=self._summary_limit,
                vector_roles=["summary"],
                status="INDEXED",
                **tag_hint_kwargs,
            )
            if (enable_summary_routing and variant_vector is not None)
            else _empty_list()
        )

        dense_hits, fts_rows, ident_rows, summary_hits = await asyncio.gather(
            dense_coro,
            fts_coro,
            ident_coro,
            summary_coro,
        )

        output.dense_hits = list(dense_hits)[:dense_limit]
        output.fts_rows = list(fts_rows)[: self._lexical_limit]
        output.identifier_rows = list(ident_rows)[: self._identifier_limit]

        # Summary-to-child routing: nominate documents only (never enter chunk fusion directly).
        if enable_summary_routing and variant_vector is not None and summary_hits:
            capped_summaries = list(summary_hits)[: self._summary_limit]
            output.summary_hits_count = len(capped_summaries)

            nominated: list[_NominatedSummaryDoc] = []
            seen_docs: set[tuple[str, str | None]] = set()
            for hit in capped_summaries:
                payload = hit.payload or {}
                role = str(payload.get("vector_role") or "summary").strip().lower()
                if role != "summary":
                    continue
                vid = _clean_id(payload.get("item_version_id"))
                if not vid:
                    continue
                bid = _clean_id(payload.get("build_id"))
                srid = _clean_id(payload.get("source_revision_id"))
                doc_key = (vid, bid)
                if doc_key in seen_docs:
                    continue
                seen_docs.add(doc_key)
                nominated.append(
                    _NominatedSummaryDoc(
                        item_version_id=vid,
                        build_id=bid,
                        source_revision_id=srid,
                    )
                )
                if len(nominated) >= self._summary_limit:
                    break

            output.nominated_docs = nominated
            if nominated:
                nominated_version_ids = _clean_non_empty_list(
                    [doc.item_version_id for doc in nominated]
                )
                nominated_build_ids = _clean_non_empty_list(
                    [doc.build_id for doc in nominated if doc.build_id is not None]
                )
                child_dense_coros = [
                    self._search_summary_children_dense(
                        query_vector=variant_vector,
                        workspace_id=workspace_id,
                        user_id=user_id,
                        doc=doc,
                        required_tags=required_tags,
                    )
                    for doc in nominated
                ]
                child_lex_tag_kwargs = (
                    {"required_tags": list(required_tags)}
                    if (
                        required_tags
                        and self._store_tag_support.get("search_child_chunks_for_versions")
                    )
                    else {}
                )
                child_lexical_coro = self._evidence_store.search_child_chunks_for_versions(
                    workspace_id=workspace_id,
                    user_id=user_id,
                    item_version_ids=nominated_version_ids,
                    build_ids=nominated_build_ids,
                    query_text=variant,
                    per_document_limit=self._child_limit_per_summary,
                    **child_lex_tag_kwargs,
                )
                gathered = await asyncio.gather(*child_dense_coros, child_lexical_coro)
                output.summary_child_dense_lists = [list(x) for x in gathered[:-1]]
                output.summary_child_lexical_rows = list(gathered[-1])

        return output

    def _register_route_hit(
        self,
        *,
        stubs: dict[tuple[str, ...], _FusedStub],
        aliases: dict[tuple[str, ...], tuple[str, ...]],
        seen_in_list: set[tuple[str, ...]],
        record: Mapping[str, Any],
        route_name: str,
        rank_counter: int,
        variant: str,
        is_vector_hit: bool,
    ) -> int:
        """Register one route hit into stubs without duplicate score inflation.

        Returns the updated rank counter for this route list.
        """
        role = str(record.get("vector_role") or "chunk").strip().lower()
        if role == "summary":
            return rank_counter

        chunk_id = _clean_id(record.get("chunk_id") or record.get("id"))
        build_id = _clean_id(record.get("build_id"))
        source_revision_id = _clean_id(record.get("source_revision_id"))
        item_id = _clean_id(record.get("item_id"))
        item_version_id = _clean_id(record.get("item_version_id"))
        chunk_index = _parse_chunk_index(record.get("chunk_index"))

        if is_vector_hit and role != "chunk":
            return rank_counter

        canonical = _canonical_identity_from_fields(
            build_id=build_id,
            source_revision_id=source_revision_id,
            chunk_index=chunk_index,
            chunk_id=chunk_id,
            item_version_id=item_version_id,
        )
        if canonical is None:
            return rank_counter

        # Resolve aliases so partial keys from different routes merge cleanly.
        possible_keys: list[tuple[str, ...]] = [canonical]
        if build_id and source_revision_id and chunk_index is not None:
            possible_keys.append(("build", build_id, source_revision_id, str(chunk_index)))
        if chunk_id:
            possible_keys.append(("chunk", chunk_id))
        if item_version_id and chunk_index is not None:
            possible_keys.append(("version", item_version_id, str(chunk_index)))

        target_key: tuple[str, ...] | None = None
        for key in possible_keys:
            if key in aliases:
                target_key = aliases[key]
                break
        if target_key is None:
            target_key = canonical

        if target_key in seen_in_list:
            return rank_counter
        seen_in_list.add(target_key)

        new_rank = rank_counter + 1
        stub = stubs.get(target_key)
        if stub is None:
            stub = _FusedStub(
                identity=target_key,
                chunk_id=chunk_id,
                build_id=build_id,
                source_revision_id=source_revision_id,
                item_id=item_id,
                item_version_id=item_version_id,
                chunk_index=chunk_index,
            )
            stubs[target_key] = stub
        else:
            if chunk_id and not stub.chunk_id:
                stub.chunk_id = chunk_id
            if build_id and not stub.build_id:
                stub.build_id = build_id
            if source_revision_id and not stub.source_revision_id:
                stub.source_revision_id = source_revision_id
            if item_id and not stub.item_id:
                stub.item_id = item_id
            if item_version_id and not stub.item_version_id:
                stub.item_version_id = item_version_id
            if chunk_index is not None and stub.chunk_index is None:
                stub.chunk_index = chunk_index

        if route_name == ROUTE_DENSE_CHUNK:
            stub.from_dense_chunk = True

        existing_rank = stub.route_ranks.get(route_name)
        if existing_rank is None or new_rank < existing_rank:
            stub.route_ranks[route_name] = new_rank

        if variant not in stub.covered_variants:
            stub.covered_variants.append(variant)

        for key in possible_keys:
            aliases[key] = target_key

        return new_rank

    def _fuse_variant_outputs(
        self,
        route_outputs: Sequence[_VariantRouteOutput],
    ) -> dict[tuple[str, ...], _FusedStub]:
        stubs: dict[tuple[str, ...], _FusedStub] = {}
        aliases: dict[tuple[str, ...], tuple[str, ...]] = {}

        for out in route_outputs:
            # 1. dense_chunk
            seen_dense: set[tuple[str, ...]] = set()
            dense_rank = 0
            for hit in out.dense_hits:
                dense_rank = self._register_route_hit(
                    stubs=stubs,
                    aliases=aliases,
                    seen_in_list=seen_dense,
                    record=hit.payload or {},
                    route_name=ROUTE_DENSE_CHUNK,
                    rank_counter=dense_rank,
                    variant=out.variant,
                    is_vector_hit=True,
                )

            # 2. fts
            seen_fts: set[tuple[str, ...]] = set()
            fts_rank = 0
            for row in out.fts_rows:
                fts_rank = self._register_route_hit(
                    stubs=stubs,
                    aliases=aliases,
                    seen_in_list=seen_fts,
                    record=row,
                    route_name=ROUTE_FTS,
                    rank_counter=fts_rank,
                    variant=out.variant,
                    is_vector_hit=False,
                )

            # 3. exact_identifier
            seen_ident: set[tuple[str, ...]] = set()
            ident_rank = 0
            for row in out.identifier_rows:
                ident_rank = self._register_route_hit(
                    stubs=stubs,
                    aliases=aliases,
                    seen_in_list=seen_ident,
                    record=row,
                    route_name=ROUTE_EXACT_IDENTIFIER,
                    rank_counter=ident_rank,
                    variant=out.variant,
                    is_vector_hit=False,
                )

            # 4. summary_child_dense (per nominated document, bounded <= 8 per doc)
            for child_hits in out.summary_child_dense_lists:
                seen_cd: set[tuple[str, ...]] = set()
                cd_rank = 0
                for hit in child_hits[: self._child_limit_per_summary]:
                    cd_rank = self._register_route_hit(
                        stubs=stubs,
                        aliases=aliases,
                        seen_in_list=seen_cd,
                        record=hit.payload or {},
                        route_name=ROUTE_SUMMARY_CHILD_DENSE,
                        rank_counter=cd_rank,
                        variant=out.variant,
                        is_vector_hit=True,
                    )

            # 5. summary_child_lexical (grouped per nominated document, bounded <= 8 per doc)
            by_doc_rows: dict[str, list[dict[str, Any]]] = {}
            for row in out.summary_child_lexical_rows:
                vid = _clean_id(row.get("item_version_id")) or "__unknown__"
                bucket = by_doc_rows.setdefault(vid, [])
                if len(bucket) < self._child_limit_per_summary:
                    bucket.append(row)

            for doc_rows in by_doc_rows.values():
                seen_cl: set[tuple[str, ...]] = set()
                cl_rank = 0
                for row in doc_rows:
                    cl_rank = self._register_route_hit(
                        stubs=stubs,
                        aliases=aliases,
                        seen_in_list=seen_cl,
                        record=row,
                        route_name=ROUTE_SUMMARY_CHILD_LEXICAL,
                        rank_counter=cl_rank,
                        variant=out.variant,
                        is_vector_hit=False,
                    )

        return stubs

    async def _verify_stubs_against_pg(
        self,
        *,
        stubs: Mapping[tuple[str, ...], _FusedStub],
        workspace_id: uuid.UUID | str,
        user_id: uuid.UUID | str,
        required_tags: Sequence[str] = (),
    ) -> tuple[list[tuple[_FusedStub, dict[str, Any]]], list[_FusedStub]]:
        if not stubs:
            return [], []

        ws_str = str(workspace_id)
        uid_str = str(user_id)

        chunk_ids: list[str] = []
        seen_cids: set[str] = set()
        chunk_keys: list[tuple[str, str, int]] = []
        seen_keys: set[tuple[str, str, int]] = set()

        for stub in stubs.values():
            if stub.chunk_id and stub.chunk_id not in seen_cids:
                seen_cids.add(stub.chunk_id)
                chunk_ids.append(stub.chunk_id)
            if (
                stub.build_id is not None
                and stub.source_revision_id is not None
                and stub.chunk_index is not None
            ):
                key = (stub.build_id, stub.source_revision_id, stub.chunk_index)
                if key not in seen_keys:
                    seen_keys.add(key)
                    chunk_keys.append(key)

        verify_tag_kwargs = (
            {"required_tags": list(required_tags)}
            if (required_tags and self._store_tag_support.get("verify_v2_chunks"))
            else {}
        )
        verified_rows = (
            await self._evidence_store.verify_v2_chunks(
                workspace_id=workspace_id,
                user_id=user_id,
                chunk_ids=chunk_ids,
                chunk_keys=chunk_keys,
                **verify_tag_kwargs,
            )
            if (chunk_ids or chunk_keys)
            else []
        )

        by_chunk_id: dict[str, dict[str, Any]] = {}
        by_chunk_key: dict[tuple[str, str, int], dict[str, Any]] = {}
        by_version_idx: dict[tuple[str, int], dict[str, Any]] = {}

        for row in verified_rows:
            if not _row_matches_tenant(row, workspace_id=ws_str, user_id=uid_str):
                continue
            cid = _clean_id(row.get("id") or row.get("chunk_id"))
            bid = _clean_id(row.get("build_id"))
            srid = _clean_id(row.get("source_revision_id"))
            vid = _clean_id(row.get("item_version_id"))
            cidx = _parse_chunk_index(row.get("chunk_index"))

            if cid:
                by_chunk_id[cid] = row
            if bid and srid and cidx is not None:
                by_chunk_key[(bid, srid, cidx)] = row
            if vid and cidx is not None:
                by_version_idx[(vid, cidx)] = row

        verified_pairs: list[tuple[_FusedStub, dict[str, Any]]] = []
        rejected_stubs: list[_FusedStub] = []

        for stub in stubs.values():
            matched: dict[str, Any] | None = None
            if stub.chunk_id and stub.chunk_id in by_chunk_id:
                matched = by_chunk_id[stub.chunk_id]
            elif (
                stub.build_id is not None
                and stub.source_revision_id is not None
                and stub.chunk_index is not None
                and (stub.build_id, stub.source_revision_id, stub.chunk_index) in by_chunk_key
            ):
                matched = by_chunk_key[
                    (stub.build_id, stub.source_revision_id, stub.chunk_index)
                ]
            elif (
                stub.build_id is None
                and stub.item_version_id is not None
                and stub.chunk_index is not None
                and (stub.item_version_id, stub.chunk_index) in by_version_idx
            ):
                matched = by_version_idx[(stub.item_version_id, stub.chunk_index)]

            if matched is None:
                rejected_stubs.append(stub)
            else:
                verified_pairs.append((stub, matched))

        return verified_pairs, rejected_stubs

    def _build_verified_candidates(
        self,
        verified_pairs: Sequence[tuple[_FusedStub, dict[str, Any]]],
        *,
        subquestions: Sequence[str],
        max_candidates: int,
    ) -> list[V2RetrievedCandidate]:
        # Merge any stubs that resolve to the exact same authoritative PG chunk identity.
        merged_by_pg_key: dict[tuple[str, ...], tuple[_FusedStub, dict[str, Any]]] = {}
        for stub, row in verified_pairs:
            cid = _clean_id(row.get("id") or row.get("chunk_id")) or ""
            bid = _clean_id(row.get("build_id"))
            srid = _clean_id(row.get("source_revision_id"))
            vid = _clean_id(row.get("item_version_id")) or ""
            cidx = _parse_chunk_index(row.get("chunk_index"))
            resolved_idx = 0 if cidx is None else cidx
            pg_key = _canonical_identity_from_fields(
                build_id=bid,
                source_revision_id=srid,
                chunk_index=resolved_idx,
                chunk_id=cid or None,
                item_version_id=vid or None,
            ) or ("chunk", cid)

            if pg_key not in merged_by_pg_key:
                cloned = _FusedStub(
                    identity=pg_key,
                    chunk_id=cid or stub.chunk_id,
                    build_id=bid or stub.build_id,
                    source_revision_id=srid or stub.source_revision_id,
                    item_id=_clean_id(row.get("item_id")) or stub.item_id,
                    item_version_id=vid or stub.item_version_id,
                    chunk_index=resolved_idx,
                    route_ranks=dict(stub.route_ranks),
                    covered_variants=list(stub.covered_variants),
                    from_dense_chunk=stub.from_dense_chunk,
                )
                merged_by_pg_key[pg_key] = (cloned, row)
            else:
                existing_stub, _ = merged_by_pg_key[pg_key]
                for rname, rrank in stub.route_ranks.items():
                    prev = existing_stub.route_ranks.get(rname)
                    if prev is None or rrank < prev:
                        existing_stub.route_ranks[rname] = rrank
                for variant in stub.covered_variants:
                    if variant not in existing_stub.covered_variants:
                        existing_stub.covered_variants.append(variant)

        built: list[V2RetrievedCandidate] = []
        for stub, row in merged_by_pg_key.values():
            route_ranks = {r: stub.route_ranks[r] for r in sorted(stub.route_ranks)}
            matched_routes = list(route_ranks.keys())
            rrf_score = sum(
                1.0 / (self._rrf_k + route_ranks[route]) for route in matched_routes
            )
            best_rank = min(route_ranks.values()) if route_ranks else 10_000

            item_id = _clean_id(row.get("item_id")) or stub.item_id or ""
            item_version_id = _clean_id(row.get("item_version_id")) or stub.item_version_id or ""
            chunk_id = _clean_id(row.get("id") or row.get("chunk_id")) or stub.chunk_id or ""
            build_id = _clean_id(row.get("build_id")) or stub.build_id
            source_revision_id = _clean_id(row.get("source_revision_id")) or stub.source_revision_id
            chunk_index = _parse_chunk_index(row.get("chunk_index"))
            if chunk_index is None:
                chunk_index = 0 if stub.chunk_index is None else stub.chunk_index

            exact_text = str(row.get("exact_text") or "")
            contextual_prefix = str(row.get("contextual_prefix") or "")
            retrieval_text = str(row.get("retrieval_text") or "")
            if not retrieval_text and exact_text:
                retrieval_text = (
                    f"{contextual_prefix}\n{exact_text}".strip()
                    if contextual_prefix
                    else exact_text
                )
            title = str(row.get("item_title") or row.get("title") or "Untitled Memory")

            raw_headings = row.get("section_heading_path") or []
            section_heading_path = [str(h) for h in raw_headings if str(h).strip()]
            raw_spans = row.get("source_spans") or []
            source_spans = [dict(s) for s in raw_spans if isinstance(s, Mapping)]

            upload_source_id = _clean_id(row.get("upload_source_id"))
            source_url = _build_source_url(
                item_id,
                upload_source_id,
                row.get("canonical_url"),
            )

            covered_subquestions: list[str] = []
            if subquestions:
                combined_text = " ".join(
                    part
                    for part in (
                        title,
                        " ".join(section_heading_path),
                        retrieval_text,
                        exact_text,
                    )
                    if part
                )
                cand_tokens = _content_tokens(combined_text)
                for sq in subquestions:
                    if _matches_subquestion(
                        sq,
                        candidate_text=combined_text,
                        candidate_tokens=cand_tokens,
                        covered_variants=stub.covered_variants,
                    ):
                        covered_subquestions.append(sq)

            built.append(
                V2RetrievedCandidate(
                    chunk_id=chunk_id,
                    build_id=build_id,
                    item_id=item_id,
                    item_version_id=item_version_id,
                    source_revision_id=source_revision_id,
                    chunk_index=chunk_index,
                    title=title,
                    exact_text=exact_text,
                    contextual_prefix=contextual_prefix,
                    retrieval_text=retrieval_text,
                    exact_token_count=int(row.get("exact_token_count") or 0),
                    retrieval_token_count=int(row.get("retrieval_token_count") or 0),
                    parent_block_id=_clean_id(row.get("parent_block_id")),
                    section_heading_path=section_heading_path,
                    source_spans=source_spans,
                    filename=_clean_id(row.get("source_filename") or row.get("filename")),
                    upload_source_id=upload_source_id,
                    source_url=source_url,
                    manifest_fingerprint=_clean_id(row.get("manifest_fingerprint")),
                    rrf_score=rrf_score,
                    best_rank=best_rank,
                    route_ranks=route_ranks,
                    matched_routes=matched_routes,
                    covered_subquestions=covered_subquestions,
                    covered_variants=list(stub.covered_variants),
                )
            )

        built.sort(
            key=lambda c: (
                -c.rrf_score,
                c.best_rank,
                str(c.build_id or ""),
                str(c.source_revision_id or ""),
                c.chunk_index,
            )
        )
        return built[:max_candidates]

    async def _run_historical_assertions(
        self,
        *,
        workspace_id: uuid.UUID | str,
        user_id: uuid.UUID | str,
        query_text: str,
        terms: Sequence[str],
    ) -> list[HistoricalAssertionCandidate]:
        rows = await self._evidence_store.search_historical_assertions(
            workspace_id=workspace_id,
            user_id=user_id,
            query_text=query_text,
            terms=terms,
            limit=self._historical_limit,
        )
        ws_str = str(workspace_id)
        uid_str = str(user_id)

        assertions: list[HistoricalAssertionCandidate] = []
        seen_ids: set[str] = set()
        for row in rows:
            if not _row_matches_tenant(row, workspace_id=ws_str, user_id=uid_str):
                continue
            aid = _clean_id(row.get("id") or row.get("assertion_id"))
            if not aid or aid in seen_ids:
                continue
            seen_ids.add(aid)

            status = (
                _clean_id(
                    row.get("assertion_status")
                    or row.get("inclusion_status")
                    or row.get("status")
                )
                or "SUPERSEDED"
            )
            created_at = row.get("created_at")
            updated_at = row.get("updated_at") or row.get("decision_at")
            effective_from = row.get("effective_from") or created_at
            effective_to = (
                row.get("effective_to")
                or row.get("decision_at")
                or row.get("superseded_at")
            )

            assertions.append(
                HistoricalAssertionCandidate(
                    assertion_id=aid,
                    source_revision_id=_clean_id(row.get("source_revision_id")),
                    assertion_text=str(row.get("assertion_text") or ""),
                    assertion_kind=str(row.get("assertion_kind") or "fact"),
                    subject=_clean_id(row.get("subject")),
                    relation=_clean_id(row.get("relation")),
                    value=_clean_id(row.get("value")),
                    polarity=str(row.get("polarity") or "affirmative"),
                    explicit_time=_clean_id(row.get("explicit_time")),
                    item_id=_clean_id(row.get("item_id")),
                    item_version_id=_clean_id(row.get("item_version_id")),
                    is_historical=True,
                    assertion_status=status,
                    created_at=created_at,
                    updated_at=updated_at,
                    effective_from=effective_from,
                    effective_to=effective_to,
                    superseded_by_assertion_id=_clean_id(
                        row.get("superseded_by_assertion_id")
                    ),
                    source_title=_clean_id(row.get("item_title") or row.get("title")),
                )
            )
            if len(assertions) >= self._historical_limit:
                break
        return assertions

    async def retrieve(
        self,
        *,
        workspace_id: uuid.UUID | str,
        user_id: uuid.UUID | str,
        query: str | None = None,
        plan: QueryPlan | None = None,
        enable_dense: bool = True,
        enable_lexical: bool = True,
        enable_identifier: bool = True,
        enable_summary_routing: bool = True,
        dense_overfetch_factor: int | None = None,
        overfetch_on_stale: bool | None = None,
        min_verified_target: int | None = None,
        max_overfetch: int | None = None,
        max_candidates: int | None = None,
        required_tags: Sequence[str] | None = None,
    ) -> V2RetrievalResult:
        """Execute bounded v2 hybrid retrieval with RRF fusion and PG verification."""
        normalized_tags = normalize_tags(required_tags) if required_tags else []
        raw_variants: list[str] = []
        if plan is not None:
            raw_variants.extend(plan.retrieval_variants)
        if query and query.strip():
            raw_variants.append(query.strip())

        variants = _clean_non_empty_list(raw_variants, limit=self._max_retrieval_variants)
        if not variants:
            return V2RetrievalResult()

        subquestions = (
            _clean_non_empty_list(plan.subquestions, limit=self._max_subquestions)
            if plan is not None
            else []
        )
        plan_exact_terms = (
            _clean_non_empty_list(plan.exact_terms) if plan is not None else []
        )
        time_scope = (
            plan.time_scope.strip()
            if (plan is not None and plan.time_scope and plan.time_scope.strip())
            else "current"
        )
        primary_query = (
            plan.standalone_query.strip()
            if (plan is not None and plan.standalone_query.strip())
            else variants[0]
        )

        effective_max_candidates = (
            max(1, min(int(max_candidates), self._max_dense_cap * 2))
            if max_candidates is not None
            else self._max_candidates
        )
        effective_min_verified_target = (
            max(1, int(min_verified_target))
            if min_verified_target is not None
            else self._min_verified_target
        )
        effective_overfetch_factor = (
            max(1, int(dense_overfetch_factor))
            if dense_overfetch_factor is not None
            else self._dense_overfetch_factor
        )
        effective_overfetch_on_stale = (
            bool(overfetch_on_stale)
            if overfetch_on_stale is not None
            else self._overfetch_on_stale
        )
        initial_dense_limit = min(
            self._max_dense_cap,
            max(1, self._dense_limit * effective_overfetch_factor),
        )
        effective_max_overfetch = (
            min(self._max_dense_cap, max(1, int(max_overfetch)))
            if max_overfetch is not None
            else self._max_dense_cap
        )

        # Fail closed before any dense embedding/search or lexical fallback.
        variant_vectors: list[Sequence[float] | None] = [None] * len(variants)
        if enable_dense or enable_summary_routing:
            await self._assert_embedding_compatibility(
                workspace_id=workspace_id,
                user_id=user_id,
            )
            embedded = await self._embedding_model.embed_texts(
                variants,
                model=self._embedding_model_name,
                input_type=self._expected_embedding_fingerprint.query_input_type,
            )
            for idx in range(min(len(variants), len(embedded))):
                if embedded[idx]:
                    variant_vectors[idx] = embedded[idx]

        # Run per-variant routes concurrently and collect diagnostics.
        route_outputs = await asyncio.gather(
            *[
                self._run_variant_routes(
                    variant=variant,
                    variant_vector=variant_vectors[idx],
                    workspace_id=workspace_id,
                    user_id=user_id,
                    plan_exact_terms=plan_exact_terms,
                    dense_limit=initial_dense_limit,
                    enable_dense=enable_dense,
                    enable_lexical=enable_lexical,
                    enable_identifier=enable_identifier,
                    enable_summary_routing=enable_summary_routing,
                    required_tags=normalized_tags,
                )
                for idx, variant in enumerate(variants)
            ]
        )

        stubs = self._fuse_variant_outputs(route_outputs)
        verified_pairs, rejected_stubs = await self._verify_stubs_against_pg(
            stubs=stubs,
            workspace_id=workspace_id,
            user_id=user_id,
            required_tags=normalized_tags,
        )

        # Track unique stale rejections and check bounded overfetch trigger.
        rejected_identities = {stub.identity for stub in rejected_stubs}
        stale_dense_count = sum(1 for stub in rejected_stubs if stub.from_dense_chunk)
        dense_crowded = stale_dense_count > 0 and any(
            len(out.dense_hits) >= initial_dense_limit for out in route_outputs
        )

        overfetch_attempted = False
        overfetch_recovered_count = 0

        if (
            effective_overfetch_on_stale
            and enable_dense
            and rejected_stubs
            and (len(verified_pairs) < effective_min_verified_target or dense_crowded)
        ):
            verified_item_ids = {
                _clean_id(row.get("item_id"))
                for _, row in verified_pairs
                if _clean_id(row.get("item_id")) is not None
            }
            stale_only_item_ids = sorted(
                {
                    stub.item_id
                    for stub in rejected_stubs
                    if stub.from_dense_chunk
                    and stub.item_id
                    and stub.item_id not in verified_item_ids
                }
            )

            overfetch_limit: int | None = None
            exclude_ids: Sequence[str] | None = None

            if initial_dense_limit < self._max_dense_cap:
                overfetch_limit = min(
                    self._max_dense_cap,
                    max(
                        initial_dense_limit * 2,
                        initial_dense_limit + stale_dense_count,
                        effective_min_verified_target * 2,
                        effective_max_overfetch
                        if max_overfetch is not None
                        else initial_dense_limit,
                    ),
                )
            elif stale_only_item_ids:
                overfetch_limit = effective_max_overfetch
                exclude_ids = stale_only_item_ids

            if overfetch_limit is not None and any(v is not None for v in variant_vectors):
                overfetch_attempted = True
                before_verified_count = len(verified_pairs)

                overfetch_tag_kwargs = (
                    {"tags": normalized_tags}
                    if (self._supports_tags and normalized_tags)
                    else {}
                )
                overfetch_hits_per_variant = await asyncio.gather(
                    *[
                        self._vector_index.search(
                            query_vector=vec,
                            workspace_id=workspace_id,
                            user_id=user_id,
                            limit=overfetch_limit,
                            vector_roles=["chunk"],
                            status="INDEXED",
                            exclude_item_ids=exclude_ids,
                            **overfetch_tag_kwargs,
                        )
                        if vec is not None
                        else asyncio.sleep(0, result=[])
                        for vec in variant_vectors
                    ]
                )

                # Merge newly discovered dense hits cleanly without inflating prior ranks.
                aliases: dict[tuple[str, ...], tuple[str, ...]] = {}
                for key, existing_stub in stubs.items():
                    aliases[key] = key
                    if existing_stub.chunk_id:
                        aliases[("chunk", existing_stub.chunk_id)] = key
                    if (
                        existing_stub.build_id
                        and existing_stub.source_revision_id
                        and existing_stub.chunk_index is not None
                    ):
                        aliases[
                            (
                                "build",
                                existing_stub.build_id,
                                existing_stub.source_revision_id,
                                str(existing_stub.chunk_index),
                            )
                        ] = key
                    if (
                        existing_stub.item_version_id
                        and existing_stub.chunk_index is not None
                    ):
                        aliases[
                            (
                                "version",
                                existing_stub.item_version_id,
                                str(existing_stub.chunk_index),
                            )
                        ] = key

                for idx, hits in enumerate(overfetch_hits_per_variant):
                    route_outputs[idx].dense_hits = list(hits)[:overfetch_limit]
                    seen_in_list: set[tuple[str, ...]] = set()
                    rank_counter = 0
                    for hit in route_outputs[idx].dense_hits:
                        rank_counter = self._register_route_hit(
                            stubs=stubs,
                            aliases=aliases,
                            seen_in_list=seen_in_list,
                            record=hit.payload or {},
                            route_name=ROUTE_DENSE_CHUNK,
                            rank_counter=rank_counter,
                            variant=variants[idx],
                            is_vector_hit=True,
                        )

                verified_pairs, rejected_after = await self._verify_stubs_against_pg(
                    stubs=stubs,
                    workspace_id=workspace_id,
                    user_id=user_id,
                    required_tags=normalized_tags,
                )
                for stub in rejected_after:
                    rejected_identities.add(stub.identity)
                overfetch_recovered_count = max(
                    0, len(verified_pairs) - before_verified_count
                )

        # Defense in depth: strip any verified candidate if Qdrant hit metadata was stale-flagged
        # (already handled by PG verification) and hydrate strictly from verified PG rows.
        candidates = self._build_verified_candidates(
            verified_pairs,
            subquestions=subquestions,
            max_candidates=effective_max_candidates,
        )

        # Collect combined exact terms & summary routing doc IDs for diagnostics.
        combined_exact_terms = _clean_non_empty_list(
            [
                *plan_exact_terms,
                *[term for out in route_outputs for term in out.exact_terms],
            ]
        )
        summary_routing_doc_ids = _clean_non_empty_list(
            [
                doc.item_version_id
                for out in route_outputs
                for doc in out.nominated_docs
            ]
        )

        # Explicit historical assertion route (strictly gated on historical time_scope).
        historical_route_executed = _is_historical_time_scope(time_scope)
        historical_assertions: list[HistoricalAssertionCandidate] = []
        if historical_route_executed:
            historical_assertions = await self._run_historical_assertions(
                workspace_id=workspace_id,
                user_id=user_id,
                query_text=primary_query,
                terms=combined_exact_terms,
            )

        diagnostics = V2RetrievalDiagnostics(
            variants_used=variants,
            subquestions=subquestions,
            exact_terms_used=combined_exact_terms,
            time_scope=time_scope,
            historical_route_executed=historical_route_executed,
            dense_hits=sum(len(out.dense_hits) for out in route_outputs),
            fts_hits=sum(len(out.fts_rows) for out in route_outputs),
            identifier_hits=sum(len(out.identifier_rows) for out in route_outputs),
            summary_hits=sum(out.summary_hits_count for out in route_outputs),
            summary_child_dense_hits=sum(
                len(child_list)
                for out in route_outputs
                for child_list in out.summary_child_dense_lists
            ),
            summary_child_lexical_hits=sum(
                len(out.summary_child_lexical_rows) for out in route_outputs
            ),
            summary_routing_doc_ids=summary_routing_doc_ids,
            fused_candidates_count=len(stubs),
            verified_candidates_count=len(candidates),
            stale_rejected_count=len(rejected_identities),
            overfetch_attempted=overfetch_attempted,
            overfetch_recovered_count=overfetch_recovered_count,
            historical_assertions_count=len(historical_assertions),
            enabled_routes={
                ROUTE_DENSE_CHUNK: enable_dense,
                ROUTE_FTS: enable_lexical,
                ROUTE_EXACT_IDENTIFIER: enable_identifier,
                "summary_routing": enable_summary_routing,
            },
        )

        return V2RetrievalResult(
            candidates=candidates,
            historical_assertions=historical_assertions,
            diagnostics=diagnostics,
        )


__all__ = [
    "ROUTE_DENSE_CHUNK",
    "ROUTE_EXACT_IDENTIFIER",
    "ROUTE_FTS",
    "ROUTE_SUMMARY_CHILD_DENSE",
    "ROUTE_SUMMARY_CHILD_LEXICAL",
    "EmbeddingCompatibilityError",
    "HistoricalAssertionCandidate",
    "V2EvidenceRetrievalStore",
    "V2HybridRetriever",
    "V2RetrievalDiagnostics",
    "V2RetrievalResult",
    "V2RetrievedCandidate",
    "_is_historical_time_scope",
]
