"""Stage 10.3 (`P10.S3.T1`–`P10.S3.GATE`) end-to-end verified v2 streaming RAG pipeline.

Orchestrates the full Knowledge Accuracy v2 pipeline strictly server-side before
emitting any answer token or citation event:
1. `understanding`: `QueryPlanner` -> optional clarification (suppressed on repeat)
2. `retrieving`: Lock-free `knowledge_revision` snapshot + `V2HybridRetriever` +
   calibrated `V2Reranker` + `V2EvidencePackBuilder`
3. `checking_evidence`: `EvidenceSufficiencyAssessor` (bounded 1-round corrective
   retrieval + optional `ExhaustiveScanner`)
4. `generating`: `V2AnswerComposer` server-side structured `AnswerDraft` (zero tokens)
5. `verifying`: `V2AnswerVerificationGate` full-prose verification + at most 1 repair
6. Pre-release PostgreSQL recheck (`V2PreReleaseRecheckStore.recheck_evidence_revisions`)
   with historical-revision exception (`is_historical=True` allowed if non-deleted)
7. Progressive Unicode-safe chunked delivery of `approved_text`, mapped `citation`
   events with `snapshot_checked_at`, and a single terminal `done` event.
"""

from __future__ import annotations

import asyncio
import inspect
import json
import logging
import math
import unicodedata
import uuid
from collections.abc import AsyncIterator, Iterator, Mapping, Sequence
from datetime import UTC, datetime
from pathlib import Path
from typing import TYPE_CHECKING, Any, Protocol, runtime_checkable

from wikime_db.contracts import AnswerDraft, QueryPlan, VerificationVerdict
from wikime_db.repositories._base import as_uuid, borrow_conn

from app.chunking.chunker import OfflineTiktokenOrFallback, TokenCounter
from app.config import settings
from app.nvidia.schemas import NvidiaProviderError
from app.rag.clarification import (
    build_clarification_done_data,
    build_clarification_event_data,
    extract_prior_clarification_context,
    should_suppress_repeat_clarification,
)
from app.rag.prompts import NO_ANSWER_MESSAGE
from app.rag.query_planner import (
    QueryPlanner,
    QueryPlannerProviderError,
    QueryPlanResult,
)
from app.rag.v2_answer_composer import (
    AnswerComposerIncompleteError,
    AnswerComposerProviderError,
    V2AnswerComposer,
)
from app.rag.v2_answer_verifier import (
    AnswerVerifierProviderError,
    DeterministicDraftIssue,
    V2AnswerVerificationGate,
    VerificationGateResult,
    extract_inline_citation_ids,
)
from app.rag.v2_calibration import DEFAULT_DEV_REPORT_PATH
from app.rag.v2_evidence_pack import V2EvidencePackBuilder
from app.rag.v2_reranker import RerankerProviderError, V2Reranker, build_rerank_query
from app.rag.v2_retriever import V2HybridRetriever
from app.rag.v2_sufficiency import (
    EvidenceSufficiencyAssessor,
    FinalSufficiencyOutcome,
    SufficiencyEvaluationResult,
    SufficiencyProviderError,
    V2ExhaustiveScanStore,
)

if TYPE_CHECKING:
    from wikime_db.repositories import KnowledgeEvidenceRepository

    from app.rag.pipeline import RagEvent

logger = logging.getLogger(__name__)

DEFAULT_EMIT_CHUNK_SIZE_CHARS = 48
SNAPSHOT_DISCLAIMER = (
    "Grounded in the verified saved-knowledge snapshot checked at delivery start; "
    "subsequent edits or deletions are not reflected retroactively."
)
_MAX_COMBINING_EXTENSION_CHARS = 8


@runtime_checkable
class V2PreReleaseRecheckStore(Protocol):
    """Narrow PostgreSQL protocol for pre-release evidence revision verification.

    Implementations may optionally define ``get_workspace_knowledge_revision(
    *, workspace_id, user_id=None) -> int | None`` for lock-free snapshot capture
    before retrieval/generation.
    """

    async def recheck_evidence_revisions(
        self,
        *,
        workspace_id: uuid.UUID | str,
        user_id: uuid.UUID | str,
        evidence_refs: Sequence[Mapping[str, Any]],
        expected_knowledge_revision: int | None = None,
    ) -> dict[str, Any]: ...


def load_calibrated_rerank_threshold(
    *,
    explicit_threshold: float | None = None,
    threshold_source: str | None = None,
    report_path: Path | str = DEFAULT_DEV_REPORT_PATH,
) -> tuple[float, str]:
    """Load calibrated rerank threshold from dev report, explicit override, or settings."""
    if explicit_threshold is not None:
        if isinstance(explicit_threshold, bool) or not isinstance(explicit_threshold, (int, float)):
            raise TypeError(
                f"relevance_threshold must be numeric, got {type(explicit_threshold).__name__}."
            )
        val = float(explicit_threshold)
        if not math.isfinite(val) or val < 0.0 or val > 1.0:
            raise ValueError(
                f"relevance_threshold must be finite within [0.0, 1.0], got {explicit_threshold!r}."
            )
        resolved_source = (threshold_source or "").strip() or "explicit"
        return val, resolved_source

    resolved_path = Path(report_path)
    if resolved_path.is_file():
        try:
            payload = json.loads(resolved_path.read_text(encoding="utf-8"))
            calibration = payload.get("calibration") if isinstance(payload, Mapping) else None
            raw_threshold = (
                calibration.get("selected_threshold") if isinstance(calibration, Mapping) else None
            )
            if isinstance(raw_threshold, (int, float)) and not isinstance(raw_threshold, bool):
                val = float(raw_threshold)
                if math.isfinite(val) and 0.0 <= val <= 1.0:
                    return val, "calibrated_dev"
        except (OSError, json.JSONDecodeError, TypeError, ValueError) as exc:
            logger.warning(
                "Unable to load calibrated threshold from %s (%s); using configured fallback.",
                resolved_path,
                exc.__class__.__name__,
            )

    return float(settings.RERANK_RELEVANCE_THRESHOLD), "settings_fallback"


