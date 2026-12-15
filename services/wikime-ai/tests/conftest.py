"""Shared fixtures and deterministic test doubles for wikime-ai unit & integration tests."""

from __future__ import annotations

import math
import sys
import uuid
from collections.abc import AsyncIterator, Mapping, Sequence
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any, Literal, TypeVar

from pydantic import BaseModel

_SERVICE_ROOT = Path(__file__).resolve().parents[1]
_WIKIME_DB_ROOT = _SERVICE_ROOT.parent / "wikime-db"
for _path in (_SERVICE_ROOT, _WIKIME_DB_ROOT):
    if str(_path) not in sys.path:
        sys.path.insert(0, str(_path))

from app.nvidia.schemas import RerankResult  # noqa: E402
from wikime_db.repositories.ingest import (  # noqa: E402
    VALID_DRAFT_TRANSITIONS,
    InvalidDraftTransitionError,
    RevisionConflictError,
)
from wikime_db.repositories.jobs import compute_backoff_seconds  # noqa: E402
from wikime_db.vector_store import (  # noqa: E402
    DEFAULT_QDRANT_COLLECTION_NAME,
    EMBEDDING_DIMENSION,
    VectorPoint,
    VectorSearchHit,
)

TModel = TypeVar("TModel", bound=BaseModel)


def cosine_similarity(a: Sequence[float], b: Sequence[float]) -> float:
    dot = sum(x * y for x, y in zip(a, b))
    na = math.sqrt(sum(x * x for x in a))
    nb = math.sqrt(sum(y * y for y in b))
    if na == 0.0 or nb == 0.0:
        return 0.0
    return dot / (na * nb)


def make_unit_vector(dim: int = EMBEDDING_DIMENSION, hot_indices: Sequence[int] = (0,)) -> list[float]:
    vec = [0.0] * dim
    for idx in hot_indices:
        vec[idx % dim] = 1.0
    norm = math.sqrt(sum(v * v for v in vec)) or 1.0
    return [v / norm for v in vec]


class FakeVectorIndex:
    """In-memory VectorIndex double honoring tenant, role, status, and score filters."""

    def __init__(
        self,
        *,
        collection_name: str = DEFAULT_QDRANT_COLLECTION_NAME,
        dimension: int = EMBEDDING_DIMENSION,
    ) -> None:
        self._collection_name = collection_name
        self._dimension = dimension
        self.points: dict[str, dict[str, Any]] = {}
        self.fail_on_upsert: Exception | None = None
        self.fail_on_delete: Exception | None = None
        self.fail_on_reconcile: Exception | None = None
        self.fail_on_search: Exception | None = None
        self.search_calls: list[dict[str, Any]] = []

    @property
    def collection_name(self) -> str:
        return self._collection_name

    @property
    def dimension(self) -> int:
        return self._dimension

    async def ensure_collection(self) -> None:
        return None

    async def upsert_version_points(
        self,
        *,
        points: Sequence[VectorPoint],
    ) -> list[uuid.UUID]:
        if self.fail_on_upsert is not None:
            raise self.fail_on_upsert
        ids: list[uuid.UUID] = []
        for point in points:
            if len(point.vector) != self._dimension:
                raise ValueError(
                    f"Vector dimension mismatch: expected {self._dimension}, got {len(point.vector)}."
                )
            pid = point.resolved_point_id()
            ids.append(pid)
            self.points[str(pid)] = {
                "id": str(pid),
                "vector": [float(v) for v in point.vector],
                "payload": point.to_payload(),
            }
        return ids

    async def search(
        self,
        *,
        query_vector: Sequence[float],
        workspace_id: uuid.UUID | str,
        user_id: uuid.UUID | str,
        limit: int = 20,
        vector_roles: Sequence[str] | None = None,
        status: str = "INDEXED",
        score_threshold: float | None = None,
        exclude_item_ids: Sequence[uuid.UUID | str] | None = None,
    ) -> list[VectorSearchHit]:
        if self.fail_on_search is not None:
            raise self.fail_on_search
        self.search_calls.append(
            {
                "workspace_id": str(workspace_id),
                "user_id": str(user_id),
                "limit": limit,
                "vector_roles": list(vector_roles) if vector_roles else None,
                "status": status,
                "score_threshold": score_threshold,
            }
        )
        ws = str(workspace_id)
        uid = str(user_id)
        roles = set(vector_roles) if vector_roles else None
        excl = {str(x) for x in (exclude_item_ids or ())}

        hits: list[VectorSearchHit] = []
        for rec in self.points.values():
            p = rec["payload"]
            if p.get("workspace_id") != ws or p.get("user_id") != uid:
                continue
            if p.get("status") != status:
                continue
            if roles is not None and p.get("vector_role") not in roles:
                continue
            if p.get("item_id") in excl:
                continue
            score = cosine_similarity(query_vector, rec["vector"])
            if score_threshold is not None and score < score_threshold:
                continue
            hits.append(
                VectorSearchHit(point_id=rec["id"], score=score, payload=dict(p))
            )

        hits.sort(key=lambda h: h.score, reverse=True)
        return hits[: max(1, int(limit))]

    async def swap_item_version(
        self,
        *,
        workspace_id: uuid.UUID | str,
        user_id: uuid.UUID | str,
        item_id: uuid.UUID | str,
        new_version_id: uuid.UUID | str,
        new_points: Sequence[VectorPoint],
    ) -> list[uuid.UUID]:
        ids = await self.upsert_version_points(points=new_points)
        await self.reconcile_item_vectors(
            workspace_id=workspace_id,
            user_id=user_id,
            item_id=item_id,
            active_version_id=new_version_id,
        )
        return ids

    async def delete_item_vectors(
        self,
        *,
        workspace_id: uuid.UUID | str,
        user_id: uuid.UUID | str,
        item_id: uuid.UUID | str,
        item_version_id: uuid.UUID | str | None = None,
    ) -> None:
        if self.fail_on_delete is not None:
            raise self.fail_on_delete
        ws = str(workspace_id)
        uid = str(user_id)
        iid = str(item_id)
        vid = str(item_version_id) if item_version_id is not None else None
        to_delete = [
            pid
            for pid, rec in self.points.items()
            if rec["payload"].get("workspace_id") == ws
            and rec["payload"].get("user_id") == uid
            and rec["payload"].get("item_id") == iid
            and (vid is None or rec["payload"].get("item_version_id") == vid)
        ]
        for pid in to_delete:
            del self.points[pid]

    async def reconcile_item_vectors(
        self,
        *,
        workspace_id: uuid.UUID | str,
        user_id: uuid.UUID | str,
        item_id: uuid.UUID | str,
        active_version_id: uuid.UUID | str | None,
    ) -> int:
        if self.fail_on_reconcile is not None:
            raise self.fail_on_reconcile
        ws = str(workspace_id)
        uid = str(user_id)
        iid = str(item_id)
        active = str(active_version_id) if active_version_id is not None else None
        to_delete = [
            pid
            for pid, rec in self.points.items()
            if rec["payload"].get("workspace_id") == ws
            and rec["payload"].get("user_id") == uid
            and rec["payload"].get("item_id") == iid
            and (active is None or rec["payload"].get("item_version_id") != active)
        ]
        for pid in to_delete:
            del self.points[pid]
        return len(to_delete)


