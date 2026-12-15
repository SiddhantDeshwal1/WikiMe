"""Comprehensive tests for Phase 10 Stage 10.3 (`P10.S3.T1`–`P10.S3.GATE`) verified v2 delivery pipeline."""

from __future__ import annotations

import json
import sys
import unicodedata
import uuid
from collections.abc import AsyncIterator, Mapping, Sequence
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import httpx
import pytest
from pydantic import BaseModel
from wikime_db.contracts import (
    AnswerBlock,
    AnswerDraft,
    AnswerOutcome,
    AnswerVerification,
    ClaimVerdict,
    DraftClaim,
    EvidenceAssessment,
    EvidenceOutcome,
    ReleaseDecision,
    SubquestionAssessment,
    VerificationVerdict,
)
from wikime_db.vector_store import VectorPoint, make_point_id

_TESTS_DIR = Path(__file__).resolve().parent
_SERVICE_ROOT = _TESTS_DIR.parent
for _p in (_SERVICE_ROOT, _TESTS_DIR):
    if str(_p) not in sys.path:
        sys.path.insert(0, str(_p))

from app.config import Settings
from app.main import _build_runtime_components, create_app
from app.nvidia.schemas import (
    NvidiaRateLimitError,
    RerankResult,
    StructuredTruncationError,
)
from app.rag import (
    NO_ANSWER_MESSAGE,
    SNAPSHOT_DISCLAIMER,
    EvidenceSufficiencyAssessor,
    HybridRetriever,
    PgV2PreReleaseRecheckStore,
    QueryCondenser,
    QueryPlanner,
    RagPipeline,
    V2AnswerComposer,
    V2AnswerVerificationGate,
    V2EvidencePackBuilder,
    V2HybridRetriever,
    V2PreReleaseRecheckStore,
    V2RagPipeline,
    V2Reranker,
    load_calibrated_rerank_threshold,
)
from app.rag.query_planner import _PlannerLlmOutput
from conftest import FakeVectorIndex, make_unit_vector


def _parse_sse_events(body_text: str) -> list[tuple[str, dict[str, Any]]]:
    events: list[tuple[str, dict[str, Any]]] = []
    for block in body_text.strip().split("\n\n"):
        if not block.strip():
            continue
        ev_name = ""
        ev_data: dict[str, Any] = {}
        for line in block.splitlines():
            if line.startswith("event:"):
                ev_name = line[len("event:") :].strip()
            elif line.startswith("data:"):
                ev_data = json.loads(line[len("data:") :].strip())
        if ev_name:
            events.append((ev_name, ev_data))
    return events