def _make_event(event: str, data: dict[str, Any]) -> RagEvent:
    from app.rag.pipeline import RagEvent

    return RagEvent(event, data)


def _strip_lone_surrogates(text: str) -> str:
    if not text:
        return ""
    if not any("\ud800" <= ch <= "\udfff" for ch in text):
        return text
    return "".join(ch for ch in text if not ("\ud800" <= ch <= "\udfff"))


def _iter_unicode_chunks(text: str, chunk_size: int) -> Iterator[str]:
    """Slice text strictly on Unicode codepoint/combining boundaries (never mid-UTF-8)."""
    clean = _strip_lone_surrogates(text)
    if not clean:
        return

    step = max(1, int(chunk_size))
    length = len(clean)
    start = 0
    while start < length:
        end = min(length, start + step)
        # Keep Unicode combining marks attached to their preceding base character.
        ext = 0
        while (
            end < length
            and ext < _MAX_COMBINING_EXTENSION_CHARS
            and unicodedata.category(clean[end]).startswith("M")
        ):
            end += 1
            ext += 1
        piece = clean[start:end]
        if piece:
            yield piece
        start = end


def _clean_str(value: Any) -> str | None:
    if value is None:
        return None
    cleaned = str(value).strip()
    return cleaned or None


def _passage_attr(passage: Any, key: str, default: Any = None) -> Any:
    if isinstance(passage, Mapping):
        return passage.get(key, default)
    return getattr(passage, key, default)


def _unwrap_passage(passage: Any) -> Any:
    source_passage = _passage_attr(passage, "source_passage")
    if source_passage is not None:
        return source_passage
    return passage


def _build_passage_lookup(evidence_pack: Any) -> dict[str, Any]:
    lookup: dict[str, Any] = {}
    evidence_map = getattr(evidence_pack, "evidence_map", None)
    if isinstance(evidence_map, Mapping):
        for eid, passage in evidence_map.items():
            key = _clean_str(eid)
            if key:
                lookup[key] = passage
    for passage in getattr(evidence_pack, "passages", ()) or ():
        key = _clean_str(_passage_attr(passage, "evidence_id"))
        if key and key not in lookup:
            lookup[key] = passage
    return lookup


def _collect_cited_evidence_ids(
    gate_result: VerificationGateResult,
    evidence_pack: Any,
) -> list[str]:
    """Collect deduplicated cited evidence IDs released by `gate_result` in order."""
    lookup = _build_passage_lookup(evidence_pack)
    ordered: list[str] = []
    seen: set[str] = set()

    def _add_eid(raw_id: Any) -> None:
        cleaned = _clean_str(raw_id)
        if not cleaned:
            return
        if cleaned.startswith("[") and cleaned.endswith("]"):
            cleaned = cleaned[1:-1].strip()
        if cleaned in lookup and cleaned not in seen:
            seen.add(cleaned)
            ordered.append(cleaned)

    for eid in extract_inline_citation_ids(gate_result.approved_text or ""):
        _add_eid(eid)

    released_claim_ids = set(gate_result.claim_evidence_spans.keys())
    if gate_result.status == "approved":
        for claim_id, eids in gate_result.verification.verified_evidence_map.items():
            if not released_claim_ids or claim_id in released_claim_ids:
                for eid in eids:
                    _add_eid(eid)
        for cv in gate_result.verification.claim_verdicts:
            if cv.verdict == VerificationVerdict.SUPPORTED and (
                not released_claim_ids or cv.claim_id in released_claim_ids
            ):
                for eid in cv.supporting_evidence_ids:
                    _add_eid(eid)
    else:
        for cv in gate_result.verification.claim_verdicts:
            if cv.claim_id in released_claim_ids and cv.verdict == VerificationVerdict.SUPPORTED:
                for eid in cv.supporting_evidence_ids:
                    _add_eid(eid)

    if not ordered and gate_result.claim_evidence_spans:
        referenced_revs = {
            span.source_revision_id
            for spans in gate_result.claim_evidence_spans.values()
            for span in spans
        }
        for eid, passage in lookup.items():
            unwrapped = _unwrap_passage(passage)
            rev_id = _clean_str(_passage_attr(unwrapped, "source_revision_id"))
            if rev_id and rev_id in referenced_revs:
                _add_eid(eid)

    return ordered


def _build_evidence_refs(
    cited_eids: Sequence[str],
    evidence_pack: Any,
) -> list[dict[str, Any]]:
    lookup = _build_passage_lookup(evidence_pack)
    refs: list[dict[str, Any]] = []
    for eid in cited_eids:
        passage = lookup.get(eid)
        if passage is None:
            continue
        unwrapped = _unwrap_passage(passage)
        raw_chunk_index = _passage_attr(unwrapped, "chunk_index")
        chunk_index = (
            int(raw_chunk_index)
            if isinstance(raw_chunk_index, int) and not isinstance(raw_chunk_index, bool)
            else None
        )
        refs.append(
            {
                "evidence_id": eid,
                "source_revision_id": _clean_str(_passage_attr(unwrapped, "source_revision_id")),
                "item_id": _clean_str(_passage_attr(unwrapped, "item_id")),
                "item_version_id": _clean_str(_passage_attr(unwrapped, "item_version_id")),
                "build_id": _clean_str(_passage_attr(unwrapped, "build_id")),
                "chunk_id": _clean_str(_passage_attr(unwrapped, "chunk_id")),
                "chunk_index": chunk_index,
                "is_historical": bool(_passage_attr(unwrapped, "is_historical", False)),
            }
        )
    return refs


