"""Tests for OverlapRuleEngine, ConflictEvaluator, merge drafts, and internal conflict APIs."""

from __future__ import annotations

import math
import sys
import uuid
from datetime import UTC, datetime, timedelta
from pathlib import Path

import httpx
import pytest

_TESTS_DIR = Path(__file__).resolve().parent
_SERVICE_ROOT = _TESTS_DIR.parent
for _p in (_SERVICE_ROOT, _TESTS_DIR):
    if str(_p) not in sys.path:
        sys.path.insert(0, str(_p))

from app.config import Settings  # noqa: E402
from app.conflicts import (  # noqa: E402
    ConflictClaimComparisonLLM,
    ConflictEvaluator,
    MandatoryConflictKind,
    OverlapDecisionKind,
    OverlapRuleEngine,
    compute_normalized_content_hash,
)
from app.main import create_app  # noqa: E402
from conftest import FakeModelProvider, FakeVectorIndex, InMemoryKnowledgeStore  # noqa: E402
from wikime_db.vector_store import EMBEDDING_DIMENSION, VectorPoint, make_point_id  # noqa: E402


def _vector_with_cosine(target_cos: float, *, dim: int = EMBEDDING_DIMENSION) -> list[float]:
    """Build a unit vector whose cosine similarity with unit e_0 is exactly `target_cos`."""
    c = max(-1.0, min(1.0, float(target_cos)))
    s = math.sqrt(max(0.0, 1.0 - c * c))
    vec = [0.0] * dim
    vec[0] = c
    vec[1] = s
    return vec


@pytest.mark.parametrize(
    ("score", "expected_kind", "requires_res", "should_warn", "requires_cmp"),
    [
        (0.7999, OverlapDecisionKind.NONE, False, False, False),
        (0.80, OverlapDecisionKind.HIGH_SIMILARITY_OVERLAP, False, True, False),
        (0.8999, OverlapDecisionKind.HIGH_SIMILARITY_OVERLAP, False, True, False),
        (0.90, OverlapDecisionKind.MANDATORY_EVALUATION, True, False, True),
        (0.99, OverlapDecisionKind.MANDATORY_EVALUATION, True, False, True),
    ],
)
def test_overlap_rule_engine_threshold_boundaries(
    score: float,
    expected_kind: OverlapDecisionKind,
    requires_res: bool,
    should_warn: bool,
    requires_cmp: bool,
) -> None:
    engine = OverlapRuleEngine()
    res = engine.evaluate(similarity_score=score)
    assert res.kind == expected_kind
    assert res.requires_resolution is requires_res
    assert res.should_warn is should_warn
    assert res.requires_claim_comparison is requires_cmp


def test_overlap_rule_engine_exact_hash_duplicate_takes_precedence() -> None:
    engine = OverlapRuleEngine()
    h1 = compute_normalized_content_hash("  Hello   WikiMe \n World  ")
    h2 = compute_normalized_content_hash("hello wikime world")
    assert h1 == h2

    res = engine.evaluate(similarity_score=0.50, incoming_hash=h1, existing_hash=h2)
    assert res.kind == OverlapDecisionKind.EXACT_HASH_DUPLICATE
    assert res.requires_resolution is True
    assert res.should_warn is False
    assert res.requires_claim_comparison is False


@pytest.mark.asyncio
async def test_conflict_evaluator_warning_band_skips_conflict_model() -> None:
    ws_id = uuid.uuid4()
    uid = uuid.uuid4()
    store = InMemoryKnowledgeStore()
    vec_index = FakeVectorIndex()
    provider = FakeModelProvider()

    published = await store.publish_item_version(
        workspace_id=ws_id,
        user_id=uid,
        title="Existing PG Guide",
        summary="PostgreSQL locking notes.",
        extracted_text="PostgreSQL advisory locks.",
        normalized_content_hash="other-hash",
    )
    item_id = published["item"]["id"]
    ver_id = published["version"]["id"]

    await vec_index.upsert_version_points(
        points=[
            VectorPoint(
                item_id=item_id,
                item_version_id=ver_id,
                workspace_id=ws_id,
                user_id=uid,
                vector_role="summary",
                vector=_vector_with_cosine(0.85),
                point_id=make_point_id(ver_id, "summary"),
                payload={"title": "Existing PG Guide"},
            )
        ]
    )

    evaluator = ConflictEvaluator(
        model_provider=provider,
        vector_index=vec_index,
        memory_reader=store,
        conflict_model="nvidia/nemotron-3.5-super-vl-120b-a12b",
        embedding_model="nvidia/nemotron-3.5-embed-1b",
    )
    result = await evaluator.evaluate_candidate(
        workspace_id=ws_id,
        user_id=uid,
        title="New PG Notes",
        summary="Notes on PostgreSQL concurrency.",
        claims=["Uses advisory locks."],
        normalized_content_hash="incoming-hash",
    )

    assert provider.embed_calls[0]["input_type"] == "passage"
    assert vec_index.search_calls[0]["vector_roles"] == ["summary"]
    assert vec_index.search_calls[0]["status"] == "INDEXED"
    assert len(provider.structured_calls) == 0
    assert result.conflicts == []
    assert len(result.warnings) == 1
    assert result.warnings[0]["kind"] == "HIGH_SIMILARITY_OVERLAP"
    assert result.warnings[0]["requires_resolution"] is False
    assert result.warnings[0]["similarity_score"] == pytest.approx(0.85, abs=0.001)