class InMemoryV2PipelineStore:
    """In-memory v2 PG store supporting retrieval, expansion, and pre-release revision rechecks."""

    def __init__(self) -> None:
        self.knowledge_revision_by_workspace: dict[str, int] = {}
        self.sources: dict[str, dict[str, Any]] = {}
        self.items: dict[str, dict[str, Any]] = {}
        self.versions: dict[str, dict[str, Any]] = {}
        self.builds: dict[str, dict[str, Any]] = {}
        self.chunks: dict[str, dict[str, Any]] = {}
        self.historical_assertions: list[dict[str, Any]] = []
        self.recheck_calls: list[dict[str, Any]] = []
        self.on_before_recheck: Any = None
        self.fail_on_search: Exception | None = None
        self.fail_on_recheck: Exception | None = None

    def seed_active_chunk(
        self,
        *,
        workspace_id: uuid.UUID,
        user_id: uuid.UUID,
        title: str,
        exact_text: str,
        filename: str | None = "notes.md",
        source_url: str | None = None,
        chunk_index: int = 0,
        knowledge_revision: int = 1,
    ) -> dict[str, Any]:
        ws_str = str(workspace_id)
        uid_str = str(user_id)
        item_id = str(uuid.uuid4())
        ver_id = str(uuid.uuid4())
        build_id = str(uuid.uuid4())
        src_rev_id = str(uuid.uuid4())
        chunk_id = str(uuid.uuid4())
        block_id = str(uuid.uuid4())

        self.knowledge_revision_by_workspace[ws_str] = knowledge_revision
        self.sources[src_rev_id] = {
            "id": src_rev_id,
            "workspace_id": ws_str,
            "user_id": uid_str,
            "deleted_at": None,
        }
        self.items[item_id] = {
            "id": item_id,
            "workspace_id": ws_str,
            "user_id": uid_str,
            "title": title,
            "current_version_id": ver_id,
            "active_knowledge_build_id": build_id,
            "lifecycle_status": "INDEXED",
            "deleted_at": None,
            "canonical_url": source_url,
        }
        self.versions[ver_id] = {
            "id": ver_id,
            "item_id": item_id,
            "workspace_id": ws_str,
            "user_id": uid_str,
            "status": "INDEXED",
            "version_number": 1,
        }
        self.builds[build_id] = {
            "id": build_id,
            "item_version_id": ver_id,
            "workspace_id": ws_str,
            "user_id": uid_str,
            "state": "ACTIVE",
        }
        self.chunks[chunk_id] = {
            "id": chunk_id,
            "chunk_id": chunk_id,
            "build_id": build_id,
            "item_id": item_id,
            "item_version_id": ver_id,
            "source_revision_id": src_rev_id,
            "workspace_id": ws_str,
            "user_id": uid_str,
            "chunk_index": chunk_index,
            "item_title": title,
            "title": title,
            "source_filename": filename,
            "canonical_url": source_url,
            "exact_text": exact_text,
            "contextual_prefix": f"[Source: {title}]",
            "retrieval_text": f"[Source: {title}]\n{exact_text}",
            "exact_token_count": max(1, len(exact_text.split())),
            "retrieval_token_count": max(1, len(exact_text.split()) + 3),
            "parent_block_id": block_id,
            "section_heading_path": [title],
            "source_spans": [
                {
                    "block_id": block_id,
                    "source_revision_id": src_rev_id,
                    "start": 0,
                    "end": len(exact_text),
                    "quotation": exact_text,
                }
            ],
            "build_state": "ACTIVE",
            "deleted_at": None,
            "source_deleted_at": None,
        }
        return {
            "item_id": item_id,
            "item_version_id": ver_id,
            "build_id": build_id,
            "source_revision_id": src_rev_id,
            "chunk_id": chunk_id,
            "block_id": block_id,
        }

    def delete_source(self, source_revision_id: str) -> None:
        self.sources[source_revision_id]["deleted_at"] = datetime.now(UTC)
        for chunk in self.chunks.values():
            if chunk["source_revision_id"] == source_revision_id:
                chunk["source_deleted_at"] = datetime.now(UTC)

    def supersede_item_version(self, item_id: str) -> str:
        item = self.items[item_id]
        old_ver_id = item["current_version_id"]
        self.versions[old_ver_id]["status"] = "SUPERSEDED"
        new_ver_id = str(uuid.uuid4())
        new_build_id = str(uuid.uuid4())
        self.versions[new_ver_id] = {
            "id": new_ver_id,
            "item_id": item_id,
            "workspace_id": item["workspace_id"],
            "user_id": item["user_id"],
            "status": "INDEXED",
            "version_number": 2,
        }
        self.builds[new_build_id] = {
            "id": new_build_id,
            "item_version_id": new_ver_id,
            "workspace_id": item["workspace_id"],
            "user_id": item["user_id"],
            "state": "ACTIVE",
        }
        item["current_version_id"] = new_ver_id
        item["active_knowledge_build_id"] = new_build_id
        ws = item["workspace_id"]
        self.knowledge_revision_by_workspace[ws] = (
            self.knowledge_revision_by_workspace.get(ws, 1) + 1
        )
        return new_ver_id

    async def get_workspace_knowledge_revision(
        self,
        *,
        workspace_id: uuid.UUID | str,
        user_id: uuid.UUID | str | None = None,
    ) -> int | None:
        del user_id
        return self.knowledge_revision_by_workspace.get(str(workspace_id), 1)

    async def search_active_chunks_fts(
        self,
        *,
        workspace_id: uuid.UUID | str,
        user_id: uuid.UUID | str,
        query_text: str,
        limit: int = 40,
    ) -> list[dict[str, Any]]:
        if self.fail_on_search is not None:
            raise self.fail_on_search
        ws = str(workspace_id)
        uid = str(user_id)
        q_tokens = {t.casefold() for t in query_text.split() if len(t) >= 2}
        matches: list[dict[str, Any]] = []
        for chunk in self.chunks.values():
            if chunk["workspace_id"] != ws or chunk["user_id"] != uid:
                continue
            item = self.items[chunk["item_id"]]
            src = self.sources[chunk["source_revision_id"]]
            if (
                src["deleted_at"] is not None
                or item["deleted_at"] is not None
                or item["lifecycle_status"] != "INDEXED"
                or item["current_version_id"] != chunk["item_version_id"]
                or item["active_knowledge_build_id"] != chunk["build_id"]
            ):
                continue
            hay = f"{chunk['title']} {chunk['exact_text']}".casefold()
            if not q_tokens or any(tok in hay for tok in q_tokens):
                matches.append(dict(chunk))
        return matches[:limit]

    async def search_exact_identifiers(
        self,
        *,
        workspace_id: uuid.UUID | str,
        user_id: uuid.UUID | str,
        terms: Sequence[str],
        limit: int = 20,
    ) -> list[dict[str, Any]]:
        if self.fail_on_search is not None:
            raise self.fail_on_search
        ws = str(workspace_id)
        uid = str(user_id)
        matches: list[dict[str, Any]] = []
        for chunk in self.chunks.values():
            if chunk["workspace_id"] != ws or chunk["user_id"] != uid:
                continue
            item = self.items[chunk["item_id"]]
            src = self.sources[chunk["source_revision_id"]]
            if (
                src["deleted_at"] is not None
                or item["deleted_at"] is not None
                or item["current_version_id"] != chunk["item_version_id"]
            ):
                continue
            if any(term in chunk["exact_text"] for term in terms):
                matches.append(dict(chunk))
        return matches[:limit]

    async def search_child_chunks_for_versions(
        self,
        *,
        workspace_id: uuid.UUID | str,
        user_id: uuid.UUID | str,
        item_version_ids: Sequence[uuid.UUID | str],
        query_text: str = "",
        per_document_limit: int = 8,
        build_ids: Sequence[uuid.UUID | str] = (),
    ) -> list[dict[str, Any]]:
        del query_text, build_ids
        ws = str(workspace_id)
        uid = str(user_id)
        allowed_vers = {str(v) for v in item_version_ids}
        return [
            dict(c)
            for c in self.chunks.values()
            if c["workspace_id"] == ws
            and c["user_id"] == uid
            and c["item_version_id"] in allowed_vers
            and self.sources[c["source_revision_id"]]["deleted_at"] is None
        ][:per_document_limit]

    async def verify_v2_chunks(
        self,
        *,
        workspace_id: uuid.UUID | str,
        user_id: uuid.UUID | str,
        chunk_ids: Sequence[uuid.UUID | str] = (),
        chunk_keys: Sequence[tuple[uuid.UUID | str, uuid.UUID | str, int]] = (),
    ) -> list[dict[str, Any]]:
        ws = str(workspace_id)
        uid = str(user_id)
        cid_set = {str(c) for c in chunk_ids}
        key_set = {(str(b), str(s), int(i)) for b, s, i in chunk_keys}
        verified: list[dict[str, Any]] = []
        for chunk in self.chunks.values():
            if chunk["workspace_id"] != ws or chunk["user_id"] != uid:
                continue
            item = self.items[chunk["item_id"]]
            src = self.sources[chunk["source_revision_id"]]
            if (
                src["deleted_at"] is not None
                or item["deleted_at"] is not None
                or item["lifecycle_status"] != "INDEXED"
                or item["current_version_id"] != chunk["item_version_id"]
                or item["active_knowledge_build_id"] != chunk["build_id"]
            ):
                continue
            key = (chunk["build_id"], chunk["source_revision_id"], chunk["chunk_index"])
            if chunk["id"] in cid_set or key in key_set:
                verified.append(dict(chunk))
        return verified

    async def search_historical_assertions(
        self,
        *,
        workspace_id: uuid.UUID | str,
        user_id: uuid.UUID | str,
        query_text: str,
        terms: Sequence[str] = (),
        limit: int = 20,
    ) -> list[dict[str, Any]]:
        del query_text, terms
        ws = str(workspace_id)
        uid = str(user_id)
        rows = [
            dict(a)
            for a in self.historical_assertions
            if a.get("workspace_id") == ws and a.get("user_id") == uid
        ]
        return rows[:limit]

    async def fetch_neighbor_chunks(
        self,
        *,
        workspace_id: uuid.UUID | str,
        user_id: uuid.UUID | str,
        build_id: uuid.UUID | str,
        source_revision_id: uuid.UUID | str,
        target_indices: Sequence[int],
    ) -> list[dict[str, Any]]:
        del workspace_id, user_id, build_id, source_revision_id, target_indices
        return []

    async def fetch_parent_blocks_for_chunks(
        self,
        *,
        workspace_id: uuid.UUID | str,
        user_id: uuid.UUID | str,
        source_revision_id: uuid.UUID | str,
        block_ids: Sequence[uuid.UUID | str],
    ) -> list[dict[str, Any]]:
        del workspace_id, user_id, source_revision_id, block_ids
        return []

    async def fetch_chunk_assertions_and_conflicts(
        self,
        *,
        workspace_id: uuid.UUID | str,
        user_id: uuid.UUID | str,
        item_version_ids: Sequence[uuid.UUID | str],
        source_revision_ids: Sequence[uuid.UUID | str],
    ) -> list[dict[str, Any]]:
        del workspace_id, user_id, item_version_ids, source_revision_ids
        return []

    async def recheck_evidence_revisions(
        self,
        *,
        workspace_id: uuid.UUID | str,
        user_id: uuid.UUID | str,
        evidence_refs: Sequence[Mapping[str, Any]],
        expected_knowledge_revision: int | None = None,
    ) -> dict[str, Any]:
        if callable(self.on_before_recheck):
            self.on_before_recheck()
        self.recheck_calls.append(
            {
                "workspace_id": str(workspace_id),
                "user_id": str(user_id),
                "evidence_refs": [dict(r) for r in evidence_refs],
                "expected_knowledge_revision": expected_knowledge_revision,
            }
        )
        if self.fail_on_recheck is not None:
            raise self.fail_on_recheck

        ws = str(workspace_id)
        uid = str(user_id)
        stale_reasons: list[str] = []

        for ref in evidence_refs:
            srid = ref.get("source_revision_id")
            item_id = ref.get("item_id")
            ver_id = ref.get("item_version_id")
            build_id = ref.get("build_id")
            is_hist = bool(ref.get("is_historical", False))

            src = self.sources.get(str(srid)) if srid else None
            if src is None or src["workspace_id"] != ws or src["user_id"] != uid or src["deleted_at"] is not None:
                stale_reasons.append(f"source_deleted:{srid}")
                continue

            item = self.items.get(str(item_id)) if item_id else None
            if item is None or item["deleted_at"] is not None or item["lifecycle_status"] == "DELETED":
                stale_reasons.append(f"item_deleted:{item_id}")
                continue

            if is_hist:
                ver = self.versions.get(str(ver_id)) if ver_id else None
                if ver is not None and ver["status"] in {"DELETED", "DISCARDED"}:
                    stale_reasons.append(f"historical_version_deleted:{ver_id}")
                continue

            if item["current_version_id"] != ver_id:
                stale_reasons.append(f"version_superseded:{item_id}")
            elif build_id and item["active_knowledge_build_id"] != build_id:
                stale_reasons.append(f"build_superseded:{item_id}")

        actual_kr = self.knowledge_revision_by_workspace.get(ws, 1)
        active_refs = [r for r in evidence_refs if not bool(r.get("is_historical", False))]
        if (
            expected_knowledge_revision is not None
            and active_refs
            and actual_kr != expected_knowledge_revision
        ):
            stale_reasons.append(
                f"knowledge_revision_changed:{expected_knowledge_revision}->{actual_kr}"
            )

        return {
            "valid": len(stale_reasons) == 0,
            "stale_reasons": stale_reasons,
            "checked_at": datetime.now(UTC).isoformat(),
            "knowledge_revision": actual_kr,
        }