def _build_citation_dict(
    eid: str,
    passage: Any,
    *,
    snapshot_checked_at: str,
) -> dict[str, Any]:
    unwrapped = _unwrap_passage(passage)
    raw_text = str(
        _passage_attr(unwrapped, "exact_text")
        or _passage_attr(unwrapped, "retrieval_text")
        or _passage_attr(passage, "retrieval_text")
        or ""
    )
    collapsed = " ".join(raw_text.split())
    snippet = collapsed if len(collapsed) <= 280 else collapsed[:277].rstrip() + "..."

    raw_spans = _passage_attr(unwrapped, "source_spans") or ()
    source_spans: list[dict[str, Any]] = []
    for span in raw_spans:
        if isinstance(span, Mapping):
            source_spans.append(dict(span))
        elif hasattr(span, "model_dump"):
            source_spans.append(span.model_dump(mode="json"))

    raw_chunk_index = _passage_attr(unwrapped, "chunk_index")
    chunk_index = (
        int(raw_chunk_index)
        if isinstance(raw_chunk_index, int) and not isinstance(raw_chunk_index, bool)
        else 0
    )

    return {
        "label": eid,
        "item_id": _clean_str(_passage_attr(unwrapped, "item_id")) or "",
        "item_version_id": _clean_str(_passage_attr(unwrapped, "item_version_id")) or "",
        "source_revision_id": _clean_str(_passage_attr(unwrapped, "source_revision_id")),
        "build_id": _clean_str(_passage_attr(unwrapped, "build_id")),
        "chunk_id": _clean_str(_passage_attr(unwrapped, "chunk_id")) or "",
        "chunk_index": chunk_index,
        "title": str(_passage_attr(unwrapped, "title") or ""),
        "filename": _clean_str(_passage_attr(unwrapped, "filename")),
        "source_url": _clean_str(_passage_attr(unwrapped, "source_url")),
        "snippet": snippet,
        "source_spans": source_spans,
        "snapshot_checked_at": snapshot_checked_at,
    }


def _estimate_v2_usage(
    *,
    token_counter: TokenCounter,
    query: str,
    evidence_pack: Any,
    completion_text: str,
) -> dict[str, int]:
    prompt_parts = [query or ""]
    if evidence_pack is not None and hasattr(evidence_pack, "format_prompt_block"):
        prompt_parts.append(str(evidence_pack.format_prompt_block() or ""))
    prompt_tokens = max(1, token_counter.count_tokens("\n\n".join(prompt_parts)))
    completion_tokens = token_counter.count_tokens(completion_text) if completion_text else 0
    return {
        "prompt_tokens": prompt_tokens,
        "completion_tokens": completion_tokens,
        "total_tokens": prompt_tokens + completion_tokens,
    }


def _format_repair_guidance(
    *,
    verification: Any,
    deterministic_issues: Sequence[DeterministicDraftIssue],
) -> list[str]:
    guidance: list[str] = []
    for item in getattr(verification, "required_corrections", ()) or ():
        cleaned = _clean_str(item)
        if cleaned:
            guidance.append(f"Verifier required correction: {cleaned}")
    for item in getattr(verification, "coverage_omissions", ()) or ():
        cleaned = _clean_str(item)
        if cleaned:
            guidance.append(f"Coverage omission to address: {cleaned}")
    for item in getattr(verification, "conflict_omissions", ()) or ():
        cleaned = _clean_str(item)
        if cleaned:
            guidance.append(f"Conflict disclosure omission to address: {cleaned}")
    for issue in deterministic_issues:
        guidance.append(f"Deterministic issue [{issue.code}]: {issue.message}")
    return list(dict.fromkeys(guidance))


