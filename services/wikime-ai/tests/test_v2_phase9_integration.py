"""Phase 9 (`P09.S1.GATE` & `P09.S2.GATE`) end-to-end PG 18 integration tests."""

from __future__ import annotations

import hashlib
import importlib.util
import os
import sys
import uuid
from collections.abc import Sequence
from datetime import UTC, datetime
from pathlib import Path
from types import MappingProxyType
from typing import Any

import asyncpg
import pytest
import pytest_asyncio
from pydantic import BaseModel
from wikime_db.contracts import (
    EvidenceAssessment,
    EvidenceOutcome,
    SubquestionAssessment,
)

_TESTS_DIR = Path(__file__).resolve().parent
_SERVICE_ROOT = _TESTS_DIR.parent
_WIKIME_DB_ROOT = _SERVICE_ROOT.parent / "wikime-db"
for _path in (_SERVICE_ROOT, _WIKIME_DB_ROOT, _TESTS_DIR):
    if str(_path) not in sys.path:
        sys.path.insert(0, str(_path))

from app.rag import (
    EvidencePack,
    EvidenceSufficiencyAssessor,
    ExhaustiveScanner,
    FinalSufficiencyOutcome,
    V2EvidenceExpansionStore,
    V2EvidencePackBuilder,
    V2ExhaustiveScanStore,
    V2RerankedCandidate,
    V2RerankResult,
    V2RetrievedCandidate,
)
from wikime_db import close_pool, compute_exact_source_sha256, create_pool
from wikime_db.repositories import IngestRepository, KnowledgeEvidenceRepository

_DB_MAIN_SPEC = importlib.util.spec_from_file_location(
    "wikime_db_migrate_main_p9",
    _WIKIME_DB_ROOT / "main.py",
)
assert _DB_MAIN_SPEC is not None and _DB_MAIN_SPEC.loader is not None
_DB_MAIN_MODULE = importlib.util.module_from_spec(_DB_MAIN_SPEC)
_DB_MAIN_SPEC.loader.exec_module(_DB_MAIN_MODULE)
DEFAULT_MIGRATIONS_DIR: Path = _DB_MAIN_MODULE.DEFAULT_MIGRATIONS_DIR
run_migrations = _DB_MAIN_MODULE.run_migrations

ALL_MANAGED_TABLES = (
    "schema_migrations",
    "knowledge_chunk_identifiers",
    "knowledge_chunks",
    "knowledge_index_builds",
    "memory_version_assertions",
    "assertion_relationships",
    "assertion_evidence",
    "knowledge_assertions",
    "knowledge_blocks",
    "memory_version_sources",
    "knowledge_source_revisions",
    "ai_token_usage_events",
    "daily_ai_token_usage",
    "api_idempotency_keys",
    "conversation_messages",
    "conversations",
    "conflicts",
    "knowledge_jobs",
    "memory_chunks",
    "upload_sources",
    "ingest_drafts",
    "item_versions",
    "email_outbox",
    "auth_exchange_codes",
    "oauth_states",
    "oauth_identities",
    "signup_challenges",
    "audit_logs",
    "items",
    "refresh_sessions",
    "workspace_members",
    "user_credentials",
    "users",
    "workspaces",
    "organizations",
)


class _ScriptedAssessorChatModel:
    """Scripted ChatModel double returning predetermined EvidenceAssessment outputs."""

    def __init__(self, responses: Sequence[EvidenceAssessment]) -> None:
        self._responses = list(responses)
        self.calls: list[dict[str, Any]] = []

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
        del response_model, temperature, max_tokens
        self.calls.append(
            {
                "messages": list(messages),
                "model": model,
                "json_schema_name": json_schema_name,
            }
        )
        if not self._responses:
            raise AssertionError("No scripted EvidenceAssessment responses remaining.")
        return self._responses.pop(0)


def _get_test_postgres_url() -> str:
    url = os.getenv("POSTGRES_URL", "").strip()
    if not url:
        if os.getenv("CI"):
            pytest.fail("POSTGRES_URL must be set in CI for Phase 9 integration tests.")
        pytest.skip("POSTGRES_URL is not set; skipping Phase 9 PG 18 integration tests.")
    return url


async def _drop_all_managed_tables(conn: asyncpg.Connection) -> None:
    for table in ALL_MANAGED_TABLES:
        await conn.execute(f"DROP TABLE IF EXISTS {table} CASCADE;")


@pytest_asyncio.fixture
async def clean_pg_url() -> str:
    """Provide a reachable PostgreSQL URL with clean schema before and after each test."""
    postgres_url = _get_test_postgres_url()
    try:
        conn = await asyncpg.connect(postgres_url, timeout=5.0)
    except (OSError, asyncpg.PostgresError) as exc:
        if os.getenv("CI"):
            pytest.fail(f"Unable to connect to PostgreSQL in CI: {exc}")
        pytest.skip(f"PostgreSQL is not reachable at POSTGRES_URL: {exc}")

    try:
        await _drop_all_managed_tables(conn)
    finally:
        await conn.close()

    try:
        yield postgres_url
    finally:
        cleanup = await asyncpg.connect(postgres_url, timeout=5.0)
        try:
            await _drop_all_managed_tables(cleanup)
        finally:
            await cleanup.close()