class ScriptedV2ModelProvider:
    """Scripted model provider supporting embed, rerank, and per-stage structured calls."""

    def __init__(self, *, dimension: int = 2048) -> None:
        self.dimension = dimension
        self.structured_calls: list[dict[str, Any]] = []
        self.embed_calls: list[dict[str, Any]] = []
        self.rerank_calls: list[dict[str, Any]] = []
        self.stream_calls: list[dict[str, Any]] = []
        self.handlers: dict[str, Any] = {}
        self.rerank_fn: Any = None
        self.embed_fn: Any = None
        self.on_structured_call: Any = None

    async def embed_texts(
        self,
        texts: Sequence[str],
        *,
        input_type: str,
        model: str | None = None,
    ) -> list[list[float]]:
        self.embed_calls.append({"texts": list(texts), "input_type": input_type, "model": model})
        if self.embed_fn is not None:
            res = self.embed_fn(texts, input_type=input_type, model=model)
            return await res if hasattr(res, "__await__") else res
        return [make_unit_vector(self.dimension, (0,)) for _ in texts]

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
            return await res if hasattr(res, "__await__") else res
        results = [
            RerankResult(
                index=idx,
                text=text,
                raw_score=3.0 - idx * 0.1,
                score=max(0.0, min(1.0, 0.95 - idx * 0.05)),
            )
            for idx, text in enumerate(passages)
        ]
        return results[:top_n] if top_n is not None else results

    async def generate_structured(
        self,
        *,
        messages: Sequence[dict[str, Any]],
        response_model: type[BaseModel],
        model: str | None = None,
        temperature: float = 0.0,
        max_tokens: int | None = None,
        json_schema_name: str | None = None,
    ) -> BaseModel:
        if callable(self.on_structured_call):
            self.on_structured_call(response_model.__name__)
        self.structured_calls.append(
            {
                "response_model": response_model.__name__,
                "model": model,
                "temperature": temperature,
                "max_tokens": max_tokens,
                "json_schema_name": json_schema_name,
                "messages": list(messages),
            }
        )
        handler = self.handlers.get(response_model.__name__)
        if handler is None:
            raise ValueError(f"No scripted handler for {response_model.__name__}")
        if isinstance(handler, list):
            if not handler:
                raise AssertionError(f"Exhausted scripted responses for {response_model.__name__}")
            item = handler.pop(0)
            if isinstance(item, Exception):
                raise item
            if callable(item):
                res = item(messages, response_model)
                res = await res if hasattr(res, "__await__") else res
            else:
                res = item
        elif callable(handler):
            res = handler(messages, response_model)
            res = await res if hasattr(res, "__await__") else res
        elif isinstance(handler, Exception):
            raise handler
        else:
            res = handler

        if isinstance(res, response_model):
            return res
        return response_model.model_validate(res)

    async def stream_chat(
        self,
        *,
        messages: Sequence[dict[str, Any]],
        model: str | None = None,
        temperature: float = 0.2,
        max_tokens: int | None = None,
        enable_thinking: bool = False,
    ) -> AsyncIterator[str]:
        self.stream_calls.append(
            {
                "messages": list(messages),
                "model": model,
                "temperature": temperature,
                "max_tokens": max_tokens,
                "enable_thinking": enable_thinking,
            }
        )
        for tok in ["legacy ", "v1 ", "token [E1]."]:
            yield tok