class PgV2PreReleaseRecheckStore:
    """Lock-free PostgreSQL pre-release recheck store backed by KnowledgeEvidenceRepository."""

    def __init__(
        self,
        evidence_repo: KnowledgeEvidenceRepository,
        *,
        pg_pool: Any | None = None,
    ) -> None:
        self._evidence_repo = evidence_repo
        self._pool = pg_pool if pg_pool is not None else getattr(evidence_repo, "_pool", None)

    async def get_workspace_knowledge_revision(
        self,
        *,
        workspace_id: uuid.UUID | str,
        user_id: uuid.UUID | str | None = None,
    ) -> int | None:
        del user_id
        return await self._evidence_repo.get_workspace_knowledge_revision(
            workspace_id=workspace_id
        )

    async def recheck_evidence_revisions(
        self,
        *,
        workspace_id: uuid.UUID | str,
        user_id: uuid.UUID | str,
        evidence_refs: Sequence[Mapping[str, Any]],
        expected_knowledge_revision: int | None = None,
    ) -> dict[str, Any]:
        checked_at = datetime.now(UTC).isoformat()
        ws_id = as_uuid(workspace_id)
        uid = as_uuid(user_id)

        active_refs = [ref for ref in evidence_refs if not bool(ref.get("is_historical", False))]
        historical_refs = [ref for ref in evidence_refs if bool(ref.get("is_historical", False))]
        stale_reasons: list[str] = []

        if active_refs:
            chunk_ids = [
                _clean_str(ref.get("chunk_id"))
                for ref in active_refs
                if _clean_str(ref.get("chunk_id")) is not None
            ]
            chunk_keys: list[tuple[str, str, int]] = []
            for ref in active_refs:
                bid = _clean_str(ref.get("build_id"))
                srid = _clean_str(ref.get("source_revision_id"))
                cidx = ref.get("chunk_index")
                if bid and srid and isinstance(cidx, int) and not isinstance(cidx, bool):
                    chunk_keys.append((bid, srid, cidx))

            verified_rows = await self._evidence_repo.verify_v2_chunks(
                workspace_id=ws_id,
                user_id=uid,
                chunk_ids=[cid for cid in chunk_ids if cid is not None],
                chunk_keys=chunk_keys,
            )
            by_chunk_id = {
                str(row.get("id") or row.get("chunk_id")): row
                for row in verified_rows
                if row.get("id") or row.get("chunk_id")
            }
            by_key = {
                (
                    str(row.get("build_id") or ""),
                    str(row.get("source_revision_id") or ""),
                    int(row.get("chunk_index")),
                ): row
                for row in verified_rows
                if row.get("build_id")
                and row.get("source_revision_id")
                and row.get("chunk_index") is not None
            }

            for ref in active_refs:
                cid = _clean_str(ref.get("chunk_id"))
                bid = _clean_str(ref.get("build_id"))
                srid = _clean_str(ref.get("source_revision_id"))
                cidx = ref.get("chunk_index")
                row = by_chunk_id.get(cid or "")
                if (
                    row is None
                    and bid
                    and srid
                    and isinstance(cidx, int)
                    and not isinstance(cidx, bool)
                ):
                    row = by_key.get((bid, srid, cidx))

                label = _clean_str(ref.get("evidence_id")) or cid or "unknown"
                if row is None:
                    stale_reasons.append(f"active_evidence_unavailable:{label}")
                    continue

                expected_item = _clean_str(ref.get("item_id"))
                expected_ver = _clean_str(ref.get("item_version_id"))
                if expected_item and str(row.get("item_id") or "") != expected_item:
                    stale_reasons.append(f"item_mismatch:{label}")
                elif expected_ver and str(row.get("item_version_id") or "") != expected_ver:
                    stale_reasons.append(f"version_superseded:{label}")
                elif bid and str(row.get("build_id") or "") != bid:
                    stale_reasons.append(f"build_superseded:{label}")
                elif srid and str(row.get("source_revision_id") or "") != srid:
                    stale_reasons.append(f"source_revision_changed:{label}")

        if historical_refs:
            async with borrow_conn(self._pool) as db:
                for ref in historical_refs:
                    label = _clean_str(ref.get("evidence_id")) or _clean_str(
                        ref.get("source_revision_id")
                    ) or "historical"
                    srid = _clean_str(ref.get("source_revision_id"))
                    if not srid:
                        stale_reasons.append(f"historical_source_missing:{label}")
                        continue
                    rev_row = await db.fetchrow(
                        """
                        SELECT id, deleted_at
                        FROM knowledge_source_revisions
                        WHERE id = $1 AND workspace_id = $2 AND user_id = $3;
                        """,
                        as_uuid(srid),
                        ws_id,
                        uid,
                    )
                    if rev_row is None or rev_row["deleted_at"] is not None:
                        stale_reasons.append(f"historical_source_deleted:{label}")
                        continue

                    item_id = _clean_str(ref.get("item_id"))
                    if item_id:
                        item_row = await db.fetchrow(
                            """
                            SELECT id, deleted_at, lifecycle_status
                            FROM items
                            WHERE id = $1 AND workspace_id = $2 AND user_id = $3;
                            """,
                            as_uuid(item_id),
                            ws_id,
                            uid,
                        )
                        if (
                            item_row is None
                            or item_row["deleted_at"] is not None
                            or str(item_row["lifecycle_status"] or "").upper() == "DELETED"
                        ):
                            stale_reasons.append(f"historical_item_deleted:{label}")
                            continue

                    ver_id = _clean_str(ref.get("item_version_id"))
                    if ver_id:
                        ver_row = await db.fetchrow(
                            """
                            SELECT id, status
                            FROM item_versions
                            WHERE id = $1 AND workspace_id = $2 AND user_id = $3;
                            """,
                            as_uuid(ver_id),
                            ws_id,
                            uid,
                        )
                        if ver_row is None or str(ver_row["status"] or "").upper() in {
                            "DELETED",
                            "DISCARDED",
                        }:
                            stale_reasons.append(f"historical_version_deleted:{label}")

        actual_kr: int | None = None
        if expected_knowledge_revision is not None:
            actual_kr = await self.get_workspace_knowledge_revision(workspace_id=ws_id)
            if active_refs and actual_kr != expected_knowledge_revision:
                stale_reasons.append(
                    f"knowledge_revision_drifted:{expected_knowledge_revision}->{actual_kr}"
                )

        return {
            "valid": len(stale_reasons) == 0,
            "stale_reasons": stale_reasons,
            "checked_at": checked_at,
            "knowledge_revision": actual_kr,
        }