@pytest.mark.asyncio
async def test_high_similarity_compatible_never_labeled_contradiction() -> None:
    ws_id = uuid.uuid4()
    uid = uuid.uuid4()
    store = InMemoryKnowledgeStore()
    vec_index = FakeVectorIndex()
    provider = FakeModelProvider()

    published = await store.publish_item_version(
        workspace_id=ws_id,
        user_id=uid,
        title="Qdrant Vector Setup",
        summary="WikiMe uses 2048-dim cosine vectors in Qdrant.",
        extracted_text="WikiMe uses 2048-dim cosine vectors.",
        claims=["Embedding dimension is 2048."],
        normalized_content_hash="existing-hash",
    )
    item_id = published["item"]["id"]
    ver_id = published["version"]["id"]

    await vec_index.upsert_version_points(
        points=[
            VectorPoint(
                item_id=item_id,
                item_version_id=ver_id,
                workspace_id=ws_id,
                user_id=uid,
                vector_role="summary",
                vector=_vector_with_cosine(0.95),
                point_id=make_point_id(ver_id, "summary"),
            )
        ]
    )

    # Even if an LLM erroneously suggests CONTRADICTION with empty contradicting_claims,
    # ConflictEvaluator must downgrade it so high similarity alone is NEVER labeled contradiction.
    provider.structured_handlers["ConflictClaimComparisonLLM"] = {
        "classification": "MANDATORY_SIMILARITY_CONTRADICTION",
        "summary_comparison": "Both documents describe Qdrant 2048-dim vectors; incoming adds HNSW details.",
        "overlapping_claims": ["Embedding dimension is 2048."],
        "contradicting_claims": [],
        "complementary_claims": ["HNSW uses m=16 and ef_construct=100."],
        "recommended_action": "MERGE",
    }

    evaluator = ConflictEvaluator(
        model_provider=provider,
        vector_index=vec_index,
        memory_reader=store,
    )
    result = await evaluator.evaluate_candidate(
        workspace_id=ws_id,
        user_id=uid,
        title="Qdrant HNSW Parameters",
        summary="WikiMe uses 2048-dim cosine vectors with HNSW m=16.",
        claims=["Embedding dimension is 2048.", "HNSW uses m=16 and ef_construct=100."],
        normalized_content_hash="new-hash",
    )

    assert len(result.conflicts) == 1
    conflict = result.conflicts[0]
    assert conflict["match_kind"] == MandatoryConflictKind.MANDATORY_SIMILARITY_COMPLEMENTARY.value
    assert conflict["requires_resolution"] is True
    assert len(provider.structured_calls) == 1


@pytest.mark.asyncio
async def test_high_similarity_real_contradiction_and_merge_draft() -> None:
    ws_id = uuid.uuid4()
    uid = uuid.uuid4()
    store = InMemoryKnowledgeStore()
    vec_index = FakeVectorIndex()
    provider = FakeModelProvider()

    published = await store.publish_item_version(
        workspace_id=ws_id,
        user_id=uid,
        title="Deployment Region Policy",
        summary="Primary database runs in us-east-1.",
        extracted_text="Primary database runs in us-east-1.",
        claims=["Primary DB region is us-east-1."],
        normalized_content_hash="region-hash-1",
    )
    item_id = published["item"]["id"]
    ver_id = published["version"]["id"]

    await vec_index.upsert_version_points(
        points=[
            VectorPoint(
                item_id=item_id,
                item_version_id=ver_id,
                workspace_id=ws_id,
                user_id=uid,
                vector_role="summary",
                vector=_vector_with_cosine(0.94),
                point_id=make_point_id(ver_id, "summary"),
            )
        ]
    )

    provider.structured_handlers["ConflictClaimComparisonLLM"] = ConflictClaimComparisonLLM(
        classification="MANDATORY_SIMILARITY_CONTRADICTION",
        summary_comparison="Incoming note changes primary DB region from us-east-1 to eu-central-1.",
        overlapping_claims=[],
        contradicting_claims=[
            {
                "existing": "Primary DB region is us-east-1.",
                "incoming": "Primary DB region is eu-central-1.",
            }
        ],
        complementary_claims=[],
        recommended_action="REPLACE_EXISTING",
    )
    provider.structured_handlers["MergeDraftResult"] = {
        "title": "Updated Deployment Region Policy",
        "summary": "Primary database migrated from us-east-1 to eu-central-1.",
        "topics": ["Infrastructure"],
        "entities": ["eu-central-1"],
        "claims": ["Primary DB region is eu-central-1."],
        "merged_text": "Primary database runs in eu-central-1 (migrated from us-east-1).",
    }

    evaluator = ConflictEvaluator(
        model_provider=provider,
        vector_index=vec_index,
        memory_reader=store,
    )
    eval_res = await evaluator.evaluate_candidate(
        workspace_id=ws_id,
        user_id=uid,
        title="Deployment Region Update",
        summary="Primary database runs in eu-central-1.",
        claims=["Primary DB region is eu-central-1."],
        normalized_content_hash="region-hash-2",
    )
    assert len(eval_res.conflicts) == 1
    assert eval_res.conflicts[0]["match_kind"] == "MANDATORY_SIMILARITY_CONTRADICTION"

    merged = await evaluator.generate_merge_draft(
        existing_version=published["version"],
        incoming_draft={
            "title": "Deployment Region Update",
            "summary": "Primary database runs in eu-central-1.",
            "claims": ["Primary DB region is eu-central-1."],
        },
    )
    assert merged.title == "Updated Deployment Region Policy"
    assert "eu-central-1" in merged.merged_text