def _build_v2_pipeline(
    store: InMemoryV2PipelineStore,
    vec_index: FakeVectorIndex,
    provider: ScriptedV2ModelProvider,
    *,
    relevance_threshold: float | None = None,
    emit_chunk_size_chars: int = 16,
    recheck_store: V2PreReleaseRecheckStore | None = None,
) -> V2RagPipeline:
    threshold, threshold_source = load_calibrated_rerank_threshold(
        explicit_threshold=relevance_threshold
    )
    return V2RagPipeline(
        query_planner=QueryPlanner(provider, max_repairs=0),
        retriever=V2HybridRetriever(
            embedding_model=provider,
            vector_index=vec_index,
            evidence_store=store,
        ),
        reranker=V2Reranker(
            provider,
            relevance_threshold=threshold,
            threshold_source=threshold_source,
        ),
        evidence_pack_builder=V2EvidencePackBuilder(expansion_store=store),
        sufficiency_assessor=EvidenceSufficiencyAssessor(provider, max_repairs=0),
        answer_composer=V2AnswerComposer(provider, max_repairs=0),
        verification_gate=V2AnswerVerificationGate(provider, max_repairs=1),
        recheck_store=recheck_store if recheck_store is not None else store,
        exhaustive_scan_store=store,
        emit_chunk_size_chars=emit_chunk_size_chars,
    )


async def _seed_fact(
    store: InMemoryV2PipelineStore,
    vec_index: FakeVectorIndex,
    *,
    ws_id: uuid.UUID,
    uid: uuid.UUID,
    title: str = "PostgreSQL Spec",
    exact_text: str = "PostgreSQL 16 runs on port 5432 in service wikime_db.",
) -> dict[str, Any]:
    seeded = store.seed_active_chunk(
        workspace_id=ws_id,
        user_id=uid,
        title=title,
        exact_text=exact_text,
    )
    await vec_index.upsert_version_points(
        points=[
            VectorPoint(
                item_id=uuid.UUID(seeded["item_id"]),
                item_version_id=uuid.UUID(seeded["item_version_id"]),
                workspace_id=ws_id,
                user_id=uid,
                vector_role="chunk",
                chunk_index=0,
                vector=make_unit_vector(),
                point_id=make_point_id(uuid.UUID(seeded["item_version_id"]), "chunk", 0),
                payload={
                    "chunk_id": seeded["chunk_id"],
                    "build_id": seeded["build_id"],
                    "source_revision_id": seeded["source_revision_id"],
                    "title": title,
                },
            )
        ]
    )
    return seeded


def _configure_happy_handlers(
    provider: ScriptedV2ModelProvider,
    *,
    query: str = "Which database port does WikiMe use?",
    answer_text: str = "PostgreSQL 16 runs on port 5432 in service wikime_db [E1].",
    claim_text: str = "PostgreSQL 16 runs on port 5432 in service wikime_db.",
) -> None:
    provider.handlers["_PlannerLlmOutput"] = _PlannerLlmOutput(
        original_query=query,
        standalone_query=query,
        intent="lookup",
        exact_terms=["5432", "wikime_db"],
        time_scope="current",
        subquestions=[query],
        retrieval_variants=[query],
    )
    provider.handlers["EvidenceAssessment"] = EvidenceAssessment(
        subquestions=[
            SubquestionAssessment(
                subquestion=query,
                outcome=EvidenceOutcome.COMPLETE,
                supporting_passage_ids=["E1"],
            )
        ],
        overall_outcome=EvidenceOutcome.COMPLETE,
    )
    provider.handlers["AnswerDraft"] = AnswerDraft(
        blocks=[
            AnswerBlock(
                text=answer_text,
                claims=[DraftClaim(claim_id="c1", text=claim_text, evidence_ids=["E1"])],
            )
        ],
        outcome=AnswerOutcome.COMPLETE,
    )
    provider.handlers["AnswerVerification"] = AnswerVerification(
        claim_verdicts=[
            ClaimVerdict(
                claim_id="c1",
                claim_text=claim_text,
                verdict=VerificationVerdict.SUPPORTED,
                supporting_evidence_ids=["E1"],
            )
        ],
        verified_evidence_map={"c1": ["E1"]},
        release_decision=ReleaseDecision.APPROVE,
    )


@pytest.mark.asyncio
async def test_verified_delivery_event_ordering_and_zero_pre_verification_tokens() -> None:
    ws_id = uuid.uuid4()
    uid = uuid.uuid4()
    store = InMemoryV2PipelineStore()
    vec_index = FakeVectorIndex()
    provider = ScriptedV2ModelProvider()
    seeded = await _seed_fact(store, vec_index, ws_id=ws_id, uid=uid)
    _configure_happy_handlers(provider)

    pipeline = _build_v2_pipeline(store, vec_index, provider, emit_chunk_size_chars=18)

    observed_events: list[Any] = []
    pre_release_checks: list[tuple[str, int]] = []

    def _record_stage_gate(model_name: str) -> None:
        token_or_cit = sum(1 for e in observed_events if e.event in {"token", "citation"})
        pre_release_checks.append((model_name, token_or_cit))

    def _record_recheck_gate() -> None:
        token_or_cit = sum(1 for e in observed_events if e.event in {"token", "citation"})
        pre_release_checks.append(("recheck", token_or_cit))

    provider.on_structured_call = _record_stage_gate
    store.on_before_recheck = _record_recheck_gate

    async for ev in pipeline.stream(
        workspace_id=ws_id,
        user_id=uid,
        query="Which database port does WikiMe use?",
    ):
        observed_events.append(ev)

    assert pre_release_checks == [
        ("_PlannerLlmOutput", 0),
        ("EvidenceAssessment", 0),
        ("AnswerDraft", 0),
        ("AnswerVerification", 0),
        ("recheck", 0),
    ]

    names = [e.event for e in observed_events]
    status_stages = [e.data["stage"] for e in observed_events if e.event == "status"]
    assert status_stages == [
        "understanding",
        "retrieving",
        "checking_evidence",
        "generating",
        "verifying",
    ]
    first_token_idx = names.index("token")
    last_status_idx = len(names) - 1 - names[::-1].index("status")
    assert first_token_idx > last_status_idx
    assert names.count("citation") == 1
    assert names.count("done") == 1
    assert names[-1] == "done"

    reassembled = "".join(e.data["token"] for e in observed_events if e.event == "token")
    assert reassembled == "PostgreSQL 16 runs on port 5432 in service wikime_db [E1]."

    cit = next(e.data for e in observed_events if e.event == "citation")
    assert cit["label"] == "E1"
    assert cit["item_id"] == seeded["item_id"]
    assert cit["item_version_id"] == seeded["item_version_id"]
    assert cit["source_revision_id"] == seeded["source_revision_id"]
    assert cit["build_id"] == seeded["build_id"]
    assert cit["chunk_id"] == seeded["chunk_id"]
    assert cit["chunk_index"] == 0
    assert cit["title"] == "PostgreSQL Spec"
    assert cit["filename"] == "notes.md"
    assert len(cit["source_spans"]) == 1
    assert cit["snapshot_checked_at"]

    done = observed_events[-1].data
    assert done["finish_reason"] == "stop"
    assert done["citation_count"] == 1
    meta = done["retrieval_metadata"]
    assert meta["pipeline_version"] == "v2"
    assert meta["snapshot_checked_at"] == cit["snapshot_checked_at"]
    assert meta["snapshot_disclaimer"] == SNAPSHOT_DISCLAIMER
    assert meta["verification_status"] == "approved"
    assert meta["approved_answer"] == reassembled
    assert "c1" in meta["claim_evidence_map"]
    assert meta["outcome"] == "supported"
    assert meta["threshold_source"] == "calibrated_dev"
    assert len(provider.stream_calls) == 0