class V2RagPipeline:
    """End-to-end Knowledge Accuracy v2 verified streaming RAG orchestrator (`P10.S3`)."""

    def __init__(
        self,
        *,
        query_planner: QueryPlanner,
        retriever: V2HybridRetriever,
        reranker: V2Reranker,
        evidence_pack_builder: V2EvidencePackBuilder,
        sufficiency_assessor: EvidenceSufficiencyAssessor,
        answer_composer: V2AnswerComposer,
        verification_gate: V2AnswerVerificationGate,
        recheck_store: V2PreReleaseRecheckStore | None = None,
        exhaustive_scan_store: V2ExhaustiveScanStore | None = None,
        token_counter: TokenCounter | None = None,
        emit_chunk_size_chars: int = DEFAULT_EMIT_CHUNK_SIZE_CHARS,
    ) -> None:
        if isinstance(emit_chunk_size_chars, bool) or not isinstance(emit_chunk_size_chars, int):
            raise TypeError("emit_chunk_size_chars must be an integer.")
        if emit_chunk_size_chars < 1:
            raise ValueError(f"emit_chunk_size_chars must be >= 1, got {emit_chunk_size_chars}.")

        self._query_planner = query_planner
        self._retriever = retriever
        self._reranker = reranker
        self._evidence_pack_builder = evidence_pack_builder
        self._sufficiency_assessor = sufficiency_assessor
        self._answer_composer = answer_composer
        self._verification_gate = verification_gate
        self._recheck_store = recheck_store
        self._exhaustive_scan_store = exhaustive_scan_store
        self._token_counter: TokenCounter = token_counter or OfflineTiktokenOrFallback()
        self._emit_chunk_size_chars = emit_chunk_size_chars

    @property
    def emit_chunk_size_chars(self) -> int:
        return self._emit_chunk_size_chars

    async def _snapshot_knowledge_revision(
        self,
        *,
        workspace_id: uuid.UUID | str,
        user_id: uuid.UUID | str,
    ) -> int | None:
        if self._recheck_store is None:
            return None
        getter = getattr(self._recheck_store, "get_workspace_knowledge_revision", None)
        if not callable(getter):
            return None

        try:
            sig = inspect.signature(getter)
            params = sig.parameters
            accepts_var_kw = any(p.kind == inspect.Parameter.VAR_KEYWORD for p in params.values())
            kwargs: dict[str, Any] = {"workspace_id": workspace_id}
            if accepts_var_kw or "user_id" in params:
                kwargs["user_id"] = user_id
        except (TypeError, ValueError):
            kwargs = {"workspace_id": workspace_id}

        rev = getter(**kwargs)
        if inspect.isawaitable(rev):
            rev = await rev
        return int(rev) if rev is not None else None

    async def _retrieve_rerank_and_pack(
        self,
        *,
        workspace_id: uuid.UUID | str,
        user_id: uuid.UUID | str,
        plan: QueryPlan,
    ) -> Any:
        retrieval_result = await self._retriever.retrieve(
            workspace_id=workspace_id,
            user_id=user_id,
            query=plan.standalone_query,
            plan=plan,
        )
        rerank_query = build_rerank_query(
            plan.standalone_query,
            subquestions=plan.subquestions,
            exact_terms=plan.exact_terms,
        )
        rerank_result = await self._reranker.rerank(
            query=rerank_query,
            candidates=retrieval_result.candidates,
            subquestions=plan.subquestions,
            exact_terms=plan.exact_terms,
        )
        return await self._evidence_pack_builder.build(
            workspace_id=workspace_id,
            user_id=user_id,
            rerank_result=rerank_result,
            subquestions=plan.subquestions,
            historical_assertions=retrieval_result.historical_assertions,
            time_scope=plan.time_scope or "current",
        )

    @staticmethod
    def _error_events(
        *,
        code: str,
        message: str,
        retryable: bool,
        condensed_query: str | None = None,
        retrieved_count: int = 0,
        extra_error_data: Mapping[str, Any] | None = None,
        extra_metadata: Mapping[str, Any] | None = None,
        usage: dict[str, int] | None = None,
    ) -> tuple[RagEvent, RagEvent]:
        error_payload: dict[str, Any] = {
            "code": code,
            "message": message,
            "retryable": bool(retryable),
        }
        if extra_error_data:
            error_payload.update(extra_error_data)

        retrieval_metadata: dict[str, Any] = {
            "pipeline_version": "v2",
            "error_code": code,
        }
        if extra_metadata:
            retrieval_metadata.update(extra_metadata)

        done_payload: dict[str, Any] = {
            "finish_reason": "error",
            "retrieved_count": retrieved_count,
            "citation_count": 0,
            "retrieval_metadata": retrieval_metadata,
            "usage": usage or {"prompt_tokens": 0, "completion_tokens": 0, "total_tokens": 0},
        }
        if condensed_query:
            done_payload["condensed_query"] = condensed_query

        return _make_event("error", error_payload), _make_event("done", done_payload)

    @staticmethod
    def _no_answer_events(
        *,
        condensed_query: str,
        retrieved_count: int,
        outcome: str,
        prompt_versions: Mapping[str, str],
        usage: dict[str, int] | None = None,
    ) -> tuple[RagEvent, RagEvent]:
        return (
            _make_event("no_answer", {"message": NO_ANSWER_MESSAGE}),
            _make_event(
                "done",
                {
                    "finish_reason": "no_answer",
                    "condensed_query": condensed_query,
                    "retrieved_count": retrieved_count,
                    "citation_count": 0,
                    "retrieval_metadata": {
                        "pipeline_version": "v2",
                        "outcome": outcome,
                        "prompt_versions": dict(prompt_versions),
                    },
                    "usage": usage
                    or {"prompt_tokens": 0, "completion_tokens": 0, "total_tokens": 0},
                },
            ),
        )

    async def stream(
        self,
        *,
        workspace_id: uuid.UUID | str,
        user_id: uuid.UUID | str,
        query: str,
        history: Sequence[Mapping[str, Any]] = (),
        think_mode: bool = False,
        request_id: str | None = None,
    ) -> AsyncIterator[RagEvent]:
        """Execute full verified v2 RAG pipeline before streaming approved answer tokens."""
        raw_query = (query or "").strip()
        if not raw_query:
            err_ev, done_ev = self._error_events(
                code="EMPTY_QUERY",
                message="Query must not be empty.",
                retryable=False,
            )
            yield err_ev
            yield done_ev
            return

        # 1. Stage: Understanding (QueryPlanner + repeat-safe clarification)
        yield _make_event(
            "status",
            {"stage": "understanding", "message": "Understanding your question..."},
        )
        try:
            plan_result: QueryPlanResult = await self._query_planner.plan(raw_query, history)
        except asyncio.CancelledError:
            raise
        except QueryPlannerProviderError as exc:
            logger.warning("V2 QueryPlanner provider failure (%s).", exc.__class__.__name__)
            err_ev, done_ev = self._error_events(
                code="PROVIDER_UNAVAILABLE",
                message=str(exc) or "Query planning provider is temporarily unavailable.",
                retryable=True,
            )
            yield err_ev
            yield done_ev
            return

        repeat_suppressed = should_suppress_repeat_clarification(history)
        if plan_result.plan.clarification and not repeat_suppressed:
            clarification_data = build_clarification_event_data(
                question=plan_result.plan.clarification,
                options=plan_result.clarification_options or None,
                request_id=request_id,
            )
            yield _make_event("clarification", clarification_data)

            done_data = build_clarification_done_data(
                condensed_query=plan_result.plan.standalone_query,
                prompt_version=plan_result.prompt_version,
                request_id=clarification_data["request_id"],
            )
            done_data["retrieval_metadata"]["pipeline_version"] = "v2"
            done_data.setdefault(
                "usage",
                {"prompt_tokens": 0, "completion_tokens": 0, "total_tokens": 0},
            )
            yield _make_event("done", done_data)
            return

        plan = plan_result.plan
        active_query = plan.standalone_query
        subquestions = list(plan.subquestions) or [active_query]
        reference_clarification = extract_prior_clarification_context(history)

        # 2. Stage: Retrieving (lock-free revision snapshot + hybrid retrieval + rerank + pack)
        try:
            expected_knowledge_revision = await self._snapshot_knowledge_revision(
                workspace_id=workspace_id,
                user_id=user_id,
            )
        except asyncio.CancelledError:
            raise
        except Exception as exc:  # noqa: BLE001
            logger.warning("V2 knowledge revision snapshot failed (%s).", exc.__class__.__name__)
            err_ev, done_ev = self._error_events(
                code="RETRIEVAL_FAILED",
                message="Failed to inspect saved knowledge state. Please retry.",
                retryable=True,
                condensed_query=active_query,
            )
            yield err_ev
            yield done_ev
            return

        yield _make_event(
            "status",
            {"stage": "retrieving", "message": "Retrieving saved knowledge..."},
        )
        try:
            evidence_pack = await self._retrieve_rerank_and_pack(
                workspace_id=workspace_id,
                user_id=user_id,
                plan=plan,
            )
        except asyncio.CancelledError:
            raise
        except (RerankerProviderError, NvidiaProviderError) as exc:
            logger.warning("V2 rerank/embed provider failure (%s).", exc.__class__.__name__)
            err_ev, done_ev = self._error_events(
                code="PROVIDER_UNAVAILABLE",
                message=str(exc) or "Model provider unavailable during retrieval.",
                retryable=True,
                condensed_query=active_query,
            )
            yield err_ev
            yield done_ev
            return
        except Exception as exc:  # noqa: BLE001
            logger.warning("V2 retrieval failed (%s).", exc.__class__.__name__)
            err_ev, done_ev = self._error_events(
                code="RETRIEVAL_FAILED",
                message=f"Saved-knowledge retrieval failed ({exc.__class__.__name__}).",
                retryable=True,
                condensed_query=active_query,
            )
            yield err_ev
            yield done_ev
            return

        # 3. Stage: Checking Evidence (sufficiency assessment + 1 corrective round + exhaustive scan)
        yield _make_event(
            "status",
            {"stage": "checking_evidence", "message": "Checking evidence sufficiency..."},
        )

        async def _corrective_retrieve(corrective_queries: Sequence[str]) -> Any:
            variants = [q.strip() for q in corrective_queries if isinstance(q, str) and q.strip()][:4]
            if not variants:
                return evidence_pack
            corrective_plan = QueryPlan(
                original_query=variants[0],
                standalone_query=variants[0],
                intent=plan.intent,
                exact_terms=list(plan.exact_terms),
                time_scope=plan.time_scope,
                subquestions=list(plan.subquestions),
                retrieval_variants=variants,
            )
            return await self._retrieve_rerank_and_pack(
                workspace_id=workspace_id,
                user_id=user_id,
                plan=corrective_plan,
            )

        try:
            sufficiency: SufficiencyEvaluationResult = await self._sufficiency_assessor.evaluate(
                query=active_query,
                subquestions=subquestions,
                evidence_pack=evidence_pack,
                corrective_retrieve_fn=_corrective_retrieve,
                scan_store=self._exhaustive_scan_store,
                workspace_id=workspace_id,
                user_id=user_id,
                intent=plan.intent,
                scan_terms=plan.exact_terms,
            )
        except asyncio.CancelledError:
            raise
        except SufficiencyProviderError as exc:
            logger.warning("V2 sufficiency assessor failure (%s).", exc.__class__.__name__)
            cause = exc.cause
            if isinstance(cause, Exception) and not isinstance(
                cause, (NvidiaProviderError, RerankerProviderError, SufficiencyProviderError)
            ):
                code = "RETRIEVAL_FAILED"
            else:
                code = "PROVIDER_UNAVAILABLE"
            err_ev, done_ev = self._error_events(
                code=code,
                message=str(exc) or "Unable to complete evidence sufficiency assessment.",
                retryable=True,
                condensed_query=active_query,
            )
            yield err_ev
            yield done_ev
            return

        active_pack = sufficiency.evidence_pack
        surviving_passages = tuple(getattr(active_pack, "passages", ()) or ())
        prompt_versions: dict[str, str] = {
            "query_planner": plan_result.prompt_version,
            "evidence_assessor": sufficiency.prompt_version,
        }

        if (
            sufficiency.final_outcome == FinalSufficiencyOutcome.UNSUPPORTED
            and not surviving_passages
        ):
            no_ans_ev, done_ev = self._no_answer_events(
                condensed_query=active_query,
                retrieved_count=0,
                outcome=sufficiency.final_outcome.value,
                prompt_versions=prompt_versions,
            )
            yield no_ans_ev
            yield done_ev
            return

        # 4. Stage: Generating (server-side ONLY — zero SSE tokens emitted)
        yield _make_event(
            "status",
            {"stage": "generating", "message": "Drafting grounded answer..."},
        )
        try:
            composed = await self._answer_composer.compose(
                query=active_query,
                sufficiency_result=sufficiency,
                evidence_pack=active_pack,
                reference_clarification_label=reference_clarification,
            )
        except asyncio.CancelledError:
            raise
        except AnswerComposerProviderError as exc:
            logger.warning("V2 answer composer provider failure (%s).", exc.__class__.__name__)
            err_ev, done_ev = self._error_events(
                code="PROVIDER_UNAVAILABLE",
                message=str(exc) or "Answer generation provider is temporarily unavailable.",
                retryable=True,
                condensed_query=active_query,
                retrieved_count=len(surviving_passages),
            )
            yield err_ev
            yield done_ev
            return
        except AnswerComposerIncompleteError as exc:
            logger.warning("V2 answer composer incomplete draft (%s).", exc.__class__.__name__)
            err_ev, done_ev = self._error_events(
                code="GENERATION_INCOMPLETE",
                message="Unable to compose a complete grounded answer draft.",
                retryable=True,
                condensed_query=active_query,
                retrieved_count=len(surviving_passages),
            )
            yield err_ev
            yield done_ev
            return

        prompt_versions["answer_composer"] = composed.prompt_version

        if composed.is_no_answer:
            usage_payload = _estimate_v2_usage(
                token_counter=self._token_counter,
                query=raw_query,
                evidence_pack=active_pack,
                completion_text="",
            )
            no_ans_ev, done_ev = self._no_answer_events(
                condensed_query=active_query,
                retrieved_count=len(surviving_passages),
                outcome=sufficiency.final_outcome.value,
                prompt_versions=prompt_versions,
                usage=usage_payload,
            )
            yield no_ans_ev
            yield done_ev
            return

        if (
            composed.terminal_event == "clarification"
            and not repeat_suppressed
            and composed.rendered_text.strip()
        ):
            clarification_data = build_clarification_event_data(
                question=composed.rendered_text,
                request_id=request_id,
            )
            yield _make_event("clarification", clarification_data)
            done_data = build_clarification_done_data(
                condensed_query=active_query,
                prompt_version=composed.prompt_version,
                request_id=clarification_data["request_id"],
            )
            done_data["retrieval_metadata"]["pipeline_version"] = "v2"
            done_data["retrieval_metadata"]["prompt_versions"] = dict(prompt_versions)
            done_data.setdefault(
                "usage",
                {"prompt_tokens": 0, "completion_tokens": 0, "total_tokens": 0},
            )
            yield _make_event("done", done_data)
            return

        # 5. Stage: Verifying (full-prose VERIFY_MODEL + deterministic checks + max 1 repair)
        # Note: think_mode NEVER bypasses verification and NEVER exposes internal reasoning.
        yield _make_event(
            "status",
            {"stage": "verifying", "message": "Verifying citations and accuracy..."},
        )

        async def _repair_draft(
            *,
            draft: AnswerDraft,
            verification: Any,
            deterministic_issues: Sequence[DeterministicDraftIssue],
            evidence_pack: Any,
            question: str,
        ) -> AnswerDraft:
            del draft
            correction_notes = _format_repair_guidance(
                verification=verification,
                deterministic_issues=deterministic_issues,
            )
            repair_sufficiency = SufficiencyEvaluationResult(
                final_outcome=sufficiency.final_outcome,
                assessment=sufficiency.assessment,
                evidence_pack=evidence_pack,
                corrective_rounds_used=sufficiency.corrective_rounds_used,
                corrective_queries_run=list(sufficiency.corrective_queries_run),
                exhaustive_manifest=sufficiency.exhaustive_manifest,
                verified_citation_ids=list(sufficiency.verified_citation_ids),
                missing_information=list(
                    dict.fromkeys([*sufficiency.missing_information, *correction_notes])
                ),
                provider_error=sufficiency.provider_error,
                prompt_version=sufficiency.prompt_version,
                repair_attempts=sufficiency.repair_attempts,
                llm_calls=sufficiency.llm_calls,
                downgraded=sufficiency.downgraded,
            )
            try:
                repaired = await self._answer_composer.compose(
                    query=question,
                    sufficiency_result=repair_sufficiency,
                    evidence_pack=evidence_pack,
                    reference_clarification_label=reference_clarification,
                )
            except AnswerComposerProviderError as exc:
                raise AnswerVerifierProviderError(
                    str(exc),
                    cause=exc.cause or exc,
                ) from exc
            except AnswerComposerIncompleteError as exc:
                raise ValueError(str(exc)) from exc
            return repaired.draft

        try:
            gate_result = await self._verification_gate.verify_and_release(
                question=active_query,
                draft=composed.draft,
                evidence_pack=active_pack,
                repair_fn=_repair_draft,
            )
        except asyncio.CancelledError:
            raise
        except AnswerVerifierProviderError as exc:
            logger.warning("V2 answer verifier provider failure (%s).", exc.__class__.__name__)
            err_ev, done_ev = self._error_events(
                code="PROVIDER_UNAVAILABLE",
                message=str(exc) or "Answer verification provider is temporarily unavailable.",
                retryable=True,
                condensed_query=active_query,
                retrieved_count=len(surviving_passages),
            )
            yield err_ev
            yield done_ev
            return

        prompt_versions["answer_verifier"] = gate_result.prompt_version

        if gate_result.status == "unable_to_verify" or not (gate_result.approved_text or "").strip():
            err_ev, done_ev = self._error_events(
                code="VERIFICATION_FAILED",
                message="Unable to verify a grounded answer from your saved knowledge.",
                retryable=True,
                condensed_query=active_query,
                retrieved_count=len(surviving_passages),
                extra_metadata={
                    "verification_status": gate_result.status,
                    "prompt_versions": prompt_versions,
                },
            )
            yield err_ev
            yield done_ev
            return

        # 6. Pre-release PostgreSQL Recheck (P10.S3.T1)
        cited_eids = _collect_cited_evidence_ids(gate_result, active_pack)
        evidence_refs = _build_evidence_refs(cited_eids, active_pack)

        recheck_result: dict[str, Any] = {"valid": True, "stale_reasons": []}
        if self._recheck_store is not None:
            try:
                recheck_result = await self._recheck_store.recheck_evidence_revisions(
                    workspace_id=workspace_id,
                    user_id=user_id,
                    evidence_refs=evidence_refs,
                    expected_knowledge_revision=expected_knowledge_revision,
                )
            except asyncio.CancelledError:
                raise
            except Exception as exc:  # noqa: BLE001
                logger.warning("V2 pre-release PG recheck failed (%s).", exc.__class__.__name__)
                err_ev, done_ev = self._error_events(
                    code="RETRIEVAL_FAILED",
                    message="Failed to verify saved-knowledge freshness before release.",
                    retryable=True,
                    condensed_query=active_query,
                    retrieved_count=len(surviving_passages),
                )
                yield err_ev
                yield done_ev
                return

            if not bool(recheck_result.get("valid", False)):
                stale_reasons = list(recheck_result.get("stale_reasons") or [])
                err_ev, done_ev = self._error_events(
                    code="KNOWLEDGE_CHANGED",
                    message=(
                        "Saved knowledge was updated or deleted while preparing your answer. "
                        "Please retry."
                    ),
                    retryable=True,
                    condensed_query=active_query,
                    retrieved_count=len(surviving_passages),
                    extra_error_data={"stale_reasons": stale_reasons},
                    extra_metadata={
                        "stale_reasons": stale_reasons,
                        "verification_status": gate_result.status,
                        "prompt_versions": prompt_versions,
                    },
                )
                yield err_ev
                yield done_ev
                return

        # 7. Approved Progressive Delivery & Snapshot Metadata (P10.S3.T2, T3)
        approved_text = _strip_lone_surrogates(gate_result.approved_text or "")
        snapshot_checked_at = _clean_str(recheck_result.get("checked_at")) or datetime.now(
            UTC
        ).isoformat()

        for piece in _iter_unicode_chunks(approved_text, self._emit_chunk_size_chars):
            yield _make_event("token", {"token": piece})

        passage_lookup = _build_passage_lookup(active_pack)
        citations: list[dict[str, Any]] = []
        for eid in cited_eids:
            passage = passage_lookup.get(eid)
            if passage is None:
                continue
            cit = _build_citation_dict(
                eid,
                passage,
                snapshot_checked_at=snapshot_checked_at,
            )
            citations.append(cit)
            yield _make_event("citation", cit)

        usage_payload = _estimate_v2_usage(
            token_counter=self._token_counter,
            query=raw_query,
            evidence_pack=active_pack,
            completion_text=approved_text,
        )

        claim_evidence_map = {
            claim_id: [span.model_dump(mode="json") for span in spans]
            for claim_id, spans in gate_result.claim_evidence_spans.items()
        }

        yield _make_event(
            "done",
            {
                "finish_reason": "stop",
                "condensed_query": active_query,
                "retrieved_count": len(surviving_passages),
                "citation_count": len(citations),
                "retrieval_metadata": {
                    "pipeline_version": "v2",
                    "snapshot_checked_at": snapshot_checked_at,
                    "snapshot_disclaimer": SNAPSHOT_DISCLAIMER,
                    "verification_status": gate_result.status,
                    "approved_answer": approved_text,
                    "claim_evidence_map": claim_evidence_map,
                    "outcome": sufficiency.final_outcome.value,
                    "prompt_versions": prompt_versions,
                    "threshold_used": self._reranker.relevance_threshold,
                    "threshold_source": self._reranker.threshold_source,
                    "expected_knowledge_revision": expected_knowledge_revision,
                    "think_mode": bool(think_mode),
                },
                "usage": usage_payload,
            },
        )


__all__ = [
    "DEFAULT_EMIT_CHUNK_SIZE_CHARS",
    "SNAPSHOT_DISCLAIMER",
    "PgV2PreReleaseRecheckStore",
    "V2PreReleaseRecheckStore",
    "V2RagPipeline",
    "load_calibrated_rerank_threshold",
]