@pytest_asyncio.fixture
async def db_pool(clean_pg_url: str) -> asyncpg.Pool:
    """Provide a migrated asyncpg pool on a clean schema."""
    await run_migrations(
        clean_pg_url,
        migrations_dir=DEFAULT_MIGRATIONS_DIR,
        max_retries=2,
        retry_delay_seconds=0.1,
    )
    pool = await create_pool(clean_pg_url, min_size=2, max_size=6)
    try:
        yield pool
    finally:
        await close_pool(pool)


async def _seed_tenant(
    pool: asyncpg.Pool,
    *,
    email: str,
    org_name: str,
) -> dict[str, uuid.UUID]:
    async with pool.acquire() as conn, conn.transaction():
        org_id = await conn.fetchval(
            "INSERT INTO organizations (name) VALUES ($1) RETURNING id;",
            org_name,
        )
        ws_id = await conn.fetchval(
            "INSERT INTO workspaces (org_id, name) VALUES ($1, 'Personal') RETURNING id;",
            org_id,
        )
        user_id = await conn.fetchval(
            """
            INSERT INTO users (email, display_name, email_verified_at)
            VALUES ($1, 'Phase 9 Integration', CURRENT_TIMESTAMP)
            RETURNING id;
            """,
            email,
        )
        await conn.execute(
            "INSERT INTO workspace_members (workspace_id, user_id, role) VALUES ($1, $2, 'owner');",
            ws_id,
            user_id,
        )
    return {"org_id": org_id, "workspace_id": ws_id, "user_id": user_id}


async def _seed_source_and_publish(
    pool: asyncpg.Pool,
    repo: KnowledgeEvidenceRepository,
    ingest_repo: IngestRepository,
    *,
    tenant: dict[str, uuid.UUID],
    title: str,
    exact_text: str,
    block_specs: list[dict[str, Any]],
    assertion_specs: list[dict[str, Any]],
    chunk_specs: list[dict[str, Any]],
    assertion_statuses: list[dict[str, Any]] | None = None,
    summary: str = "Summary",
) -> dict[str, Any]:
    ws_id = tenant["workspace_id"]
    uid = tenant["user_id"]
    oid = tenant["org_id"]

    rev = await repo.create_source_revision(
        workspace_id=ws_id,
        user_id=uid,
        source_kind="pasted_text",
        exact_text=exact_text,
        exact_sha256=compute_exact_source_sha256(exact_text),
        metadata={"original_filename": f"{title.lower().replace(' ', '-')}.md"},
    )
    blocks = await repo.insert_blocks(
        source_revision_id=rev["id"],
        workspace_id=ws_id,
        user_id=uid,
        blocks=block_specs,
    )
    assertions: list[dict[str, Any]] = []
    for idx, spec in enumerate(assertion_specs):
        assertion = await repo.create_assertion(
            source_revision_id=rev["id"],
            workspace_id=ws_id,
            user_id=uid,
            assertion_kind=spec.get("assertion_kind", "fact"),
            assertion_text=spec["assertion_text"],
            explicit_time=spec.get("explicit_time"),
            verification_status="SUPPORTED",
            manifest_fingerprint=f"fp:{rev['id']}:{idx}",
        )
        b_idx = int(spec.get("block_index", 0))
        c_start = int(spec.get("char_start", 0))
        c_end = int(spec.get("char_end", len(exact_text)))
        await repo.add_assertion_evidence(
            assertion_id=assertion["id"],
            source_revision_id=rev["id"],
            block_id=blocks[b_idx]["id"],
            workspace_id=ws_id,
            user_id=uid,
            char_start=c_start,
            char_end=c_end,
            quotation=exact_text[c_start:c_end],
        )
        assertions.append(assertion)

    draft = await ingest_repo.create_draft(
        workspace_id=ws_id,
        user_id=uid,
        raw_text_input=exact_text,
        source_revision_id=rev["id"],
    )
    async with pool.acquire() as conn, conn.transaction():
        await conn.execute(
            """
            UPDATE ingest_drafts
            SET status = 'AWAITING_REVIEW',
                proposed_title = $2,
                analyzed_source_revision_id = $3
            WHERE id = $1;
            """,
            draft["id"],
            title,
            rev["id"],
        )
        item_id = await conn.fetchval(
            """
            INSERT INTO items (
                user_id, org_id, workspace_id, title, summary,
                status, source_kind, lifecycle_status
            )
            VALUES ($1, $2, $3, $4, $5, 'pending', 'pasted_text', 'INDEXING')
            RETURNING id;
            """,
            uid,
            oid,
            ws_id,
            title,
            summary,
        )
        version_id = await conn.fetchval(
            """
            INSERT INTO item_versions (
                item_id, workspace_id, user_id, version_number,
                title, summary, extracted_text, status
            )
            VALUES ($1, $2, $3, 1, $4, $5, $6, 'INDEXING')
            RETURNING id;
            """,
            item_id,
            ws_id,
            uid,
            title,
            summary,
            exact_text,
        )

    await repo.record_memory_version_sources(
        item_version_id=version_id,
        workspace_id=ws_id,
        user_id=uid,
        sources=[{"source_revision_id": rev["id"], "source_role": "primary"}],
    )
    build = await repo.create_index_build(
        item_id=item_id,
        item_version_id=version_id,
        workspace_id=ws_id,
        user_id=uid,
        manifest_fingerprint=hashlib.sha256(
            f"{item_id}:{version_id}:{uuid.uuid4()}".encode()
        ).hexdigest(),
        expected_chunk_count=len(chunk_specs),
    )
    chunks_payload = [
        {
            "source_revision_id": rev["id"],
            "chunk_index": spec.get("chunk_index", idx),
            "parent_block_id": spec.get("parent_block_id"),
            "section_heading_path": spec.get("section_heading_path", []),
            "source_spans": spec.get("source_spans", []),
            "exact_text": spec["exact_text"],
            "contextual_prefix": spec.get("contextual_prefix", ""),
            "retrieval_text": spec.get("retrieval_text", spec["exact_text"]),
        }
        for idx, spec in enumerate(chunk_specs)
    ]
    chunks = await repo.insert_build_chunks(
        build_id=build["id"],
        workspace_id=ws_id,
        user_id=uid,
        chunks=chunks_payload,
    )
    await repo.transition_build_state(
        build_id=build["id"], workspace_id=ws_id, user_id=uid, to_state="BUILDING"
    )
    await repo.transition_build_state(
        build_id=build["id"], workspace_id=ws_id, user_id=uid, to_state="VALIDATED"
    )

    decisions = (
        assertion_statuses
        if assertion_statuses is not None
        else [
            {"assertion_id": a["id"], "inclusion_status": "INCLUDED"}
            for a in assertions
        ]
    )
    ws_rev = await repo.get_workspace_knowledge_revision(workspace_id=ws_id)
    activated = await repo.atomic_activate_version_and_build(
        ingest_id=draft["id"],
        build_id=build["id"],
        item_id=item_id,
        item_version_id=version_id,
        workspace_id=ws_id,
        user_id=uid,
        source_revision_id=rev["id"],
        expected_review_revision=1,
        expected_knowledge_revision=ws_rev,
        assertion_decisions=decisions,
        title=title,
        summary=summary,
    )
    return {
        "item_id": item_id,
        "version_id": version_id,
        "build": activated["build"],
        "source_revision": rev,
        "blocks": blocks,
        "assertions": assertions,
        "chunks": chunks,
    }