@pytest.mark.asyncio
@pytest.mark.parametrize("mutation_kind", ["delete_source", "supersede_version"])
async def test_pre_release_knowledge_changed_cancels_delivery_and_emits_zero_tokens(
    mutation_kind: str,
) -> None:
    ws_id = uuid.uuid4()
    uid = uuid.uuid4()
    store = InMemoryV2PipelineStore()
    vec_index = FakeVectorIndex()
    provider = ScriptedV2ModelProvider()
    seeded = await _seed_fact(store, vec_index, ws_id=ws_id, uid=uid)
    _configure_happy_handlers(provider)

    def _mutate_mid_generation(model_name: str) -> None:
        if model_name == "AnswerVerification":
            if mutation_kind == "delete_source":
                store.delete_source(seeded["source_revision_id"])
            else:
                store.supersede_item_version(seeded["item_id"])

    provider.on_structured_call = _mutate_mid_generation
    pipeline = _build_v2_pipeline(store, vec_index, provider)

    events = [
        ev
        async for ev in pipeline.stream(
            workspace_id=ws_id,
            user_id=uid,
            query="Which database port does WikiMe use?",
        )
    ]

    assert all(e.event not in {"token", "citation", "no_answer"} for e in events)
    assert [e.event for e in events][-2:] == ["error", "done"]
    err = events[-2].data
    assert err["code"] == "KNOWLEDGE_CHANGED"
    assert err["retryable"] is True
    assert err["stale_reasons"]
    done = events[-1].data
    assert done["finish_reason"] == "error"
    assert done["citation_count"] == 0
    assert done["retrieval_metadata"]["error_code"] == "KNOWLEDGE_CHANGED"


@pytest.mark.asyncio
async def test_historical_exception_passes_when_superseded_but_fails_when_source_deleted() -> None:
    ws_id = uuid.uuid4()
    uid = uuid.uuid4()
    store = InMemoryV2PipelineStore()
    vec_index = FakeVectorIndex()
    provider = ScriptedV2ModelProvider()

    seeded = await _seed_fact(
        store,
        vec_index,
        ws_id=ws_id,
        uid=uid,
        title="Historical Config",
        exact_text="Legacy queue worker used port 6379 in v1.",
    )
    # Seed a historical assertion linked to the source revision so EvidencePack marks E1 historical.
    store.historical_assertions.append(
        {
            "workspace_id": str(ws_id),
            "user_id": str(uid),
            "assertion_id": str(uuid.uuid4()),
            "source_revision_id": seeded["source_revision_id"],
            "item_id": seeded["item_id"],
            "item_version_id": seeded["item_version_id"],
            "assertion_text": "Legacy queue worker used port 6379 in v1.",
            "assertion_status": "HISTORICAL",
            "effective_from": "2024-01-01",
            "effective_to": "2025-01-01",
            "item_title": "Historical Config",
        }
    )

    query = "What port did the historical v1 queue worker previously use?"
    _configure_happy_handlers(
        provider,
        query=query,
        answer_text="Previously, the legacy queue worker used port 6379 in v1 [E1].",
        claim_text="Legacy queue worker used port 6379 in v1.",
    )
    provider.handlers["_PlannerLlmOutput"] = _PlannerLlmOutput(
        original_query=query,
        standalone_query=query,
        intent="lookup",
        exact_terms=["6379"],
        time_scope="historical",
        subquestions=[query],
        retrieval_variants=[query],
    )

    # Supersede item version right before pre-release recheck; source revision stays non-deleted.
    def _supersede_before_recheck() -> None:
        store.supersede_item_version(seeded["item_id"])

    store.on_before_recheck = _supersede_before_recheck
    pipeline = _build_v2_pipeline(store, vec_index, provider)

    events_superseded = [
        ev
        async for ev in pipeline.stream(
            workspace_id=ws_id,
            user_id=uid,
            query=query,
        )
    ]
    assert events_superseded[-1].event == "done"
    assert events_superseded[-1].data["finish_reason"] == "stop"
    assert any(e.event == "token" for e in events_superseded)
    assert store.recheck_calls[-1]["evidence_refs"][0]["is_historical"] is True

    # Now delete the source revision itself in a fresh store -> historical exception MUST fail KNOWLEDGE_CHANGED.
    store_del = InMemoryV2PipelineStore()
    vec_del = FakeVectorIndex()
    prov_del = ScriptedV2ModelProvider()
    seeded_del = await _seed_fact(
        store_del,
        vec_del,
        ws_id=ws_id,
        uid=uid,
        title="Historical Config",
        exact_text="Legacy queue worker used port 6379 in v1.",
    )
    store_del.historical_assertions.append(
        {
            "workspace_id": str(ws_id),
            "user_id": str(uid),
            "assertion_id": str(uuid.uuid4()),
            "source_revision_id": seeded_del["source_revision_id"],
            "item_id": seeded_del["item_id"],
            "item_version_id": seeded_del["item_version_id"],
            "assertion_text": "Legacy queue worker used port 6379 in v1.",
            "assertion_status": "HISTORICAL",
            "effective_from": "2024-01-01",
            "effective_to": "2025-01-01",
            "item_title": "Historical Config",
        }
    )
    _configure_happy_handlers(
        prov_del,
        query=query,
        answer_text="Previously, the legacy queue worker used port 6379 in v1 [E1].",
        claim_text="Legacy queue worker used port 6379 in v1.",
    )
    prov_del.handlers["_PlannerLlmOutput"] = _PlannerLlmOutput(
        original_query=query,
        standalone_query=query,
        intent="lookup",
        exact_terms=["6379"],
        time_scope="historical",
        subquestions=[query],
        retrieval_variants=[query],
    )
    store_del.on_before_recheck = lambda: store_del.delete_source(
        seeded_del["source_revision_id"]
    )
    pipeline_del = _build_v2_pipeline(store_del, vec_del, prov_del)

    events_deleted = [
        ev
        async for ev in pipeline_del.stream(
            workspace_id=ws_id,
            user_id=uid,
            query=query,
        )
    ]
    assert all(e.event not in {"token", "citation"} for e in events_deleted)
    assert events_deleted[-2].event == "error"
    assert events_deleted[-2].data["code"] == "KNOWLEDGE_CHANGED"
    assert events_deleted[-1].data["finish_reason"] == "error"