@pytest.mark.asyncio
async def test_internal_recheck_and_merge_endpoints_enforce_token() -> None:
    ws_id = uuid.uuid4()
    uid = uuid.uuid4()
    store = InMemoryKnowledgeStore()
    vec_index = FakeVectorIndex()
    provider = FakeModelProvider()

    # Publish an item AFTER analyzed_at so recheck catches it
    analyzed_at = datetime(2026, 12, 10, 7, 0, 0, tzinfo=UTC)
    published = await store.publish_item_version(
        workspace_id=ws_id,
        user_id=uid,
        title="Concurrent Memory",
        summary="Exact duplicate text",
        extracted_text="Exact duplicate text",
        normalized_content_hash="dup-hash-123",
        now=analyzed_at + timedelta(minutes=2),
    )
    ver_id = published["version"]["id"]
    await vec_index.upsert_version_points(
        points=[
            VectorPoint(
                item_id=published["item"]["id"],
                item_version_id=ver_id,
                workspace_id=ws_id,
                user_id=uid,
                vector_role="summary",
                vector=_vector_with_cosine(1.0),
                point_id=make_point_id(ver_id, "summary"),
            )
        ]
    )

    provider.structured_handlers["MergeDraftResult"] = {
        "title": "Merged Note",
        "summary": "Merged summary.",
        "topics": ["Notes"],
        "entities": ["WikiMe"],
        "claims": ["Combined claim."],
        "merged_text": "Combined text.",
    }

    cfg = Settings(
        _env_file=None,
        AI_INTERNAL_TOKEN="super-secret-internal-token",
        POSTGRES_URL="",
        QDRANT_ENABLED=True,
    )
    evaluator = ConflictEvaluator(
        model_provider=provider,
        vector_index=vec_index,
        memory_reader=store,
    )
    app = create_app(
        cfg=cfg,
        vector_store=vec_index,
        model_provider=provider,
        memory_repo=store,
        conflict_evaluator=evaluator,
    )

    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app),
        base_url="http://testserver",
    ) as client:
        # Missing/wrong token rejected
        unauth = await client.post(
            "/internal/v1/ingest/recheck",
            json={
                "workspace_id": str(ws_id),
                "user_id": str(uid),
                "title": "Test",
                "summary": "Exact duplicate text",
            },
        )
        assert unauth.status_code == 401

        wrong = await client.post(
            "/internal/v1/ingest/recheck",
            headers={"X-Internal-Service-Token": "wrong-token"},
            json={
                "workspace_id": str(ws_id),
                "user_id": str(uid),
                "title": "Test",
                "summary": "Exact duplicate text",
            },
        )
        assert wrong.status_code == 401

        # Valid token succeeds
        ok = await client.post(
            "/internal/v1/ingest/recheck",
            headers={"X-Internal-Service-Token": "super-secret-internal-token"},
            json={
                "workspace_id": str(ws_id),
                "user_id": str(uid),
                "title": "Incoming Duplicate",
                "summary": "Exact duplicate text",
                "normalized_content_hash": "dup-hash-123",
                "analyzed_at": analyzed_at.isoformat(),
            },
        )
        assert ok.status_code == 200
        body = ok.json()
        assert len(body["conflicts"]) == 1
        assert body["conflicts"][0]["match_kind"] == "EXACT_HASH_DUPLICATE"
        assert len(body["summary_embedding"]) == EMBEDDING_DIMENSION

        merge_resp = await client.post(
            "/internal/v1/conflicts/merge-draft",
            headers={"X-Internal-Service-Token": "super-secret-internal-token"},
            json={
                "existing_version": {
                    "title": published["version"]["title"],
                    "summary": published["version"]["summary"],
                    "topics": published["version"]["topics"],
                    "entities": published["version"]["entities"],
                    "claims": published["version"]["claims"],
                    "extracted_text": published["version"]["extracted_text"],
                },
                "incoming_draft": {"title": "Incoming", "summary": "Extra detail"},
            },
        )
        assert merge_resp.status_code == 200
        assert merge_resp.json()["title"] == "Merged Note"