def _chunk_row_to_reranked(
    row: dict[str, Any],
    *,
    rerank_score: float,
    passed_threshold: bool = True,
    best_rank: int = 1,
    covered_subquestions: list[str] | None = None,
) -> V2RerankedCandidate:
    cand = V2RetrievedCandidate(
        chunk_id=str(row["id"]),
        build_id=str(row["build_id"]),
        item_id=str(row["item_id"]),
        item_version_id=str(row["item_version_id"]),
        source_revision_id=str(row["source_revision_id"]),
        chunk_index=int(row["chunk_index"]),
        title=str(row.get("item_title") or "Untitled Memory"),
        exact_text=str(row["exact_text"]),
        contextual_prefix=str(row.get("contextual_prefix") or ""),
        retrieval_text=str(row["retrieval_text"]),
        parent_block_id=str(row["parent_block_id"]) if row.get("parent_block_id") else None,
        section_heading_path=list(row.get("section_heading_path") or []),
        source_spans=list(row.get("source_spans") or []),
        filename=row.get("source_filename"),
        source_url=row.get("source_url"),
        rrf_score=0.05,
        best_rank=best_rank,
        covered_subquestions=list(covered_subquestions or []),
    )
    return V2RerankedCandidate(
        candidate=cand,
        rerank_score=rerank_score,
        raw_rerank_score=rerank_score,
        raw_score_kind="prob",
        passed_threshold=passed_threshold,
    )