@pytest.mark.asyncio
async def test_distinct_error_codes_vs_no_answer() -> None:
    ws_id = uuid.uuid4()
    uid = uuid.uuid4()

    # 1. Provider outage (Planner/Verifier/etc.) -> PROVIDER_UNAVAILABLE
    store1 = InMemoryV2PipelineStore()
    vec1 = FakeVectorIndex()
    prov1 = ScriptedV2ModelProvider()
    prov1.handlers["_PlannerLlmOutput"] = NvidiaRateLimitError("429 rate limit")
    pipe1 = _build_v2_pipeline(store1, vec1, prov1)
    ev1 = [ev async for ev in pipe1.stream(workspace_id=ws_id, user_id=uid, query="Port?")]
    assert [e.event for e in ev1] == ["status", "error", "done"]
    assert ev1[1].data["code"] == "PROVIDER_UNAVAILABLE"
    assert ev1[1].data["retryable"] is True
    assert ev1[2].data["finish_reason"] == "error"

    # 2. Retrieval outage (Qdrant/PG failure) -> RETRIEVAL_FAILED (never no_answer)
    store2 = InMemoryV2PipelineStore()
    vec2 = FakeVectorIndex()
    vec2.fail_on_search = OSError("qdrant socket timeout")
    prov2 = ScriptedV2ModelProvider()
    _configure_happy_handlers(prov2, query="Port?")
    pipe2 = _build_v2_pipeline(store2, vec2, prov2)
    ev2 = [ev async for ev in pipe2.stream(workspace_id=ws_id, user_id=uid, query="Port?")]
    assert [e.event for e in ev2[-2:]] == ["error", "done"]
    assert ev2[-2].data["code"] == "RETRIEVAL_FAILED"
    assert ev2[-2].data["retryable"] is True
    assert all(e.event != "no_answer" for e in ev2)

    # 3. Verification failure (unable_to_verify) -> VERIFICATION_FAILED, zero tokens
    store3 = InMemoryV2PipelineStore()
    vec3 = FakeVectorIndex()
    prov3 = ScriptedV2ModelProvider()
    await _seed_fact(store3, vec3, ws_id=ws_id, uid=uid)
    _configure_happy_handlers(
        prov3,
        query="Port?",
        answer_text="PostgreSQL 16 runs on port 9999 [E1].",
        claim_text="PostgreSQL 16 runs on port 9999.",
    )
    # Force verifier rejection + failed repair so gate returns unable_to_verify
    prov3.handlers["AnswerDraft"] = [
        AnswerDraft(
            blocks=[
                AnswerBlock(
                    text="PostgreSQL 16 runs on port 9999 [E1].",
                    claims=[
                        DraftClaim(
                            claim_id="c1",
                            text="PostgreSQL 16 runs on port 9999.",
                            evidence_ids=["E1"],
                        )
                    ],
                )
            ],
            outcome=AnswerOutcome.COMPLETE,
        ),
        StructuredTruncationError("truncated repair"),
    ]
    prov3.handlers["AnswerVerification"] = AnswerVerification(
        claim_verdicts=[
            ClaimVerdict(
                claim_id="c1",
                claim_text="PostgreSQL 16 runs on port 9999.",
                verdict=VerificationVerdict.NOT_SUPPORTED,
                supporting_evidence_ids=[],
                issue_codes=["NUMERIC_MISMATCH"],
            )
        ],
        verified_evidence_map={},
        required_corrections=["Fix mismatched port number."],
        release_decision=ReleaseDecision.REPAIR,
    )
    pipe3 = _build_v2_pipeline(store3, vec3, prov3)
    ev3 = [ev async for ev in pipe3.stream(workspace_id=ws_id, user_id=uid, query="Port?")]
    assert all(e.event not in {"token", "citation", "no_answer"} for e in ev3)
    assert [e.event for e in ev3[-2:]] == ["error", "done"]
    assert ev3[-2].data["code"] == "VERIFICATION_FAILED"
    assert ev3[-1].data["finish_reason"] == "error"

    # 4. Genuine empty saved knowledge -> no_answer + done(finish_reason="no_answer")
    store4 = InMemoryV2PipelineStore()
    vec4 = FakeVectorIndex()
    prov4 = ScriptedV2ModelProvider()
    prov4.handlers["_PlannerLlmOutput"] = _PlannerLlmOutput(
        original_query="Unknown topic?",
        standalone_query="Unknown topic?",
        intent="lookup",
        exact_terms=[],
        time_scope="current",
        subquestions=["Unknown topic?"],
        retrieval_variants=["Unknown topic?"],
    )
    prov4.handlers["EvidenceAssessment"] = EvidenceAssessment(
        subquestions=[
            SubquestionAssessment(
                subquestion="Unknown topic?",
                outcome=EvidenceOutcome.INSUFFICIENT,
                missing_information=["No saved notes about this topic."],
            )
        ],
        overall_outcome=EvidenceOutcome.INSUFFICIENT,
    )
    pipe4 = _build_v2_pipeline(store4, vec4, prov4)
    ev4 = [ev async for ev in pipe4.stream(workspace_id=ws_id, user_id=uid, query="Unknown topic?")]
    assert [e.event for e in ev4[-2:]] == ["no_answer", "done"]
    assert ev4[-2].data["message"] == NO_ANSWER_MESSAGE
    assert ev4[-1].data["finish_reason"] == "no_answer"
    assert all(e.event not in {"error", "token"} for e in ev4)


@pytest.mark.asyncio
async def test_think_mode_never_bypasses_verification_or_exposes_reasoning() -> None:
    ws_id = uuid.uuid4()
    uid = uuid.uuid4()
    store = InMemoryV2PipelineStore()
    vec_index = FakeVectorIndex()
    provider = ScriptedV2ModelProvider()
    await _seed_fact(store, vec_index, ws_id=ws_id, uid=uid)
    _configure_happy_handlers(provider)

    pipeline = _build_v2_pipeline(store, vec_index, provider)
    events = [
        ev
        async for ev in pipeline.stream(
            workspace_id=ws_id,
            user_id=uid,
            query="Which database port does WikiMe use?",
            think_mode=True,
        )
    ]

    called_models = [c["response_model"] for c in provider.structured_calls]
    assert called_models == [
        "_PlannerLlmOutput",
        "EvidenceAssessment",
        "AnswerDraft",
        "AnswerVerification",
    ]
    assert len(store.recheck_calls) == 1
    assert len(provider.stream_calls) == 0

    all_tokens = "".join(e.data["token"] for e in events if e.event == "token")
    assert "<think>" not in all_tokens.lower()
    assert "chain-of-thought" not in all_tokens.lower()
    assert events[-1].data["finish_reason"] == "stop"