class FakeModelProvider:
    """Deterministic ModelProvider double recording calls and supporting fault injection."""

    def __init__(self, *, dimension: int = EMBEDDING_DIMENSION) -> None:
        self.dimension = dimension
        self.embed_calls: list[dict[str, Any]] = []
        self.structured_calls: list[dict[str, Any]] = []
        self.rerank_calls: list[dict[str, Any]] = []
        self.stream_calls: list[dict[str, Any]] = []

        self.embed_fn: Any = None
        self.structured_handlers: dict[str, Any] = {}
        self.rerank_fn: Any = None
        self.stream_fn: Any = None

    async def embed_texts(
        self,
        texts: Sequence[str],
        *,
        input_type: Literal["passage", "query"],
        model: str | None = None,
    ) -> list[list[float]]:
        self.embed_calls.append(
            {"texts": list(texts), "input_type": input_type, "model": model}
        )
        if self.embed_fn is not None:
            res = self.embed_fn(texts, input_type=input_type, model=model)
            if hasattr(res, "__await__"):
                return await res
            return res
        return [make_unit_vector(self.dimension, (0,)) for _ in texts]

    async def generate_structured(
        self,
        *,
        messages: Sequence[dict[str, Any]],
        response_model: type[TModel],
        model: str | None = None,
        temperature: float = 0.0,
        max_tokens: int | None = None,
        json_schema_name: str | None = None,
    ) -> TModel:
        self.structured_calls.append(
            {
                "messages": list(messages),
                "response_model": response_model.__name__,
                "model": model,
                "temperature": temperature,
                "max_tokens": max_tokens,
            }
        )
        handler = self.structured_handlers.get(response_model.__name__)
        if handler is not None:
            if callable(handler):
                res = handler(messages, response_model)
                if hasattr(res, "__await__"):
                    res = await res
                if isinstance(res, response_model):
                    return res
                return response_model.model_validate(res)
            return response_model.model_validate(handler)

        if response_model.__name__ == "StructuredDocumentExtraction":
            return response_model.model_validate(
                {
                    "title": "Extracted Memory",
                    "summary": "Structured summary of the uploaded document.",
                    "topics": ["Knowledge"],
                    "entities": ["WikiMe"],
                    "claims": ["WikiMe stores structured memories."],
                }
            )
        if response_model.__name__ == "CondensedQueryOutput":
            return response_model.model_validate({"standalone_query": "condensed query"})
        if response_model.__name__ == "IntentClassificationOutput":
            return response_model.model_validate(
                {
                    "intent": "memory_question",
                    "clarification_question": None,
                    "proposed_save_text": None,
                }
            )
        raise ValueError(f"No handler configured for {response_model.__name__}")

    async def rerank_passages(
        self,
        query: str,
        passages: Sequence[str],
        *,
        model: str | None = None,
        top_n: int | None = None,
    ) -> list[RerankResult]:
        self.rerank_calls.append(
            {"query": query, "passages": list(passages), "model": model, "top_n": top_n}
        )
        if self.rerank_fn is not None:
            res = self.rerank_fn(query, passages, model=model, top_n=top_n)
            if hasattr(res, "__await__"):
                return await res
            return res
        results = [
            RerankResult(
                index=idx,
                text=text,
                raw_score=2.0 - idx * 0.1,
                score=max(0.0, min(1.0, 0.9 - idx * 0.05)),
            )
            for idx, text in enumerate(passages)
        ]
        if top_n is not None:
            return results[:top_n]
        return results

    async def stream_chat(
        self,
        *,
        messages: Sequence[dict[str, Any]],
        model: str | None = None,
        temperature: float = 0.2,
        max_tokens: int | None = None,
        enable_thinking: bool | None = False,
        reasoning_effort: str | None = None,
    ) -> AsyncIterator[str]:
        self.stream_calls.append(
            {
                "messages": list(messages),
                "model": model,
                "temperature": temperature,
                "max_tokens": max_tokens,
                "enable_thinking": enable_thinking,
                "reasoning_effort": reasoning_effort,
            }
        )
        if self.stream_fn is not None:
            async for chunk in self.stream_fn(
                messages=messages,
                model=model,
                temperature=temperature,
                enable_thinking=enable_thinking,
            ):
                yield chunk
            return
        for tok in ["Grounded ", "answer ", "[E1]."]:
            yield tok