@pytest.mark.asyncio
async def test_phase9_pg18_protocol_and_pack_expansion_conflicts_and_corrective_round(
    db_pool: asyncpg.Pool,
) -> None:
    """Verify PG 18 -> V2EvidencePackBuilder (neighbors, parent block, KEEP_BOTH, SUPERSEDED) -> Assessor."""
    repo = KnowledgeEvidenceRepository(db_pool)
    ingest_repo = IngestRepository(db_pool)

    assert isinstance(repo, V2EvidenceExpansionStore)
    assert isinstance(repo, V2ExhaustiveScanStore)

    tenant_a = await _seed_tenant(db_pool, email="p9_int_a@wikime.dev", org_name="P9OrgA")
    tenant_b = await _seed_tenant(db_pool, email="p9_int_b@wikime.dev", org_name="P9OrgB")

    # 1. Policy item with parent table block + cue neighbor + primary assertion
    policy_text = (
        "| Region | Timeout |\n| --- | --- |\n| us-east | 30s |\n"
        "Standard deployments use blue-green (see below).\n"
        "Note: canary rollbacks trigger within 60s on error spikes."
    )
    table_block_id = uuid.uuid4()
    pub_policy = await _seed_source_and_publish(
        db_pool,
        repo,
        ingest_repo,
        tenant=tenant_a,
        title="Deployment Policy",
        exact_text=policy_text,
        block_specs=[
            {
                "id": table_block_id,
                "block_order": 0,
                "block_type": "table",
                "heading_path": ["Deployment", "Timeouts"],
                "char_start": 0,
                "char_end": 53,
                "block_text": "| Region | Timeout |\n| --- | --- |\n| us-east | 30s |",
            },
            {
                "block_order": 1,
                "block_type": "paragraph",
                "heading_path": ["Deployment", "Rollout"],
                "char_start": 54,
                "char_end": len(policy_text),
                "block_text": policy_text[54:],
            },
        ],
        assertion_specs=[
            {
                "assertion_text": "Global default timeout in us-east is 30s.",
                "block_index": 0,
                "char_start": 0,
                "char_end": 53,
                "explicit_time": "2025-01-10",
            }
        ],
        chunk_specs=[
            {
                "chunk_index": 0,
                "parent_block_id": table_block_id,
                "section_heading_path": ["Deployment", "Timeouts"],
                "source_spans": [{"start": 35, "end": 53, "block_type": "table"}],
                "exact_text": "| us-east | 30s |",
            },
            {
                "chunk_index": 1,
                "section_heading_path": ["Deployment", "Rollout"],
                "source_spans": [{"start": 54, "end": 103}],
                "exact_text": "Standard deployments use blue-green (see below).",
            },
            {
                "chunk_index": 2,
                "section_heading_path": ["Deployment", "Rollout"],
                "source_spans": [{"start": 104, "end": len(policy_text)}],
                "exact_text": "Note: canary rollbacks trigger within 60s on error spikes.",
            },
        ],
    )

    # 2. Lower-ranked contrary item with KEEP_BOTH relationship against pub_policy
    eu_text = "EU clusters enforce a 60s timeout for compliance."
    pub_eu = await _seed_source_and_publish(
        db_pool,
        repo,
        ingest_repo,
        tenant=tenant_a,
        title="EU Regional Policy",
        exact_text=eu_text,
        block_specs=[
            {
                "block_order": 0,
                "block_type": "paragraph",
                "char_start": 0,
                "char_end": len(eu_text),
                "block_text": eu_text,
            }
        ],
        assertion_specs=[
            {
                "assertion_text": "EU clusters enforce a 60s timeout for compliance.",
                "char_start": 0,
                "char_end": len(eu_text),
                "explicit_time": "2025-02-01",
            }
        ],
        chunk_specs=[
            {
                "chunk_index": 0,
                "source_spans": [{"start": 0, "end": len(eu_text)}],
                "exact_text": eu_text,
            }
        ],
    )
    await repo.create_assertion_relationship(
        workspace_id=tenant_a["workspace_id"],
        user_id=tenant_a["user_id"],
        incoming_assertion_id=pub_eu["assertions"][0]["id"],
        existing_assertion_id=pub_policy["assertions"][0]["id"],
        relationship_type="CONTRADICTORY",
        explanation="Global default is 30s while EU clusters keep 60s.",
        requires_resolution=True,
        resolution_status="RESOLVED",
        resolution_action="KEEP_BOTH",
        decision_at=datetime(2025, 2, 1, tzinfo=UTC),
    )

    # 3. Legacy item with SUPERSEDED assertion + replacement item
    legacy_text = "Legacy gateway used /v1/auth for tokens."
    replacement_text = "Modern gateway uses /v2/auth for tokens."
    pub_modern = await _seed_source_and_publish(
        db_pool,
        repo,
        ingest_repo,
        tenant=tenant_a,
        title="Modern Auth",
        exact_text=replacement_text,
        block_specs=[
            {
                "block_order": 0,
                "block_type": "paragraph",
                "char_start": 0,
                "char_end": len(replacement_text),
                "block_text": replacement_text,
            }
        ],
        assertion_specs=[
            {
                "assertion_text": "Modern gateway uses /v2/auth for tokens.",
                "char_start": 0,
                "char_end": len(replacement_text),
            }
        ],
        chunk_specs=[{"chunk_index": 0, "exact_text": replacement_text}],
    )
    rev_legacy = await repo.create_source_revision(
        workspace_id=tenant_a["workspace_id"],
        user_id=tenant_a["user_id"],
        source_kind="pasted_text",
        exact_text=legacy_text,
        exact_sha256=compute_exact_source_sha256(legacy_text),
    )
    legacy_blocks = await repo.insert_blocks(
        source_revision_id=rev_legacy["id"],
        workspace_id=tenant_a["workspace_id"],
        user_id=tenant_a["user_id"],
        blocks=[
            {
                "block_order": 0,
                "block_type": "paragraph",
                "char_start": 0,
                "char_end": len(legacy_text),
                "block_text": legacy_text,
            }
        ],
    )
    legacy_asrt = await repo.create_assertion(
        source_revision_id=rev_legacy["id"],
        workspace_id=tenant_a["workspace_id"],
        user_id=tenant_a["user_id"],
        assertion_kind="fact",
        assertion_text=legacy_text,
        verification_status="SUPPORTED",
        manifest_fingerprint=f"fp:{rev_legacy['id']}:0",
    )
    await repo.add_assertion_evidence(
        assertion_id=legacy_asrt["id"],
        source_revision_id=rev_legacy["id"],
        block_id=legacy_blocks[0]["id"],
        workspace_id=tenant_a["workspace_id"],
        user_id=tenant_a["user_id"],
        char_start=0,
        char_end=len(legacy_text),
        quotation=legacy_text,
    )
    draft_leg = await ingest_repo.create_draft(
        workspace_id=tenant_a["workspace_id"],
        user_id=tenant_a["user_id"],
        raw_text_input=legacy_text,
        source_revision_id=rev_legacy["id"],
    )
    async with db_pool.acquire() as conn, conn.transaction():
        await conn.execute(
            """
            UPDATE ingest_drafts
            SET status = 'AWAITING_REVIEW',
                proposed_title = 'Legacy Auth',
                analyzed_source_revision_id = $2
            WHERE id = $1;
            """,
            draft_leg["id"],
            rev_legacy["id"],
        )
        leg_item_id = await conn.fetchval(
            """
            INSERT INTO items (
                user_id, org_id, workspace_id, title, summary,
                status, source_kind, lifecycle_status
            )
            VALUES ($1, $2, $3, 'Legacy Auth', 'Summary', 'pending', 'pasted_text', 'INDEXING')
            RETURNING id;
            """,
            tenant_a["user_id"],
            tenant_a["org_id"],
            tenant_a["workspace_id"],
        )
        leg_ver_id = await conn.fetchval(
            """
            INSERT INTO item_versions (
                item_id, workspace_id, user_id, version_number,
                title, summary, extracted_text, status
            )
            VALUES ($1, $2, $3, 1, 'Legacy Auth', 'Summary', $4, 'INDEXING')
            RETURNING id;
            """,
            leg_item_id,
            tenant_a["workspace_id"],
            tenant_a["user_id"],
            legacy_text,
        )
    await repo.record_memory_version_sources(
        item_version_id=leg_ver_id,
        workspace_id=tenant_a["workspace_id"],
        user_id=tenant_a["user_id"],
        sources=[{"source_revision_id": rev_legacy["id"], "source_role": "primary"}],
    )
    leg_build = await repo.create_index_build(
        item_id=leg_item_id,
        item_version_id=leg_ver_id,
        workspace_id=tenant_a["workspace_id"],
        user_id=tenant_a["user_id"],
        manifest_fingerprint=hashlib.sha256(f"{leg_item_id}:v1".encode()).hexdigest(),
        expected_chunk_count=1,
    )
    leg_chunks = await repo.insert_build_chunks(
        build_id=leg_build["id"],
        workspace_id=tenant_a["workspace_id"],
        user_id=tenant_a["user_id"],
        chunks=[
            {
                "source_revision_id": rev_legacy["id"],
                "chunk_index": 0,
                "source_spans": [{"start": 0, "end": len(legacy_text)}],
                "exact_text": legacy_text,
            }
        ],
    )
    await repo.transition_build_state(
        build_id=leg_build["id"],
        workspace_id=tenant_a["workspace_id"],
        user_id=tenant_a["user_id"],
        to_state="BUILDING",
    )
    await repo.transition_build_state(
        build_id=leg_build["id"],
        workspace_id=tenant_a["workspace_id"],
        user_id=tenant_a["user_id"],
        to_state="VALIDATED",
    )
    ws_rev = await repo.get_workspace_knowledge_revision(
        workspace_id=tenant_a["workspace_id"]
    )
    await repo.atomic_activate_version_and_build(
        ingest_id=draft_leg["id"],
        build_id=leg_build["id"],
        item_id=leg_item_id,
        item_version_id=leg_ver_id,
        workspace_id=tenant_a["workspace_id"],
        user_id=tenant_a["user_id"],
        source_revision_id=rev_legacy["id"],
        expected_review_revision=1,
        expected_knowledge_revision=ws_rev,
        assertion_decisions=[
            {
                "assertion_id": legacy_asrt["id"],
                "inclusion_status": "SUPERSEDED",
                "superseded_by_assertion_id": pub_modern["assertions"][0]["id"],
                "decision_at": datetime(2025, 2, 2, tzinfo=UTC),
            }
        ],
        title="Legacy Auth",
    )

    # 4. Tenant B item (must never leak into tenant A evidence pack)
    await _seed_source_and_publish(
        db_pool,
        repo,
        ingest_repo,
        tenant=tenant_b,
        title="Tenant B Secret",
        exact_text="Tenant B uses canary rollback within 5s.",
        block_specs=[
            {
                "block_order": 0,
                "block_type": "paragraph",
                "char_start": 0,
                "char_end": 39,
                "block_text": "Tenant B uses canary rollback within 5s.",
            }
        ],
        assertion_specs=[
            {
                "assertion_text": "Tenant B uses canary rollback within 5s.",
                "char_start": 0,
                "char_end": 39,
            }
        ],
        chunk_specs=[
            {"chunk_index": 0, "exact_text": "Tenant B uses canary rollback within 5s."}
        ],
    )

    # Build initial Stage 9.1 EvidencePack backed by real PG 18 repository.
    # Include table chunk (0) + rollout chunk (1) + legacy chunk; place EU contrary chunk below threshold.
    anchor_table = _chunk_row_to_reranked(
        {**pub_policy["chunks"][0], "item_title": "Deployment Policy"},
        rerank_score=0.95,
        best_rank=1,
        covered_subquestions=["What are the timeout rules?"],
    )
    anchor_rollout = _chunk_row_to_reranked(
        {**pub_policy["chunks"][1], "item_title": "Deployment Policy"},
        rerank_score=0.88,
        best_rank=2,
        covered_subquestions=["How do deployments roll out?"],
    )
    anchor_legacy = _chunk_row_to_reranked(
        {**leg_chunks[0], "item_title": "Legacy Auth"},
        rerank_score=0.80,
        best_rank=3,
        covered_subquestions=["What auth endpoint existed?"],
    )
    below_thresh_eu = _chunk_row_to_reranked(
        {**pub_eu["chunks"][0], "item_title": "EU Regional Policy"},
        rerank_score=0.20,
        passed_threshold=False,
        best_rank=9,
        covered_subquestions=["What are the timeout rules?"],
    )

    builder = V2EvidencePackBuilder(expansion_store=repo)
    pack = await builder.build(
        workspace_id=tenant_a["workspace_id"],
        user_id=tenant_a["user_id"],
        rerank_result=V2RerankResult(
            passed_candidates=[anchor_table, anchor_rollout, anchor_legacy],
            all_scored_candidates=[
                anchor_table,
                anchor_rollout,
                anchor_legacy,
                below_thresh_eu,
            ],
        ),
        subquestions=[
            "What are the timeout rules?",
            "How do deployments roll out?",
            "What auth endpoint existed?",
        ],
    )

    assert isinstance(pack, EvidencePack)
    assert isinstance(pack.evidence_map, MappingProxyType)
    assert len(pack.passages) <= 12
    assert pack.total_tokens <= 10_000
    assert pack.superseded_marked_count == 1
    assert pack.conflict_kept_count >= 1

    # Parent block attached for table chunk (chunk 0) and neighbor chunk (chunk 2) expanded from PG!
    table_passage = next(
        p for p in pack.passages if p.chunk_id == str(pub_policy["chunks"][0]["id"])
    )
    assert table_passage.parent_header_text is not None
    assert "| Region | Timeout |" in table_passage.parent_header_text

    neighbor_passage = next(
        (p for p in pack.passages if p.chunk_id == str(pub_policy["chunks"][2]["id"])),
        None,
    )
    assert neighbor_passage is not None
    assert neighbor_passage.is_context_neighbor is True
    assert neighbor_passage.rerank_score is None

    # Rescued EU contrary passage carries KEEP_BOTH conflict annotation from PG
    eu_passage = next(
        (p for p in pack.passages if p.item_id == str(pub_eu["item_id"])),
        None,
    )
    assert eu_passage is not None
    assert len(eu_passage.conflict_annotations) == 1
    assert eu_passage.conflict_annotations[0].resolution_action == "KEEP_BOTH"
    assert eu_passage.conflict_annotations[0].relationship_type == "CONTRADICTORY"

    prompt_block = pack.format_prompt_block()
    assert "[SUPERSEDED ASSERTION | status=SUPERSEDED" in prompt_block
    assert "[CONFLICT | type=CONTRADICTORY | action=KEEP_BOTH" in prompt_block
    assert "Tenant B" not in prompt_block

    # Stage 9.2 EvidenceSufficiencyAssessor with 1 corrective retrieval round against PG 18 FTS!
    canary_pack_only = await V2EvidencePackBuilder(expansion_store=repo).build(
        workspace_id=tenant_a["workspace_id"],
        user_id=tenant_a["user_id"],
        candidates=[anchor_table],
        subquestions=["When do canary rollbacks trigger?"],
    )
    table_eid = canary_pack_only.passages[0].evidence_id

    round1_partial = EvidenceAssessment(
        subquestions=[
            SubquestionAssessment(
                subquestion="What is the us-east timeout?",
                outcome=EvidenceOutcome.COMPLETE,
                supporting_passage_ids=[table_eid],
            ),
            SubquestionAssessment(
                subquestion="When do canary rollbacks trigger?",
                outcome=EvidenceOutcome.INSUFFICIENT,
                missing_information=["Canary rollback trigger window"],
            ),
        ],
        overall_outcome=EvidenceOutcome.PARTIAL,
        corrective_queries=["canary rollbacks trigger"],
    )
    round2_complete = EvidenceAssessment(
        subquestions=[
            SubquestionAssessment(
                subquestion="What is the us-east timeout?",
                outcome=EvidenceOutcome.COMPLETE,
                supporting_passage_ids=["E1"],
            ),
            SubquestionAssessment(
                subquestion="When do canary rollbacks trigger?",
                outcome=EvidenceOutcome.COMPLETE,
                supporting_passage_ids=["E3"],
            ),
        ],
        overall_outcome=EvidenceOutcome.COMPLETE,
    )
    chat = _ScriptedAssessorChatModel([round1_partial, round2_complete])
    assessor = EvidenceSufficiencyAssessor(chat)

    async def pg_corrective_retrieve(queries: Sequence[str]) -> EvidencePack:
        fts_rows: list[dict[str, Any]] = []
        for q in queries:
            fts_rows.extend(
                await repo.search_active_chunks_fts(
                    workspace_id=tenant_a["workspace_id"],
                    user_id=tenant_a["user_id"],
                    query_text=q,
                    limit=5,
                )
            )
        reranked = [
            _chunk_row_to_reranked(row, rerank_score=0.91, best_rank=idx + 1)
            for idx, row in enumerate(fts_rows)
        ]
        return await V2EvidencePackBuilder(expansion_store=repo).build(
            workspace_id=tenant_a["workspace_id"],
            user_id=tenant_a["user_id"],
            candidates=reranked,
        )

    eval_result = await assessor.evaluate(
        query="What is the us-east timeout and when do canary rollbacks trigger?",
        subquestions=[
            "What is the us-east timeout?",
            "When do canary rollbacks trigger?",
        ],
        evidence_pack=canary_pack_only,
        corrective_retrieve_fn=pg_corrective_retrieve,
    )
    assert eval_result.final_outcome == FinalSufficiencyOutcome.SUPPORTED
    assert eval_result.corrective_rounds_used == 1
    assert eval_result.corrective_queries_run == ["canary rollbacks trigger"]
    assert eval_result.verified_citation_ids == ["E1", "E3"]
    assert "60s on error spikes" in eval_result.evidence_pack.passages[2].retrieval_text

    # Also verify PG-backed KEEP_BOTH conflict pack maps to FinalSufficiencyOutcome.CONFLICTING.
    conflict_assessment = EvidenceAssessment(
        subquestions=[
            SubquestionAssessment(
                subquestion="What is the cluster timeout?",
                outcome=EvidenceOutcome.CONFLICTING,
                supporting_passage_ids=[table_passage.evidence_id],
                conflicting_passage_ids=[
                    table_passage.evidence_id,
                    eu_passage.evidence_id,
                ],
            )
        ],
        overall_outcome=EvidenceOutcome.CONFLICTING,
    )
    conflict_eval = await EvidenceSufficiencyAssessor(
        _ScriptedAssessorChatModel([conflict_assessment])
    ).evaluate(
        query="What is the cluster timeout?",
        subquestions=["What is the cluster timeout?"],
        evidence_pack=pack,
    )
    assert conflict_eval.final_outcome == FinalSufficiencyOutcome.CONFLICTING
    assert set(conflict_eval.verified_citation_ids) == {
        table_passage.evidence_id,
        eu_passage.evidence_id,
    }