@pytest.mark.asyncio
async def test_multibyte_utf8_hindi_emoji_chunking_is_lossless() -> None:
    ws_id = uuid.uuid4()
    uid = uuid.uuid4()
    store = InMemoryV2PipelineStore()
    vec_index = FakeVectorIndex()
    provider = ScriptedV2ModelProvider()

    multibyte_fact = "café ✅ ज़िंदगी 🚀 deployment runs at 10:00 UTC."
    await _seed_fact(
        store,
        vec_index,
        ws_id=ws_id,
        uid=uid,
        title="Multilingual Note",
        exact_text=multibyte_fact,
    )
    query = "What is the multilingual deployment note?"
    answer = f"{multibyte_fact} Repeated: café ✅ ज़िंदगी 🚀 [E1]."
    _configure_happy_handlers(
        provider,
        query=query,
        answer_text=answer,
        claim_text=multibyte_fact,
    )

    pipeline = _build_v2_pipeline(store, vec_index, provider, emit_chunk_size_chars=7)
    events = [ev async for ev in pipeline.stream(workspace_id=ws_id, user_id=uid, query=query)]

    token_chunks = [e.data["token"] for e in events if e.event == "token"]
    assert len(token_chunks) > 4
    for chunk in token_chunks:
        chunk.encode("utf-8", errors="strict")
        assert not unicodedata.category(chunk[0]).startswith("M")
    assert "".join(token_chunks) == answer


@pytest.mark.asyncio
async def test_default_v2_disabled_preserves_v1_behavior_and_calibrated_threshold_loads() -> None:
    # 1. Calibrated threshold loads from calibration_dev_report.json (not hardcoded 0.35)
    threshold, source = load_calibrated_rerank_threshold()
    assert source == "calibrated_dev"
    assert 0.0 < threshold <= 1.0

    # 2. _build_runtime_components keeps KNOWLEDGE_ACCURACY_V2_ENABLED=False default & preserves v1
    ws_id = uuid.uuid4()
    uid = uuid.uuid4()
    provider = ScriptedV2ModelProvider()
    vec_index = FakeVectorIndex()
    from conftest import InMemoryKnowledgeStore

    v1_store = InMemoryKnowledgeStore()
    pub = await v1_store.publish_item_version(
        workspace_id=ws_id,
        user_id=uid,
        title="V1 Legacy Memory",
        summary="V1 legacy summary.",
        extracted_text="V1 legacy summary.",
        chunks=[
            {
                "chunk_index": 0,
                "token_count": 8,
                "chunk_text": "V1 legacy memory runs untouched when v2_enabled=False.",
            }
        ],
    )
    await vec_index.upsert_version_points(
        points=[
            VectorPoint(
                item_id=pub["item"]["id"],
                item_version_id=pub["version"]["id"],
                workspace_id=ws_id,
                user_id=uid,
                vector_role="chunk",
                chunk_index=0,
                vector=make_unit_vector(),
                point_id=make_point_id(pub["version"]["id"], "chunk", 0),
                payload={"chunk_id": str(pub["chunks"][0]["id"]), "title": "V1 Legacy Memory"},
            )
        ]
    )

    class _ExplodingV2Pipeline:
        async def stream(self, **_kwargs: Any) -> AsyncIterator[Any]:  # pragma: no cover
            raise AssertionError("V2RagPipeline must not execute when v2_enabled=False")
            yield  # pragma: no cover

    provider.handlers["CondensedQueryOutput"] = {"standalone_query": "V1 legacy memory"}
    v1_pipeline = RagPipeline(
        condenser=QueryCondenser(provider),
        retriever=HybridRetriever(
            embedding_model=provider,
            rerank_model=provider,
            vector_index=vec_index,
            memory_store=v1_store,
        ),
        chat_model=provider,
        v2_enabled=False,
        v2_pipeline=_ExplodingV2Pipeline(),  # type: ignore[arg-type]
    )
    v1_events = [
        ev
        async for ev in v1_pipeline.stream(
            workspace_id=ws_id,
            user_id=uid,
            query="How does v1 work?",
        )
    ]
    assert [e.event for e in v1_events] == [
        "status",
        "status",
        "token",
        "token",
        "token",
        "citation",
        "done",
    ]
    assert v1_events[-1].data["finish_reason"] == "stop"
    assert len(provider.stream_calls) == 1

    # 3. _build_runtime_components builds v2_pipeline cleanly with default v2_enabled=False
    cfg_default = Settings(_env_file=None, AI_INTERNAL_TOKEN="tok-test", POSTGRES_URL="")
    assert cfg_default.KNOWLEDGE_ACCURACY_V2_ENABLED is False
    components = _build_runtime_components(
        cfg_default,
        pg_pool=object(),
        vector_store=vec_index,
        model_provider=provider,
    )
    assert isinstance(components["v2_pipeline"], V2RagPipeline)
    assert components["rag_pipeline"]._v2_enabled is False
    assert components["rag_pipeline"]._v2_pipeline is components["v2_pipeline"]