class InMemoryKnowledgeStore:
    """In-memory implementation of wikime_db repositories for unit/integration tests."""

    def __init__(self) -> None:
        self.drafts: dict[uuid.UUID, dict[str, Any]] = {}
        self.sources: dict[uuid.UUID, dict[str, Any]] = {}
        self.jobs: dict[uuid.UUID, dict[str, Any]] = {}
        self.items: dict[uuid.UUID, dict[str, Any]] = {}
        self.versions: dict[uuid.UUID, dict[str, Any]] = {}
        self.chunks: dict[uuid.UUID, dict[str, Any]] = {}
        self.conflicts: dict[uuid.UUID, dict[str, Any]] = {}
        self.audit_logs: list[dict[str, Any]] = []

    # ---- JobRepository methods ----
    async def enqueue_job(
        self,
        *,
        workspace_id: uuid.UUID | str,
        user_id: uuid.UUID | str,
        job_type: str,
        ingest_id: uuid.UUID | str | None = None,
        target_revision: int = 1,
        max_attempts: int = 5,
        payload: Mapping[str, Any] | None = None,
        next_attempt_at: datetime | None = None,
        now: datetime | None = None,
    ) -> dict[str, Any]:
        ts = now or datetime.now(UTC)
        jid = uuid.uuid4()
        job = {
            "id": jid,
            "ingest_id": uuid.UUID(str(ingest_id)) if ingest_id else None,
            "workspace_id": uuid.UUID(str(workspace_id)),
            "user_id": uuid.UUID(str(user_id)),
            "job_type": job_type,
            "status": "queued",
            "target_revision": int(target_revision),
            "attempt_count": 0,
            "max_attempts": int(max_attempts),
            "claim_owner": None,
            "claimed_at": None,
            "lease_expires_at": None,
            "heartbeat_at": None,
            "next_attempt_at": next_attempt_at or ts,
            "last_stage": None,
            "last_error_code": None,
            "last_error_message": None,
            "retryable": True,
            "payload": dict(payload or {}),
            "created_at": ts,
            "updated_at": ts,
        }
        self.jobs[jid] = job
        return dict(job)

    async def reap_exhausted_leases(self, *, now: datetime | None = None) -> int:
        ts = now or datetime.now(UTC)
        count = 0
        for job in self.jobs.values():
            if (
                job["status"] == "running"
                and job["lease_expires_at"] is not None
                and job["lease_expires_at"] <= ts
                and job["attempt_count"] >= job["max_attempts"]
            ):
                job["status"] = "dead_letter"
                job["lease_expires_at"] = None
                job["retryable"] = False
                job["last_error_code"] = job["last_error_code"] or "LEASE_EXHAUSTED"
                job["updated_at"] = ts
                count += 1
        return count

    async def claim_next_job(
        self,
        *,
        worker_id: str,
        job_types: Sequence[str] | None = None,
        lease_seconds: int = 120,
        now: datetime | None = None,
    ) -> dict[str, Any] | None:
        ts = now or datetime.now(UTC)
        due: list[dict[str, Any]] = []
        for job in self.jobs.values():
            if job_types and job["job_type"] not in job_types:
                continue
            if job["attempt_count"] >= job["max_attempts"]:
                continue
            is_due_queued = job["status"] in {"queued", "failed"} and job["next_attempt_at"] <= ts
            is_expired_lease = (
                job["status"] == "running"
                and job["lease_expires_at"] is not None
                and job["lease_expires_at"] <= ts
            )
            if is_due_queued or is_expired_lease:
                due.append(job)

        if not due:
            return None
        due.sort(key=lambda j: (j["next_attempt_at"], j["created_at"]))
        chosen = due[0]
        chosen["status"] = "running"
        chosen["claim_owner"] = worker_id
        chosen["claimed_at"] = ts
        chosen["heartbeat_at"] = ts
        chosen["lease_expires_at"] = ts + timedelta(seconds=lease_seconds)
        chosen["attempt_count"] += 1
        chosen["updated_at"] = ts
        return dict(chosen)

    async def heartbeat_job(
        self,
        *,
        job_id: uuid.UUID | str,
        worker_id: str,
        lease_seconds: int = 120,
        stage: str | None = None,
        now: datetime | None = None,
    ) -> bool:
        ts = now or datetime.now(UTC)
        job = self.jobs.get(uuid.UUID(str(job_id)))
        if not job or job["status"] != "running" or job["claim_owner"] != worker_id:
            return False
        job["heartbeat_at"] = ts
        job["lease_expires_at"] = ts + timedelta(seconds=lease_seconds)
        if stage is not None:
            job["last_stage"] = stage
        job["updated_at"] = ts
        return True

    async def complete_job(
        self,
        *,
        job_id: uuid.UUID | str,
        worker_id: str,
        stage: str | None = None,
        now: datetime | None = None,
    ) -> dict[str, Any] | None:
        ts = now or datetime.now(UTC)
        job = self.jobs.get(uuid.UUID(str(job_id)))
        if not job or job["status"] != "running" or job["claim_owner"] != worker_id:
            return None
        job["status"] = "completed"
        job["lease_expires_at"] = None
        job["heartbeat_at"] = ts
        if stage is not None:
            job["last_stage"] = stage
        job["last_error_code"] = None
        job["last_error_message"] = None
        job["updated_at"] = ts
        return dict(job)

    async def fail_job(
        self,
        *,
        job_id: uuid.UUID | str,
        worker_id: str,
        error_code: str,
        error_message: str,
        retryable: bool = True,
        stage: str | None = None,
        base_backoff_seconds: float = 5.0,
        max_backoff_seconds: float = 300.0,
        now: datetime | None = None,
    ) -> dict[str, Any] | None:
        ts = now or datetime.now(UTC)
        job = self.jobs.get(uuid.UUID(str(job_id)))
        if not job or job["status"] != "running" or job["claim_owner"] != worker_id:
            return None
        exhausted = job["attempt_count"] >= job["max_attempts"]
        if not retryable or exhausted:
            job["status"] = "dead_letter"
            job["next_attempt_at"] = ts
        else:
            job["status"] = "failed"
            delay = compute_backoff_seconds(
                job["attempt_count"],
                base_seconds=base_backoff_seconds,
                max_seconds=max_backoff_seconds,
            )
            job["next_attempt_at"] = ts + timedelta(seconds=delay)
        job["lease_expires_at"] = None
        if stage is not None:
            job["last_stage"] = stage
        job["last_error_code"] = error_code
        job["last_error_message"] = error_message
        job["retryable"] = bool(retryable)
        job["updated_at"] = ts
        return dict(job)

    # ---- IngestRepository methods ----
    async def create_draft(
        self,
        *,
        workspace_id: uuid.UUID | str,
        user_id: uuid.UUID | str,
        raw_text_input: str | None = None,
        sources: Sequence[Mapping[str, Any]] = (),
        expires_in_days: int = 7,
        now: datetime | None = None,
    ) -> dict[str, Any]:
        ts = now or datetime.now(UTC)
        did = uuid.uuid4()
        expires_at = ts + timedelta(days=expires_in_days)
        draft = {
            "id": did,
            "workspace_id": uuid.UUID(str(workspace_id)),
            "user_id": uuid.UUID(str(user_id)),
            "item_id": None,
            "item_version_id": None,
            "status": "QUEUED",
            "review_revision": 1,
            "raw_text_input": raw_text_input,
            "proposed_title": None,
            "proposed_summary": None,
            "proposed_topics": [],
            "proposed_entities": [],
            "proposed_claims": [],
            "warnings": [],
            "analyzed_at": None,
            "failure_stage": None,
            "failure_code": None,
            "failure_message": None,
            "retryable": False,
            "expires_at": expires_at,
            "created_at": ts,
            "updated_at": ts,
        }
        self.drafts[did] = draft
        inserted_sources: list[dict[str, Any]] = []
        for src in sources:
            sid = uuid.uuid4()
            srow = {
                "id": sid,
                "ingest_id": did,
                "item_id": None,
                "item_version_id": None,
                "workspace_id": draft["workspace_id"],
                "user_id": draft["user_id"],
                "source_kind": src["source_kind"],
                "original_filename": src.get("original_filename"),
                "declared_mime": src.get("declared_mime"),
                "detected_mime": src.get("detected_mime"),
                "byte_size": int(src.get("byte_size", 0)),
                "sha256_hash": src["sha256_hash"],
                "storage_key": src.get("storage_key"),
                "page_count": src.get("page_count"),
                "char_count": int(src.get("char_count", 0)),
                "extraction_status": src.get("extraction_status", "PENDING"),
                "extraction_error_code": None,
                "extraction_error_message": None,
                "extraction_metadata": dict(src.get("extraction_metadata") or {}),
                "expires_at": src.get("expires_at", expires_at),
                "deleted_at": None,
                "created_at": ts,
            }
            self.sources[sid] = srow
            inserted_sources.append(dict(srow))
        out = dict(draft)
        out["sources"] = inserted_sources
        return out

    async def get_draft(
        self,
        *,
        ingest_id: uuid.UUID | str,
        workspace_id: uuid.UUID | str,
        user_id: uuid.UUID | str,
    ) -> dict[str, Any] | None:
        did = uuid.UUID(str(ingest_id))
        ws = uuid.UUID(str(workspace_id))
        uid = uuid.UUID(str(user_id))
        draft = self.drafts.get(did)
        if not draft or draft["workspace_id"] != ws or draft["user_id"] != uid:
            return None
        out = dict(draft)
        out["sources"] = [
            dict(s)
            for s in self.sources.values()
            if s["ingest_id"] == did and s["deleted_at"] is None
        ]
        return out

    async def transition_status(
        self,
        *,
        ingest_id: uuid.UUID | str,
        to_status: str,
        now: datetime | None = None,
    ) -> dict[str, Any]:
        ts = now or datetime.now(UTC)
        did = uuid.UUID(str(ingest_id))
        draft = self.drafts.get(did)
        if not draft:
            raise LookupError(f"Draft {did} not found.")
        allowed = VALID_DRAFT_TRANSITIONS.get(draft["status"], frozenset())
        if to_status not in allowed:
            raise InvalidDraftTransitionError(f"{draft['status']} -> {to_status}")
        draft["status"] = to_status
        draft["updated_at"] = ts
        return dict(draft)

    async def save_analysis_result(
        self,
        *,
        ingest_id: uuid.UUID | str,
        proposed_title: str,
        proposed_summary: str,
        proposed_topics: Sequence[str] = (),
        proposed_entities: Sequence[str] = (),
        proposed_claims: Sequence[Any] = (),
        warnings: Sequence[Any] = (),
        item_id: uuid.UUID | str | None = None,
        item_version_id: uuid.UUID | str | None = None,
        now: datetime | None = None,
    ) -> dict[str, Any]:
        ts = now or datetime.now(UTC)
        did = uuid.UUID(str(ingest_id))
        draft = self.drafts[did]
        if draft["status"] not in {"ANALYZING", "EXTRACTING", "QUEUED"}:
            raise InvalidDraftTransitionError(draft["status"])
        draft.update(
            {
                "status": "AWAITING_REVIEW",
                "proposed_title": proposed_title,
                "proposed_summary": proposed_summary,
                "proposed_topics": list(proposed_topics),
                "proposed_entities": list(proposed_entities),
                "proposed_claims": list(proposed_claims),
                "warnings": list(warnings),
                "analyzed_at": ts,
                "failure_stage": None,
                "failure_code": None,
                "failure_message": None,
                "retryable": False,
                "updated_at": ts,
            }
        )
        if item_id is not None:
            draft["item_id"] = uuid.UUID(str(item_id))
        if item_version_id is not None:
            draft["item_version_id"] = uuid.UUID(str(item_version_id))
        return dict(draft)

    async def update_draft_review(
        self,
        *,
        ingest_id: uuid.UUID | str,
        workspace_id: uuid.UUID | str,
        user_id: uuid.UUID | str,
        expected_revision: int,
        title: str | None = None,
        summary: str | None = None,
        now: datetime | None = None,
    ) -> dict[str, Any]:
        ts = now or datetime.now(UTC)
        did = uuid.UUID(str(ingest_id))
        draft = self.drafts[did]
        if draft["review_revision"] != expected_revision:
            raise RevisionConflictError("stale revision", latest_draft=dict(draft))
        if title is not None:
            draft["proposed_title"] = title
        if summary is not None:
            draft["proposed_summary"] = summary
        draft["review_revision"] += 1
        draft["updated_at"] = ts
        return dict(draft)

    async def mark_failed(
        self,
        *,
        ingest_id: uuid.UUID | str,
        failure_stage: str,
        failure_code: str,
        failure_message: str,
        retryable: bool = True,
        now: datetime | None = None,
    ) -> dict[str, Any]:
        ts = now or datetime.now(UTC)
        did = uuid.UUID(str(ingest_id))
        draft = self.drafts[did]
        draft.update(
            {
                "status": "FAILED",
                "failure_stage": failure_stage,
                "failure_code": failure_code,
                "failure_message": failure_message,
                "retryable": bool(retryable),
                "updated_at": ts,
            }
        )
        return dict(draft)

    async def mark_indexed(
        self,
        *,
        ingest_id: uuid.UUID | str,
        item_id: uuid.UUID | str,
        item_version_id: uuid.UUID | str,
        now: datetime | None = None,
        conn: Any = None,
    ) -> dict[str, Any]:
        del conn
        ts = now or datetime.now(UTC)
        did = uuid.UUID(str(ingest_id))
        draft = self.drafts[did]
        draft.update(
            {
                "status": "INDEXED",
                "item_id": uuid.UUID(str(item_id)),
                "item_version_id": uuid.UUID(str(item_version_id)),
                "updated_at": ts,
            }
        )
        return dict(draft)

    async def update_upload_source_extraction(
        self,
        *,
        source_id: uuid.UUID | str,
        extraction_status: str,
        page_count: int | None = None,
        char_count: int = 0,
        error_code: str | None = None,
        error_message: str | None = None,
        metadata: Mapping[str, Any] | None = None,
        item_id: uuid.UUID | str | None = None,
        item_version_id: uuid.UUID | str | None = None,
        conn: Any = None,
    ) -> dict[str, Any]:
        del conn
        src = self.sources[uuid.UUID(str(source_id))]
        src["extraction_status"] = extraction_status
        if page_count is not None:
            src["page_count"] = page_count
        src["char_count"] = char_count
        src["extraction_error_code"] = error_code
        src["extraction_error_message"] = error_message
        if metadata is not None:
            src["extraction_metadata"] = dict(metadata)
        if item_id is not None:
            src["item_id"] = uuid.UUID(str(item_id))
        if item_version_id is not None:
            src["item_version_id"] = uuid.UUID(str(item_version_id))
        return dict(src)

    async def expire_stale_drafts(
        self,
        *,
        now: datetime | None = None,
        limit: int = 100,
    ) -> list[dict[str, Any]]:
        ts = now or datetime.now(UTC)
        expired: list[dict[str, Any]] = []
        for draft in list(self.drafts.values())[:limit]:
            if (
                draft["expires_at"] is not None
                and draft["expires_at"] <= ts
                and draft["status"] in {"QUEUED", "AWAITING_REVIEW", "FAILED"}
            ):
                draft["status"] = "DISCARDED"
                draft["updated_at"] = ts
                srcs = []
                for s in self.sources.values():
                    if s["ingest_id"] == draft["id"] and s["deleted_at"] is None:
                        s["deleted_at"] = ts
                        srcs.append(dict(s))
                out = dict(draft)
                out["sources"] = srcs
                expired.append(out)
        return expired

    # ---- MemoryRepository methods ----
    async def publish_item_version(
        self,
        *,
        workspace_id: uuid.UUID | str,
        user_id: uuid.UUID | str,
        org_id: uuid.UUID | str | None = None,
        title: str,
        summary: str,
        extracted_text: str,
        source_kind: str = "file",
        normalized_content_hash: str | None = None,
        topics: Sequence[str] = (),
        entities: Sequence[str] = (),
        claims: Sequence[Any] = (),
        model_metadata: Mapping[str, Any] | None = None,
        chunks: Sequence[Mapping[str, Any]] = (),
        target_item_id: uuid.UUID | str | None = None,
        created_from_version_id: uuid.UUID | str | None = None,
        canonical_url: str | None = None,
        now: datetime | None = None,
        conn: Any = None,
    ) -> dict[str, Any]:
        del conn
        ts = now or datetime.now(UTC)
        ws = uuid.UUID(str(workspace_id))
        uid = uuid.UUID(str(user_id))
        prev_version_id: uuid.UUID | None = None

        if target_item_id is None:
            item_id = uuid.uuid4()
            version_number = 1
            item = {
                "id": item_id,
                "user_id": uid,
                "org_id": org_id,
                "workspace_id": ws,
                "canonical_url": canonical_url,
                "title": title,
                "status": "indexed",
                "summary": summary,
                "source_kind": source_kind,
                "lifecycle_status": "INDEXED",
                "current_version_id": None,
                "normalized_content_hash": normalized_content_hash,
                "created_at": ts,
                "updated_at": ts,
                "deleted_at": None,
            }
            self.items[item_id] = item
        else:
            item_id = uuid.UUID(str(target_item_id))
            item = self.items[item_id]
            prev_version_id = (
                uuid.UUID(str(created_from_version_id))
                if created_from_version_id
                else item["current_version_id"]
            )
            if prev_version_id and prev_version_id in self.versions:
                self.versions[prev_version_id]["status"] = "SUPERSEDED"
            existing_vers = [v for v in self.versions.values() if v["item_id"] == item_id]
            version_number = max((v["version_number"] for v in existing_vers), default=0) + 1

        version_id = uuid.uuid4()
        version = {
            "id": version_id,
            "item_id": item_id,
            "workspace_id": ws,
            "user_id": uid,
            "version_number": version_number,
            "title": title,
            "summary": summary,
            "topics": list(topics),
            "entities": list(entities),
            "claims": list(claims),
            "extracted_text": extracted_text,
            "normalized_content_hash": normalized_content_hash,
            "model_metadata": dict(model_metadata or {}),
            "status": "INDEXED",
            "created_from_version_id": prev_version_id,
            "created_at": ts,
            "approved_at": ts,
            "indexed_at": ts,
        }
        self.versions[version_id] = version
        item.update(
            {
                "title": title,
                "summary": summary,
                "status": "indexed",
                "source_kind": source_kind,
                "lifecycle_status": "INDEXED",
                "current_version_id": version_id,
                "normalized_content_hash": normalized_content_hash,
                "deleted_at": None,
                "updated_at": ts,
            }
        )

        inserted_chunks: list[dict[str, Any]] = []
        for idx, ch in enumerate(chunks):
            cid = uuid.uuid4()
            crow = {
                "id": cid,
                "item_id": item_id,
                "item_version_id": version_id,
                "workspace_id": ws,
                "user_id": uid,
                "upload_source_id": ch.get("upload_source_id"),
                "source_filename": ch.get("source_filename"),
                "chunk_index": int(ch.get("chunk_index", idx)),
                "page_number": ch.get("page_number"),
                "section_heading": ch.get("section_heading"),
                "paragraph_start": ch.get("paragraph_start"),
                "paragraph_end": ch.get("paragraph_end"),
                "char_start": ch.get("char_start"),
                "char_end": ch.get("char_end"),
                "line_start": ch.get("line_start"),
                "line_end": ch.get("line_end"),
                "token_count": int(ch.get("token_count", 0)),
                "chunk_text": ch["chunk_text"],
                "qdrant_point_id": ch.get("qdrant_point_id"),
                "created_at": ts,
            }
            self.chunks[cid] = crow
            inserted_chunks.append(dict(crow))

        return {
            "item": dict(item),
            "version": dict(version),
            "chunks": inserted_chunks,
            "previous_version_id": prev_version_id,
        }

    async def mark_item_superseded(
        self,
        *,
        item_id: uuid.UUID | str,
        workspace_id: uuid.UUID | str,
        user_id: uuid.UUID | str,
        now: datetime | None = None,
        conn: Any = None,
    ) -> dict[str, Any] | None:
        del conn
        ts = now or datetime.now(UTC)
        iid = uuid.UUID(str(item_id))
        item = self.items.get(iid)
        if not item or item["workspace_id"] != uuid.UUID(str(workspace_id)) or item["user_id"] != uuid.UUID(str(user_id)):
            return None
        item["lifecycle_status"] = "SUPERSEDED"
        item["status"] = "superseded"
        item["updated_at"] = ts
        if item["current_version_id"] in self.versions:
            self.versions[item["current_version_id"]]["status"] = "SUPERSEDED"
        return dict(item)

    async def find_exact_hash_matches(
        self,
        *,
        workspace_id: uuid.UUID | str,
        user_id: uuid.UUID | str,
        normalized_content_hash: str,
        exclude_item_id: uuid.UUID | str | None = None,
    ) -> list[dict[str, Any]]:
        ws = uuid.UUID(str(workspace_id))
        uid = uuid.UUID(str(user_id))
        excl = uuid.UUID(str(exclude_item_id)) if exclude_item_id else None
        out = []
        for item in self.items.values():
            if (
                item["workspace_id"] == ws
                and item["user_id"] == uid
                and item["deleted_at"] is None
                and item["lifecycle_status"] == "INDEXED"
                and item["normalized_content_hash"] == normalized_content_hash
                and (excl is None or item["id"] != excl)
            ):
                ver = self.versions.get(item["current_version_id"]) or {}
                out.append(
                    {
                        "id": item["id"],
                        "title": item["title"],
                        "summary": item["summary"],
                        "current_version_id": item["current_version_id"],
                        "normalized_content_hash": item["normalized_content_hash"],
                        "version_number": ver.get("version_number", 1),
                        "claims": list(ver.get("claims") or []),
                    }
                )
        return out

    async def get_items_indexed_since(
        self,
        *,
        workspace_id: uuid.UUID | str,
        user_id: uuid.UUID | str,
        since: datetime,
    ) -> list[dict[str, Any]]:
        ws = uuid.UUID(str(workspace_id))
        uid = uuid.UUID(str(user_id))
        out = []
        for item in self.items.values():
            if (
                item["workspace_id"] == ws
                and item["user_id"] == uid
                and item["deleted_at"] is None
                and item["lifecycle_status"] == "INDEXED"
            ):
                ver = self.versions.get(item["current_version_id"])
                if ver and ver["indexed_at"] >= since:
                    out.append(
                        {
                            "id": item["id"],
                            "title": item["title"],
                            "summary": item["summary"],
                            "current_version_id": item["current_version_id"],
                            "normalized_content_hash": item["normalized_content_hash"],
                            "indexed_at": ver["indexed_at"],
                            "claims": list(ver.get("claims") or []),
                        }
                    )
        return out

    async def get_memory_detail(
        self,
        *,
        item_id: uuid.UUID | str,
        workspace_id: uuid.UUID | str,
        user_id: uuid.UUID | str,
    ) -> dict[str, Any] | None:
        iid = uuid.UUID(str(item_id))
        ws = uuid.UUID(str(workspace_id))
        uid = uuid.UUID(str(user_id))
        item = self.items.get(iid)
        if not item or item["workspace_id"] != ws or item["user_id"] != uid or item["deleted_at"] is not None:
            return None
        out = dict(item)
        out["version"] = dict(self.versions[item["current_version_id"]]) if item["current_version_id"] in self.versions else None
        return out

    async def list_memories(
        self,
        *,
        workspace_id: uuid.UUID | str,
        user_id: uuid.UUID | str,
        query: str | None = None,
        limit: int = 20,
        offset: int = 0,
    ) -> tuple[list[dict[str, Any]], int]:
        del query
        ws = uuid.UUID(str(workspace_id))
        uid = uuid.UUID(str(user_id))
        matched = [
            dict(i)
            for i in self.items.values()
            if i["workspace_id"] == ws
            and i["user_id"] == uid
            and i["deleted_at"] is None
            and i["lifecycle_status"] == "INDEXED"
        ]
        return matched[offset : offset + limit], len(matched)

    async def verify_indexed_chunks(
        self,
        *,
        workspace_id: uuid.UUID | str,
        user_id: uuid.UUID | str,
        chunk_ids: Sequence[uuid.UUID | str] = (),
        item_version_ids: Sequence[uuid.UUID | str] = (),
    ) -> list[dict[str, Any]]:
        ws = uuid.UUID(str(workspace_id))
        uid = uuid.UUID(str(user_id))
        cid_set = {uuid.UUID(str(c)) for c in chunk_ids}
        vid_set = {uuid.UUID(str(v)) for v in item_version_ids}
        rows: list[dict[str, Any]] = []
        for ch in self.chunks.values():
            if ch["workspace_id"] != ws or ch["user_id"] != uid:
                continue
            item = self.items.get(ch["item_id"])
            ver = self.versions.get(ch["item_version_id"])
            if not item or not ver:
                continue
            if item["deleted_at"] is not None or item["lifecycle_status"] != "INDEXED":
                continue
            if item["current_version_id"] != ver["id"] or ver["status"] != "INDEXED":
                continue
            if ch["id"] not in cid_set and ch["item_version_id"] not in vid_set:
                continue
            row = dict(ch)
            row["item_title"] = item["title"]
            row["item_summary"] = item["summary"]
            row["source_kind"] = item["source_kind"]
            row["canonical_url"] = item.get("canonical_url")
            row["version_number"] = ver["version_number"]
            rows.append(row)
        rows.sort(key=lambda r: (str(r["item_version_id"]), int(r["chunk_index"])))
        return rows

    async def search_chunks_fts(
        self,
        *,
        workspace_id: uuid.UUID | str,
        user_id: uuid.UUID | str,
        query_text: str,
        limit: int = 20,
    ) -> list[dict[str, Any]]:
        ws = uuid.UUID(str(workspace_id))
        uid = uuid.UUID(str(user_id))
        terms = [t.strip(".,?!:;\"'()[]{}").casefold() for t in query_text.split() if len(t.strip()) >= 2]
        if not terms:
            return []
        scored: list[tuple[float, dict[str, Any]]] = []
        for ch in self.chunks.values():
            if ch["workspace_id"] != ws or ch["user_id"] != uid:
                continue
            item = self.items.get(ch["item_id"])
            ver = self.versions.get(ch["item_version_id"])
            if not item or not ver:
                continue
            if item["deleted_at"] is not None or item["lifecycle_status"] != "INDEXED":
                continue
            if item["current_version_id"] != ver["id"] or ver["status"] != "INDEXED":
                continue
            haystack = f"{ch.get('section_heading') or ''} {ch['chunk_text']}".casefold()
            hits = sum(1 for term in terms if term in haystack)
            if hits <= 0:
                continue
            row = dict(ch)
            row["item_title"] = item["title"]
            row["item_summary"] = item["summary"]
            row["source_kind"] = item["source_kind"]
            row["canonical_url"] = item.get("canonical_url")
            row["version_number"] = ver["version_number"]
            row["fts_score"] = float(hits) / len(terms)
            scored.append((row["fts_score"], row))

        scored.sort(key=lambda x: (-x[0], int(x[1]["chunk_index"])))
        return [r for _, r in scored[:limit]]

    async def fetch_adjacent_chunks(
        self,
        *,
        workspace_id: uuid.UUID | str,
        user_id: uuid.UUID | str,
        item_version_id: uuid.UUID | str,
        chunk_indices: Sequence[int],
        window: int = 1,
    ) -> list[dict[str, Any]]:
        ws = uuid.UUID(str(workspace_id))
        uid = uuid.UUID(str(user_id))
        vid = uuid.UUID(str(item_version_id))
        target = {
            idx + d
            for idx in chunk_indices
            for d in range(-window, window + 1)
            if idx + d >= 0
        }
        rows: list[dict[str, Any]] = []
        for ch in self.chunks.values():
            if ch["workspace_id"] != ws or ch["user_id"] != uid or ch["item_version_id"] != vid:
                continue
            if ch["chunk_index"] not in target:
                continue
            item = self.items.get(ch["item_id"])
            if not item or item["deleted_at"] is not None or item["lifecycle_status"] != "INDEXED":
                continue
            if item["current_version_id"] != vid:
                continue
            row = dict(ch)
            row["item_title"] = item["title"]
            row["canonical_url"] = item.get("canonical_url")
            rows.append(row)
        rows.sort(key=lambda r: int(r["chunk_index"]))
        return rows

    # ---- ConflictRepository methods ----
    async def create_conflict(
        self,
        *,
        ingest_id: uuid.UUID | str,
        workspace_id: uuid.UUID | str,
        user_id: uuid.UUID | str,
        existing_item_id: uuid.UUID | str,
        existing_version_id: uuid.UUID | str | None = None,
        review_revision: int = 1,
        conflict_scope: str = "upload_review",
        match_kind: str,
        similarity_score: float,
        requires_resolution: bool = True,
        claim_comparison: Mapping[str, Any] | None = None,
        now: datetime | None = None,
    ) -> dict[str, Any]:
        ts = now or datetime.now(UTC)
        cid = uuid.uuid4()
        rec = {
            "id": cid,
            "ingest_id": uuid.UUID(str(ingest_id)),
            "workspace_id": uuid.UUID(str(workspace_id)),
            "user_id": uuid.UUID(str(user_id)),
            "existing_item_id": uuid.UUID(str(existing_item_id)),
            "existing_version_id": uuid.UUID(str(existing_version_id))
            if existing_version_id
            else None,
            "review_revision": int(review_revision),
            "conflict_scope": conflict_scope,
            "match_kind": match_kind,
            "similarity_score": float(similarity_score),
            "requires_resolution": bool(requires_resolution),
            "claim_comparison": dict(claim_comparison or {}),
            "resolution_status": "PENDING",
            "resolution_action": None,
            "resolved_at": None,
            "created_at": ts,
            "updated_at": ts,
        }
        self.conflicts[cid] = rec
        return dict(rec)

    async def get_resolved_actions_for_ingest(
        self,
        *,
        ingest_id: uuid.UUID | str,
        review_revision: int,
        actions: Sequence[str] | None = None,
    ) -> list[dict[str, Any]]:
        iid = uuid.UUID(str(ingest_id))
        action_set = set(actions) if actions else None
        return [
            dict(c)
            for c in self.conflicts.values()
            if c["ingest_id"] == iid
            and c["review_revision"] == int(review_revision)
            and c["resolution_status"] == "RESOLVED"
            and (action_set is None or c["resolution_action"] in action_set)
        ]

    # ---- AuditRepository methods ----
    async def append_event(
        self,
        *,
        action: str,
        workspace_id: uuid.UUID | str | None = None,
        actor_id: uuid.UUID | str | None = None,
        user_id: uuid.UUID | str | None = None,
        resource_type: str | None = None,
        resource_id: str | None = None,
        payload: Mapping[str, Any] | None = None,
        now: datetime | None = None,
        conn: Any = None,
    ) -> dict[str, Any]:
        del conn
        ts = now or datetime.now(UTC)
        entry = {
            "id": uuid.uuid4(),
            "action": action,
            "workspace_id": workspace_id,
            "actor_id": actor_id or user_id,
            "resource_type": resource_type,
            "resource_id": resource_id,
            "payload": dict(payload or {}),
            "created_at": ts,
        }
        self.audit_logs.append(entry)
        return dict(entry)