@pytest.mark.asyncio
async def test_phase9_pg18_exhaustive_scan_beyond_topk_and_partial_downgrade(
    db_pool: asyncpg.Pool,
) -> None:
    """Verify PG 18 keyset-paginated exhaustive scan and qualified partial inventory downgrade."""
    repo = KnowledgeEvidenceRepository(db_pool)
    ingest_repo = IngestRepository(db_pool)

    tenant_a = await _seed_tenant(db_pool, email="p9_scan_a@wikime.dev", org_name="P9ScanA")
    tenant_b = await _seed_tenant(db_pool, email="p9_scan_b@wikime.dev", org_name="P9ScanB")

    # Seed 11 active items for tenant_a, 1 deleted item, and 1 tenant_b item.
    zeta_pub: dict[str, Any] | None = None
    for idx in range(1, 12):
        title = "Zeta Deployment Runbook" if idx == 11 else f"Service Note {idx}"
        text = (
            "Zeta deployment completed in eu-west."
            if idx == 11
            else f"Service note {idx} operational memo."
        )
        pub = await _seed_source_and_publish(
            db_pool,
            repo,
            ingest_repo,
            tenant=tenant_a,
            title=title,
            exact_text=text,
            block_specs=[
                {
                    "block_order": 0,
                    "block_type": "paragraph",
                    "char_start": 0,
                    "char_end": len(text),
                    "block_text": text,
                }
            ],
            assertion_specs=[
                {"assertion_text": text, "char_start": 0, "char_end": len(text)}
            ],
            chunk_specs=[{"chunk_index": 0, "exact_text": text}],
        )
        if idx == 11:
            zeta_pub = pub
    assert zeta_pub is not None

    deleted_pub = await _seed_source_and_publish(
        db_pool,
        repo,
        ingest_repo,
        tenant=tenant_a,
        title="Deleted Deployment",
        exact_text="Deleted deployment should be excluded.",
        block_specs=[
            {
                "block_order": 0,
                "block_type": "paragraph",
                "char_start": 0,
                "char_end": 38,
                "block_text": "Deleted deployment should be excluded.",
            }
        ],
        assertion_specs=[
            {
                "assertion_text": "Deleted deployment should be excluded.",
                "char_start": 0,
                "char_end": 38,
            }
        ],
        chunk_specs=[
            {"chunk_index": 0, "exact_text": "Deleted deployment should be excluded."}
        ],
    )
    async with db_pool.acquire() as conn:
        await conn.execute(
            "UPDATE items SET deleted_at = CURRENT_TIMESTAMP, lifecycle_status = 'DELETED' WHERE id = $1;",
            deleted_pub["item_id"],
        )

    await _seed_source_and_publish(
        db_pool,
        repo,
        ingest_repo,
        tenant=tenant_b,
        title="Tenant B Deployment",
        exact_text="Tenant B deployment secret.",
        block_specs=[
            {
                "block_order": 0,
                "block_type": "paragraph",
                "char_start": 0,
                "char_end": 27,
                "block_text": "Tenant B deployment secret.",
            }
        ],
        assertion_specs=[
            {
                "assertion_text": "Tenant B deployment secret.",
                "char_start": 0,
                "char_end": 27,
            }
        ],
        chunk_specs=[{"chunk_index": 0, "exact_text": "Tenant B deployment secret."}],
    )

    # Full scan across 4 pages (page_size=3 -> 3+3+3+2 = 11)
    scanner = ExhaustiveScanner(repo, max_pages=10, timeout_seconds=5.0, page_size=3)
    manifest = await scanner.scan(
        workspace_id=tenant_a["workspace_id"],
        user_id=tenant_a["user_id"],
        query="List all my deployments",
    )
    assert manifest.is_complete is True
    assert manifest.inventory_label == "complete_inventory"
    assert manifest.qualification_notice is None
    assert manifest.pages_scanned == 4
    assert manifest.total_scanned == 11
    assert len(manifest.visited_ids) == 11
    assert len(manifest.matched_entries) == 1
    assert manifest.matched_entries[0]["title"] == "Zeta Deployment Runbook"

    # Interrupted scan (scan_max_pages=2) must downgrade optimistic COMPLETE -> PARTIAL!
    pack = await V2EvidencePackBuilder(expansion_store=repo).build(
        workspace_id=tenant_a["workspace_id"],
        user_id=tenant_a["user_id"],
        candidates=[
            _chunk_row_to_reranked(
                {**zeta_pub["chunks"][0], "item_title": "Zeta Deployment Runbook"},
                rerank_score=0.95,
            )
        ],
    )
    optimistic = EvidenceAssessment(
        subquestions=[
            SubquestionAssessment(
                subquestion="List all my deployments",
                outcome=EvidenceOutcome.COMPLETE,
                supporting_passage_ids=["E1"],
            )
        ],
        overall_outcome=EvidenceOutcome.COMPLETE,
    )
    assessor = EvidenceSufficiencyAssessor(_ScriptedAssessorChatModel([optimistic]))
    # Note: EvidenceSufficiencyAssessor.evaluate uses ExhaustiveScanner default page_size=50,
    # so test with explicit ExhaustiveScanner(page_size=3, max_pages=2) AND scan_max_pages=2
    # by testing scan_max_pages on > 50 rows or validating scanner directly + assessor scan_max_pages:
    partial_manifest = await ExhaustiveScanner(
        repo, max_pages=2, timeout_seconds=5.0, page_size=3
    ).scan(
        workspace_id=tenant_a["workspace_id"],
        user_id=tenant_a["user_id"],
        query="List all my deployments",
    )
    assert partial_manifest.is_complete is False
    assert partial_manifest.inventory_label == "qualified_partial_inventory"
    assert partial_manifest.total_scanned == 6
    assert partial_manifest.next_cursor is not None

    # Also verify assessor.evaluate() with a 55-item corpus or scan_store wrapper stops at scan_max_pages=1
    # Here we test evaluate() with a thin page_size=3 wrapper around real PG repo!
    class _SmallPagePGStore:
        async def list_scoped_items_or_assertions_page(
            self,
            *,
            workspace_id: uuid.UUID | str,
            user_id: uuid.UUID | str,
            cursor: str | None = None,
            limit: int = 50,
        ) -> tuple[list[dict[str, Any]], str | None]:
            return await repo.list_scoped_items_or_assertions_page(
                workspace_id=workspace_id,
                user_id=user_id,
                cursor=cursor,
                limit=min(limit, 3),
            )

    eval_partial = await assessor.evaluate(
        query="List all my deployments",
        subquestions=["List all my deployments"],
        evidence_pack=pack,
        scan_store=_SmallPagePGStore(),
        workspace_id=tenant_a["workspace_id"],
        user_id=tenant_a["user_id"],
        scan_max_pages=2,
    )
    assert eval_partial.final_outcome == FinalSufficiencyOutcome.PARTIAL
    assert eval_partial.exhaustive_manifest is not None
    assert eval_partial.exhaustive_manifest.is_complete is False
    assert eval_partial.exhaustive_manifest.pages_scanned == 2
    assert eval_partial.exhaustive_manifest.total_scanned == 6
    assert any("partial" in msg.lower() for msg in eval_partial.missing_information)