@pytest.mark.asyncio
async def test_fastapi_rag_stream_delegates_to_v2_pipeline_and_verifies_repair_flow() -> None:
    ws_id = uuid.uuid4()
    uid = uuid.uuid4()
    store = InMemoryV2PipelineStore()
    vec_index = FakeVectorIndex()
    provider = ScriptedV2ModelProvider()
    await _seed_fact(store, vec_index, ws_id=ws_id, uid=uid)

    query = "Which database port does WikiMe use?"
    bad_draft = AnswerDraft(
        blocks=[
            AnswerBlock(
                text="PostgreSQL 16 runs on port 9999 in service wikime_db [E1].",
                claims=[
                    DraftClaim(
                        claim_id="c1",
                        text="PostgreSQL 16 runs on port 9999 in service wikime_db.",
                        evidence_ids=["E1"],
                    )
                ],
            )
        ],
        outcome=AnswerOutcome.COMPLETE,
    )
    repaired_draft = AnswerDraft(
        blocks=[
            AnswerBlock(
                text="PostgreSQL 16 runs on port 5432 in service wikime_db [E1].",
                claims=[
                    DraftClaim(
                        claim_id="c1",
                        text="PostgreSQL 16 runs on port 5432 in service wikime_db.",
                        evidence_ids=["E1"],
                    )
                ],
            )
        ],
        outcome=AnswerOutcome.COMPLETE,
    )
    _configure_happy_handlers(provider, query=query)
    provider.handlers["IntentClassificationOutput"] = {
        "intent": "memory_question",
        "clarification_question": None,
        "proposed_save_text": None,
    }
    provider.handlers["AnswerDraft"] = [bad_draft, repaired_draft]
    provider.handlers["AnswerVerification"] = [
        AnswerVerification(
            claim_verdicts=[
                ClaimVerdict(
                    claim_id="c1",
                    claim_text="PostgreSQL 16 runs on port 9999 in service wikime_db.",
                    verdict=VerificationVerdict.NOT_SUPPORTED,
                    supporting_evidence_ids=[],
                    issue_codes=["NUMERIC_MISMATCH"],
                )
            ],
            verified_evidence_map={},
            required_corrections=["Replace 9999 with 5432 from E1."],
            release_decision=ReleaseDecision.REPAIR,
        ),
        AnswerVerification(
            claim_verdicts=[
                ClaimVerdict(
                    claim_id="c1",
                    claim_text="PostgreSQL 16 runs on port 5432 in service wikime_db.",
                    verdict=VerificationVerdict.SUPPORTED,
                    supporting_evidence_ids=["E1"],
                )
            ],
            verified_evidence_map={"c1": ["E1"]},
            release_decision=ReleaseDecision.APPROVE,
        ),
    ]

    v2_pipeline = _build_v2_pipeline(store, vec_index, provider, emit_chunk_size_chars=24)
    rag_pipeline = RagPipeline(
        condenser=QueryCondenser(provider),
        retriever=HybridRetriever(
            embedding_model=provider,
            rerank_model=provider,
            vector_index=vec_index,
            memory_store=store,  # type: ignore[arg-type]
        ),
        chat_model=provider,
        query_planner=QueryPlanner(provider),
        v2_enabled=True,
        v2_pipeline=v2_pipeline,
    )
    cfg = Settings(
        _env_file=None,
        AI_INTERNAL_TOKEN="tok-v2-e2e",
        POSTGRES_URL="",
        KNOWLEDGE_ACCURACY_V2_ENABLED=True,
    )
    app = create_app(
        cfg=cfg,
        vector_store=vec_index,
        model_provider=provider,
        memory_repo=store,
        rag_pipeline=rag_pipeline,
    )

    async with app.router.lifespan_context(app), httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app),
        base_url="http://testserver",
    ) as client:
        resp = await client.post(
            "/internal/v1/rag/stream",
            headers={"X-Internal-Service-Token": "tok-v2-e2e"},
            json={
                "workspace_id": str(ws_id),
                "user_id": str(uid),
                "query": query,
            },
        )
        assert resp.status_code == 200
        parsed = _parse_sse_events(resp.text)
        assert parsed[0][0] == "intent"
        assert [name for name, _ in parsed if name == "status"] == [
            "status",
            "status",
            "status",
            "status",
            "status",
        ]
        delivered = "".join(data["token"] for name, data in parsed if name == "token")
        assert delivered == "PostgreSQL 16 runs on port 5432 in service wikime_db [E1]."
        assert "9999" not in delivered
        assert parsed[-1][0] == "done"
        assert parsed[-1][1]["finish_reason"] == "stop"
        assert parsed[-1][1]["retrieval_metadata"]["pipeline_version"] == "v2"


@pytest.mark.asyncio
async def test_pg_prerelease_recheck_store_active_and_historical_paths() -> None:
    ws_id = uuid.uuid4()
    uid = uuid.uuid4()
    item_id = uuid.uuid4()
    ver_id = uuid.uuid4()
    build_id = uuid.uuid4()
    src_rev_id = uuid.uuid4()
    chunk_id = uuid.uuid4()

    class _FakeEvidenceRepo:
        def __init__(self) -> None:
            self.kr = 3
            self.active_rows = [
                {
                    "id": chunk_id,
                    "item_id": item_id,
                    "item_version_id": ver_id,
                    "build_id": build_id,
                    "source_revision_id": src_rev_id,
                    "chunk_index": 0,
                }
            ]

        async def get_workspace_knowledge_revision(self, *, workspace_id: Any) -> int:
            del workspace_id
            return self.kr

        async def verify_v2_chunks(self, **_kwargs: Any) -> list[dict[str, Any]]:
            return list(self.active_rows)

    class _FakeConn:
        def __init__(self, *, src_deleted: bool = False, ver_status: str = "SUPERSEDED") -> None:
            self.src_deleted = src_deleted
            self.ver_status = ver_status

        async def fetchrow(self, sql: str, *_args: Any) -> dict[str, Any] | None:
            if "FROM knowledge_source_revisions" in sql:
                return {
                    "id": src_rev_id,
                    "deleted_at": datetime.now(UTC) if self.src_deleted else None,
                }
            if "FROM items" in sql:
                return {"id": item_id, "deleted_at": None, "lifecycle_status": "INDEXED"}
            if "FROM item_versions" in sql:
                return {"id": ver_id, "status": self.ver_status}
            return None

    class _FakeAcquire:
        def __init__(self, conn: _FakeConn) -> None:
            self._conn = conn

        async def __aenter__(self) -> _FakeConn:
            return self._conn

        async def __aexit__(self, *_args: object) -> None:
            return None

    class _FakePool:
        def __init__(self, conn: _FakeConn) -> None:
            self._conn = conn

        def acquire(self) -> _FakeAcquire:
            return _FakeAcquire(self._conn)

    repo = _FakeEvidenceRepo()
    fake_conn = _FakeConn(src_deleted=False, ver_status="SUPERSEDED")
    recheck_store = PgV2PreReleaseRecheckStore(repo, pg_pool=_FakePool(fake_conn))  # type: ignore[arg-type]

    active_ref = {
        "evidence_id": "E1",
        "source_revision_id": str(src_rev_id),
        "item_id": str(item_id),
        "item_version_id": str(ver_id),
        "build_id": str(build_id),
        "chunk_id": str(chunk_id),
        "chunk_index": 0,
        "is_historical": False,
    }
    res_ok = await recheck_store.recheck_evidence_revisions(
        workspace_id=ws_id,
        user_id=uid,
        evidence_refs=[active_ref],
        expected_knowledge_revision=3,
    )
    assert res_ok["valid"] is True

    # Historical ref passes even if version superseded and knowledge_revision bumped
    repo.kr = 4
    hist_ref = {**active_ref, "is_historical": True}
    res_hist_ok = await recheck_store.recheck_evidence_revisions(
        workspace_id=ws_id,
        user_id=uid,
        evidence_refs=[hist_ref],
        expected_knowledge_revision=3,
    )
    assert res_hist_ok["valid"] is True

    # Historical ref fails if source deleted
    fake_conn.src_deleted = True
    res_hist_deleted = await recheck_store.recheck_evidence_revisions(
        workspace_id=ws_id,
        user_id=uid,
        evidence_refs=[hist_ref],
        expected_knowledge_revision=3,
    )
    assert res_hist_deleted["valid"] is False
    assert any("historical_source_deleted" in r for r in res_hist_deleted["stale_reasons"])
