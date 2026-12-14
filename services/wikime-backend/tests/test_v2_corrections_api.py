"""Integration tests for Phase 5 Stage 5.1 (P05.S1.GATE) v2 draft assertions, corrections, and concurrency."""

from __future__ import annotations

import uuid
from datetime import UTC, datetime, timedelta
from typing import Any

import asyncpg
import pytest
from app.knowledge.schemas import IngestDraftDTO
from httpx import AsyncClient
from pydantic import BaseModel, ConfigDict, Field
from wikime_db.hashing import compute_approx_fingerprint, compute_exact_source_sha256
from wikime_db.repositories import (
    IngestRepository,
    KnowledgeEvidenceRepository,
    MemoryRepository,
)

from tests.conftest import KnowledgeTestHarness, create_user_with_workspace


class _LegacyIngestDraftSubsetDTO(BaseModel):
    """Pre-v2 client schema ignoring additive Stage 5.1 fields."""

    model_config = ConfigDict(extra="ignore")

    ingest_id: uuid.UUID
    item_id: uuid.UUID | None = None
    item_version_id: uuid.UUID | None = None
    status: str
    review_revision: int
    title: str | None = None
    summary: str | None = None
    topics: list[str] = Field(default_factory=list)
    entities: list[str] = Field(default_factory=list)
    claims: list[Any] = Field(default_factory=list)
    sources: list[Any] = Field(default_factory=list)
    extracted_text_preview: str | None = None
    warnings: list[Any] = Field(default_factory=list)
    conflicts: list[Any] = Field(default_factory=list)
    failure: Any | None = None
    analyzed_at: datetime | None = None
    created_at: datetime
    updated_at: datetime


def _auth_headers(
    harness: KnowledgeTestHarness,
    user: dict[str, Any],
) -> dict[str, str]:
    token = harness.issue_token(
        user_id=user["user_id"],
        email=user["email"],
        org_id=user["org_id"],
        workspace_id=user["workspace_id"],
        role=str(user.get("role", "owner")),
    )
    return {"Authorization": f"Bearer {token}"}


def _span_for(source_text: str, needle: str) -> tuple[int, int]:
    start = source_text.index(needle)
    return start, start + len(needle)


async def _seed_revision_blocks_and_assertions(
    conn: asyncpg.Connection,
    *,
    workspace_id: uuid.UUID,
    user_id: uuid.UUID,
    ingest_id: uuid.UUID | None,
    source_text: str,
    assertion_specs: list[dict[str, Any]],
) -> dict[str, Any]:
    """Create an immutable source revision, structural blocks, assertions, and evidence spans."""
    evidence_repo = KnowledgeEvidenceRepository()
    rev = await evidence_repo.create_source_revision(
        workspace_id=workspace_id,
        user_id=user_id,
        ingest_id=ingest_id,
        source_kind="pasted_text",
        exact_text=source_text,
        exact_sha256=compute_exact_source_sha256(source_text),
        approx_fingerprint=compute_approx_fingerprint(source_text),
        provenance_quality="exact_original",
        conn=conn,
    )

    first_nl = source_text.find("\n")
    if first_nl > 0 and source_text.startswith("#"):
        heading_end = first_nl
        heading_text = source_text[:heading_end].lstrip("# ").strip()
        body_start = first_nl + 1
        while body_start < len(source_text) and source_text[body_start] == "\n":
            body_start += 1
        block_specs = [
            {
                "block_order": 0,
                "block_type": "heading",
                "heading_path": [heading_text],
                "char_start": 0,
                "char_end": heading_end,
                "block_text": source_text[0:heading_end],
            },
            {
                "block_order": 1,
                "block_type": "paragraph",
                "heading_path": [heading_text],
                "char_start": body_start,
                "char_end": len(source_text),
                "block_text": source_text[body_start:],
            },
        ]
    else:
        block_specs = [
            {
                "block_order": 0,
                "block_type": "paragraph",
                "heading_path": [],
                "char_start": 0,
                "char_end": len(source_text),
                "block_text": source_text,
            }
        ]

    blocks = await evidence_repo.insert_blocks(
        source_revision_id=rev["id"],
        workspace_id=workspace_id,
        user_id=user_id,
        blocks=block_specs,
        conn=conn,
    )

    t0 = datetime.now(UTC)
    assertions: list[dict[str, Any]] = []
    evidences: list[dict[str, Any]] = []
    for idx, spec in enumerate(assertion_specs):
        assertion = await evidence_repo.create_assertion(
            source_revision_id=rev["id"],
            workspace_id=workspace_id,
            user_id=user_id,
            assertion_kind=spec.get("kind", "fact"),
            assertion_text=spec["text"],
            manifest_fingerprint=f"sha256:manifest-{idx}",
            verification_status=spec.get("verification_status", "SUPPORTED"),
            now=t0 + timedelta(seconds=idx),
            conn=conn,
        )
        assertions.append(assertion)
        quotation = spec.get("quotation")
        if quotation:
            c_start, c_end = _span_for(source_text, quotation)
            target_block = next(
                (b for b in blocks if b["char_start"] <= c_start and c_end <= b["char_end"]),
                blocks[-1],
            )
            ev = await evidence_repo.add_assertion_evidence(
                assertion_id=assertion["id"],
                source_revision_id=rev["id"],
                block_id=target_block["id"],
                workspace_id=workspace_id,
                user_id=user_id,
                char_start=c_start,
                char_end=c_end,
                quotation=quotation,
                conn=conn,
            )
            evidences.append(ev)

    return {
        "revision": rev,
        "blocks": blocks,
        "assertions": assertions,
        "evidences": evidences,
    }


async def _seed_v2_awaiting_review_draft(
    db_pool: asyncpg.Pool,
    *,
    workspace_id: uuid.UUID,
    user_id: uuid.UUID,
    title: str = "PostgreSQL Port Config",
    summary: str = "Primary Postgres listens on 5432 behind PgBouncer on 6432.",
    source_text: str = (
        "# Database Ports\n\n"
        "Primary PostgreSQL listens on port 5432. "
        "PgBouncer pools connections on port 6432. "
        "Idle transaction timeout is 30 seconds."
    ),
    assertion_specs: list[dict[str, Any]] | None = None,
    warnings: list[dict[str, Any]] | None = None,
) -> dict[str, Any]:
    """Create an AWAITING_REVIEW draft backed by an analyzed v2 source revision and assertions."""
    specs = assertion_specs or [
        {
            "kind": "fact",
            "text": "Primary PostgreSQL listens on port 5432.",
            "quotation": "Primary PostgreSQL listens on port 5432.",
            "verification_status": "SUPPORTED",
        },
        {
            "kind": "fact",
            "text": "PgBouncer pools connections on port 6432.",
            "quotation": "PgBouncer pools connections on port 6432.",
            "verification_status": "SUPPORTED",
        },
        {
            "kind": "decision",
            "text": "Idle transaction timeout is 30 seconds.",
            "quotation": "Idle transaction timeout is 30 seconds.",
            "verification_status": "SUPPORTED",
        },
    ]

    ingest_repo = IngestRepository()
    async with db_pool.acquire() as conn, conn.transaction():
        draft = await ingest_repo.create_draft(
            workspace_id=workspace_id,
            user_id=user_id,
            raw_text_input=source_text,
            conn=conn,
        )
        seeded = await _seed_revision_blocks_and_assertions(
            conn,
            workspace_id=workspace_id,
            user_id=user_id,
            ingest_id=draft["id"],
            source_text=source_text,
            assertion_specs=specs,
        )
        rev_id = seeded["revision"]["id"]
        await conn.execute(
            "UPDATE ingest_drafts SET source_revision_id = $2 WHERE id = $1;",
            draft["id"],
            rev_id,
        )
        await ingest_repo.transition_status(ingest_id=draft["id"], to_status="EXTRACTING", conn=conn)
        await ingest_repo.transition_status(ingest_id=draft["id"], to_status="ANALYZING", conn=conn)
        saved = await ingest_repo.save_analysis_result(
            ingest_id=draft["id"],
            proposed_title=title,
            proposed_summary=summary,
            proposed_topics=["Database", "PostgreSQL"],
            proposed_entities=["PostgreSQL", "PgBouncer"],
            proposed_claims=[s["text"] for s in specs],
            warnings=warnings or [],
            analyzed_source_revision_id=rev_id,
            analyzed_manifest_fingerprint="sha256:manifest-initial",
            analyzed_knowledge_revision=1,
            conn=conn,
        )

    return {
        "draft": saved,
        "source_text": source_text,
        **seeded,
    }


async def _seed_v2_indexed_memory(
    db_pool: asyncpg.Pool,
    *,
    workspace_id: uuid.UUID,
    user_id: uuid.UUID,
    org_id: uuid.UUID | None,
    title: str = "Production Cache Policy",
    summary: str = "Redis TTL is 300 seconds for session keys.",
    source_text: str = (
        "# Cache Policy\n\n"
        "Redis TTL is 300 seconds for session keys. "
        "Session eviction uses allkeys-lru."
    ),
) -> dict[str, Any]:
    """Publish an INDEXED memory with v2 source revision, assertions, and version source links."""
    mem_repo = MemoryRepository()
    evidence_repo = KnowledgeEvidenceRepository()
    async with db_pool.acquire() as conn, conn.transaction():
        published = await mem_repo.publish_item_version(
            workspace_id=workspace_id,
            user_id=user_id,
            org_id=org_id,
            title=title,
            summary=summary,
            extracted_text=source_text,
            source_kind="pasted_text",
            normalized_content_hash=compute_approx_fingerprint(source_text),
            topics=["Caching"],
            entities=["Redis"],
            claims=[
                "Redis TTL is 300 seconds for session keys.",
                "Session eviction uses allkeys-lru.",
            ],
            conn=conn,
        )
        seeded = await _seed_revision_blocks_and_assertions(
            conn,
            workspace_id=workspace_id,
            user_id=user_id,
            ingest_id=None,
            source_text=source_text,
            assertion_specs=[
                {
                    "kind": "fact",
                    "text": "Redis TTL is 300 seconds for session keys.",
                    "quotation": "Redis TTL is 300 seconds for session keys.",
                    "verification_status": "SUPPORTED",
                },
                {
                    "kind": "decision",
                    "text": "Session eviction uses allkeys-lru.",
                    "quotation": "Session eviction uses allkeys-lru.",
                    "verification_status": "SUPPORTED",
                },
            ],
        )
        rev_id = seeded["revision"]["id"]
        version_id = published["version"]["id"]
        await evidence_repo.record_memory_version_sources(
            item_version_id=version_id,
            workspace_id=workspace_id,
            user_id=user_id,
            sources=[{"source_revision_id": rev_id, "source_role": "primary"}],
            conn=conn,
        )
        await evidence_repo.record_memory_version_assertions(
            item_version_id=version_id,
            workspace_id=workspace_id,
            user_id=user_id,
            assertions=[
                {"assertion_id": a["id"], "inclusion_status": "INCLUDED"}
                for a in seeded["assertions"]
            ],
            conn=conn,
        )

    return {
        "item": published["item"],
        "version": published["version"],
        "source_text": source_text,
        **seeded,
    }


@pytest.mark.asyncio
async def test_v2_draft_detail_and_paginated_assertions_with_tenant_isolation(
    client: AsyncClient,
    db_pool: asyncpg.Pool,
    seeded_user: dict[str, Any],
    knowledge_harness: KnowledgeTestHarness,
) -> None:
    knowledge_harness.update_settings(KNOWLEDGE_ACCURACY_V2_ENABLED=True)
    headers_a = _auth_headers(knowledge_harness, seeded_user)
    user_b = await create_user_with_workspace(db_pool, email="other-v2-reader@wikime.dev")
    headers_b = _auth_headers(knowledge_harness, user_b)

    seeded = await _seed_v2_awaiting_review_draft(
        db_pool,
        workspace_id=seeded_user["workspace_id"],
        user_id=seeded_user["user_id"],
        warnings=[{"code": "PARTIAL_OCR", "message": "Page 2 had low contrast."}],
    )
    draft = seeded["draft"]
    ingest_id = draft["id"]
    rev_id = seeded["revision"]["id"]
    source_text = seeded["source_text"]
    assertion_ids = [str(a["id"]) for a in seeded["assertions"]]

    # 1. GET /api/v1/ingest/{ingest_id} preserves legacy fields and includes Stage 5.1 additive fields
    detail_resp = await client.get(f"/api/v1/ingest/{ingest_id}", headers=headers_a)
    assert detail_resp.status_code == 200
    dto = detail_resp.json()

    # Legacy client compatibility + full DTO validation
    legacy_parsed = _LegacyIngestDraftSubsetDTO.model_validate(dto)
    assert legacy_parsed.ingest_id == ingest_id
    assert legacy_parsed.status == "AWAITING_REVIEW"
    assert legacy_parsed.review_revision == 1
    assert legacy_parsed.title == "PostgreSQL Port Config"
    assert len(legacy_parsed.claims) == 3
    IngestDraftDTO.model_validate(dto)

    # Additive Stage 5.1 fields
    assert dto["source_revision_id"] == str(rev_id)
    assert dto["analyzed_source_revision_id"] == str(rev_id)
    assert "analysis_revision" in dto
    assert isinstance(dto["analysis_status"], str)
    assert dto["analysis_status"] != "STALE"
    assert dto["total_assertions_count"] == 3
    assert isinstance(dto["assertion_previews"], list)
    assert len(dto["assertion_previews"]) >= 1
    assert "extraction_warnings" in dto
    assert isinstance(dto["extraction_warnings"], list)
    assert dto["expires_at"] is not None

    # 2. GET /api/v1/ingest/{ingest_id}/assertions paginated with evidence_excerpts
    page1_resp = await client.get(
        f"/api/v1/ingest/{ingest_id}/assertions?limit=2&offset=0",
        headers=headers_a,
    )
    assert page1_resp.status_code == 200
    page1 = page1_resp.json()
    assert page1["ingest_id"] == str(ingest_id)
    assert page1["source_revision_id"] == str(rev_id)
    assert page1["total"] == 3
    assert page1["limit"] == 2
    assert page1["offset"] == 0
    assert len(page1["items"]) == 2

    for item in page1["items"]:
        excerpts = item["evidence_excerpts"]
        assert len(excerpts) == 1
        ex = excerpts[0]
        assert set(ex.keys()) >= {
            "span_id",
            "block_id",
            "start",
            "end",
            "quotation",
            "heading_path",
        }
        assert ex["heading_path"] == ["Database Ports"]
        assert source_text[ex["start"] : ex["end"]] == ex["quotation"]

    page2_resp = await client.get(
        f"/api/v1/ingest/{ingest_id}/assertions?limit=2&offset=2",
        headers=headers_a,
    )
    assert page2_resp.status_code == 200
    page2 = page2_resp.json()
    assert page2["total"] == 3
    assert page2["limit"] == 2
    assert page2["offset"] == 2
    assert len(page2["items"]) == 1

    returned_ids = [
        str(item.get("assertion_id") or item.get("id"))
        for item in [*page1["items"], *page2["items"]]
    ]
    assert returned_ids == assertion_ids

    # 3. Tenant/user isolation -> 404 for another user/workspace
    other_detail = await client.get(f"/api/v1/ingest/{ingest_id}", headers=headers_b)
    assert other_detail.status_code == 404

    other_assertions = await client.get(
        f"/api/v1/ingest/{ingest_id}/assertions",
        headers=headers_b,
    )
    assert other_assertions.status_code == 404


@pytest.mark.asyncio
async def test_ingest_correction_lifecycle_staleness_provenance_and_idempotency(
    client: AsyncClient,
    db_pool: asyncpg.Pool,
    seeded_user: dict[str, Any],
    knowledge_harness: KnowledgeTestHarness,
) -> None:
    knowledge_harness.update_settings(KNOWLEDGE_ACCURACY_V2_ENABLED=True)
    headers_a = _auth_headers(knowledge_harness, seeded_user)
    user_b = await create_user_with_workspace(db_pool, email="other-v2-editor@wikime.dev")
    headers_b = _auth_headers(knowledge_harness, user_b)

    original_text = (
        "# Database Ports\n\n"
        "Primary PostgreSQL listens on port 5432. "
        "PgBouncer pools connections on port 6432."
    )
    seeded = await _seed_v2_awaiting_review_draft(
        db_pool,
        workspace_id=seeded_user["workspace_id"],
        user_id=seeded_user["user_id"],
        source_text=original_text,
        assertion_specs=[
            {
                "kind": "fact",
                "text": "Primary PostgreSQL listens on port 5432.",
                "quotation": "Primary PostgreSQL listens on port 5432.",
            },
            {
                "kind": "fact",
                "text": "PgBouncer pools connections on port 6432.",
                "quotation": "PgBouncer pools connections on port 6432.",
            },
        ],
    )
    ingest_id = seeded["draft"]["id"]
    rev1_id = seeded["revision"]["id"]
    target_assertion_id = seeded["assertions"][1]["id"]

    # Seed a separate draft for User A and a draft for User B to test supersedes target scoping
    other_draft_a = await _seed_v2_awaiting_review_draft(
        db_pool,
        workspace_id=seeded_user["workspace_id"],
        user_id=seeded_user["user_id"],
        source_text="# Other Draft\n\nRedis runs on port 6379.",
        assertion_specs=[
            {
                "kind": "fact",
                "text": "Redis runs on port 6379.",
                "quotation": "Redis runs on port 6379.",
            }
        ],
    )
    other_draft_b = await _seed_v2_awaiting_review_draft(
        db_pool,
        workspace_id=user_b["workspace_id"],
        user_id=user_b["user_id"],
        source_text="# Tenant B\n\nMySQL runs on port 3306.",
        assertion_specs=[
            {
                "kind": "fact",
                "text": "MySQL runs on port 3306.",
                "quotation": "MySQL runs on port 3306.",
            }
        ],
    )

    # 1. Stale review_revision -> 409 REVIEW_REVISION_CONFLICT with latest_draft
    stale_resp = await client.post(
        f"/api/v1/ingest/{ingest_id}/corrections",
        headers=headers_a,
        json={"review_revision": 99, "text": "PgBouncer pools connections on port 6433."},
    )
    assert stale_resp.status_code == 409
    stale_body = stale_resp.json()
    assert stale_body["code"] == "REVIEW_REVISION_CONFLICT"
    assert stale_body["latest_draft"]["review_revision"] == 1

    # 2. Unauthorized / nonexistent / other-draft supersedes_assertion_ids -> 404 INVALID_SUPERSEDES_TARGET
    for bad_target in (
        uuid.uuid4(),
        other_draft_a["assertions"][0]["id"],
        other_draft_b["assertions"][0]["id"],
    ):
        bad_resp = await client.post(
            f"/api/v1/ingest/{ingest_id}/corrections",
            headers=headers_a,
            json={
                "review_revision": 1,
                "text": "PgBouncer pools connections on port 6433.",
                "supersedes_assertion_ids": [str(bad_target)],
            },
        )
        assert bad_resp.status_code == 404
        assert bad_resp.json()["code"] == "INVALID_SUPERSEDES_TARGET"

    # 3. Tenant isolation on POST /corrections -> 404
    unauth_resp = await client.post(
        f"/api/v1/ingest/{ingest_id}/corrections",
        headers=headers_b,
        json={"review_revision": 1, "text": "Cross-tenant attempt"},
    )
    assert unauth_resp.status_code == 404

    # 4. Happy path correction with Idempotency-Key -> 202 QUEUED, analysis_status="STALE"
    corrected_text = "PgBouncer actually pools connections on port 6433."
    corr_payload = {
        "review_revision": 1,
        "text": corrected_text,
        "supersedes_assertion_ids": [str(target_assertion_id)],
    }
    corr_resp = await client.post(
        f"/api/v1/ingest/{ingest_id}/corrections",
        headers={**headers_a, "Idempotency-Key": "draft-corr-key-1"},
        json=corr_payload,
    )
    assert corr_resp.status_code == 202
    corr_body = corr_resp.json()
    assert corr_body["ingest_id"] == str(ingest_id)
    assert corr_body["status"] == "QUEUED"
    assert corr_body["review_revision"] == 2
    assert corr_body["analysis_status"] == "STALE"
    new_rev_id = uuid.UUID(corr_body["source_revision_id"])
    assert new_rev_id != rev1_id
    job_id = uuid.UUID(corr_body["job_id"])

    # Verify DB provenance & immutability
    async with db_pool.acquire() as conn:
        draft_row = await conn.fetchrow("SELECT * FROM ingest_drafts WHERE id = $1;", ingest_id)
        assert draft_row is not None
        assert draft_row["raw_text_input"] == original_text
        assert draft_row["source_revision_id"] == new_rev_id
        assert draft_row["analyzed_source_revision_id"] != new_rev_id
        assert draft_row["status"] == "QUEUED"
        assert draft_row["review_revision"] == 2

        rev1_row = await conn.fetchrow(
            "SELECT * FROM knowledge_source_revisions WHERE id = $1;",
            rev1_id,
        )
        assert rev1_row is not None
        assert rev1_row["exact_text"] == original_text
        assert rev1_row["source_kind"] == "pasted_text"

        rev2_row = await conn.fetchrow(
            "SELECT * FROM knowledge_source_revisions WHERE id = $1;",
            new_rev_id,
        )
        assert rev2_row is not None
        assert rev2_row["source_kind"] == "correction"
        assert rev2_row["provenance_quality"] == "user_correction"
        assert rev2_row["exact_text"] == corrected_text
        assert rev2_row["predecessor_revision_id"] == rev1_id

        jobs = await conn.fetch(
            "SELECT * FROM knowledge_jobs WHERE ingest_id = $1 AND job_type = 'PROCESS_UPLOAD' ORDER BY created_at;",
            ingest_id,
        )
        assert len(jobs) == 1
        assert jobs[0]["id"] == job_id
        assert jobs[0]["status"] == "queued"

    # 5. Idempotency replay returns identical 202 payload without creating a second revision/job
    replay_resp = await client.post(
        f"/api/v1/ingest/{ingest_id}/corrections",
        headers={**headers_a, "Idempotency-Key": "draft-corr-key-1"},
        json=corr_payload,
    )
    assert replay_resp.status_code == 202
    assert replay_resp.json() == corr_body

    async with db_pool.acquire() as conn:
        rev_count = await conn.fetchval(
            "SELECT COUNT(*) FROM knowledge_source_revisions WHERE ingest_id = $1;",
            ingest_id,
        )
        job_count = await conn.fetchval(
            "SELECT COUNT(*) FROM knowledge_jobs WHERE ingest_id = $1 AND job_type = 'PROCESS_UPLOAD';",
            ingest_id,
        )
        assert rev_count == 2
        assert job_count == 1

    # Different payload with same Idempotency-Key -> 409 IDEMPOTENCY_KEY_CONFLICT
    mismatch_resp = await client.post(
        f"/api/v1/ingest/{ingest_id}/corrections",
        headers={**headers_a, "Idempotency-Key": "draft-corr-key-1"},
        json={"review_revision": 1, "text": "Different correction text."},
    )
    assert mismatch_resp.status_code == 409
    assert mismatch_resp.json()["code"] == "IDEMPOTENCY_KEY_CONFLICT"

    # 6. GET /api/v1/ingest/{ingest_id} reports STALE while analyzed_source_revision_id != source_revision_id
    stale_get = await client.get(f"/api/v1/ingest/{ingest_id}", headers=headers_a)
    assert stale_get.status_code == 200
    assert stale_get.json()["analysis_status"] == "STALE"
    assert stale_get.json()["source_revision_id"] == str(new_rev_id)

    # 7. Confirm while status is AWAITING_REVIEW but analysis is stale -> 409 ANALYSIS_STALE
    async with db_pool.acquire() as conn:
        await conn.execute(
            "UPDATE ingest_drafts SET status = 'AWAITING_REVIEW' WHERE id = $1;",
            ingest_id,
        )

    stale_confirm = await client.post(
        f"/api/v1/ingest/{ingest_id}/confirm",
        headers=headers_a,
        json={"review_revision": 2},
    )
    assert stale_confirm.status_code == 409
    assert stale_confirm.json()["code"] == "ANALYSIS_STALE"

    # 8. Once analyzed_source_revision_id matches source_revision_id, confirm succeeds (202)
    async with db_pool.acquire() as conn:
        await conn.execute(
            """
            UPDATE ingest_drafts
            SET analyzed_source_revision_id = source_revision_id,
                analyzed_at = NOW()
            WHERE id = $1;
            """,
            ingest_id,
        )

    fresh_get = await client.get(f"/api/v1/ingest/{ingest_id}", headers=headers_a)
    assert fresh_get.status_code == 200
    assert fresh_get.json()["analysis_status"] != "STALE"

    fresh_confirm = await client.post(
        f"/api/v1/ingest/{ingest_id}/confirm",
        headers=headers_a,
        json={"review_revision": 2},
    )
    assert fresh_confirm.status_code == 202
    assert fresh_confirm.json()["status"] == "INDEXING"


@pytest.mark.asyncio
async def test_memory_correction_opens_draft_and_enforces_version_concurrency(
    client: AsyncClient,
    db_pool: asyncpg.Pool,
    seeded_user: dict[str, Any],
    knowledge_harness: KnowledgeTestHarness,
) -> None:
    knowledge_harness.update_settings(KNOWLEDGE_ACCURACY_V2_ENABLED=True)
    headers_a = _auth_headers(knowledge_harness, seeded_user)
    user_b = await create_user_with_workspace(db_pool, email="other-v2-mem@wikime.dev")
    headers_b = _auth_headers(knowledge_harness, user_b)

    mem_a = await _seed_v2_indexed_memory(
        db_pool,
        workspace_id=seeded_user["workspace_id"],
        user_id=seeded_user["user_id"],
        org_id=seeded_user["org_id"],
    )
    item_id = mem_a["item"]["id"]
    v1_id = mem_a["version"]["id"]
    a1_id = mem_a["assertions"][0]["id"]

    # Seed another memory in same workspace to verify supersedes target scoping
    mem_other = await _seed_v2_indexed_memory(
        db_pool,
        workspace_id=seeded_user["workspace_id"],
        user_id=seeded_user["user_id"],
        org_id=seeded_user["org_id"],
        title="Unrelated Memory",
        summary="Unrelated summary",
        source_text="# Unrelated\n\nRedis TTL is 300 seconds for session keys. Session eviction uses allkeys-lru.",
    )
    unrelated_assertion_id = mem_other["assertions"][0]["id"]

    # 1. Stale expected_version_id -> 409 MEMORY_VERSION_CONFLICT
    stale_mem = await client.post(
        f"/api/v1/memories/{item_id}/corrections",
        headers=headers_a,
        json={
            "expected_version_id": str(uuid.uuid4()),
            "text": "Redis TTL is 600 seconds for session keys.",
        },
    )
    assert stale_mem.status_code == 409
    assert stale_mem.json()["code"] == "MEMORY_VERSION_CONFLICT"

    # 2. Invalid/other-memory supersedes_assertion_ids -> 404 INVALID_SUPERSEDES_TARGET
    for bad_aid in (uuid.uuid4(), unrelated_assertion_id):
        bad_sup = await client.post(
            f"/api/v1/memories/{item_id}/corrections",
            headers=headers_a,
            json={
                "expected_version_id": str(v1_id),
                "text": "Redis TTL is 600 seconds for session keys.",
                "supersedes_assertion_ids": [str(bad_aid)],
            },
        )
        assert bad_sup.status_code == 404
        assert bad_sup.json()["code"] == "INVALID_SUPERSEDES_TARGET"

    # 3. Tenant isolation -> 404
    unauth_mem = await client.post(
        f"/api/v1/memories/{item_id}/corrections",
        headers=headers_b,
        json={
            "expected_version_id": str(v1_id),
            "text": "Cross-tenant memory edit",
        },
    )
    assert unauth_mem.status_code == 404

    # 4. Happy path opens linked QUEUED draft while keeping published memory INDEXED & unchanged
    corr_text = "Redis TTL is 900 seconds for session keys."
    mem_corr_payload = {
        "expected_version_id": str(v1_id),
        "text": corr_text,
        "supersedes_assertion_ids": [str(a1_id)],
    }
    corr_resp = await client.post(
        f"/api/v1/memories/{item_id}/corrections",
        headers={**headers_a, "Idempotency-Key": "mem-corr-key-1"},
        json=mem_corr_payload,
    )
    assert corr_resp.status_code == 202
    corr_body = corr_resp.json()
    corr_ingest_id = uuid.UUID(corr_body["ingest_id"])
    corr_rev_id = uuid.UUID(corr_body["source_revision_id"])
    assert corr_body["status"] == "QUEUED"
    assert corr_body["review_revision"] == 1

    async with db_pool.acquire() as conn:
        draft_row = await conn.fetchrow(
            "SELECT * FROM ingest_drafts WHERE id = $1;",
            corr_ingest_id,
        )
        assert draft_row is not None
        assert draft_row["item_id"] == item_id
        assert draft_row["item_version_id"] == v1_id
        assert draft_row["source_revision_id"] == corr_rev_id
        assert draft_row["status"] == "QUEUED"
        assert draft_row["review_revision"] == 1

        rev_row = await conn.fetchrow(
            "SELECT * FROM knowledge_source_revisions WHERE id = $1;",
            corr_rev_id,
        )
        assert rev_row is not None
        assert rev_row["source_kind"] == "correction"
        assert rev_row["provenance_quality"] == "user_correction"
        assert rev_row["exact_text"] == corr_text

        item_row = await conn.fetchrow("SELECT * FROM items WHERE id = $1;", item_id)
        assert item_row is not None
        assert item_row["lifecycle_status"] == "INDEXED"
        assert item_row["current_version_id"] == v1_id

    # Published memory API remains completely unchanged until confirmation
    mem_detail = await client.get(f"/api/v1/memories/{item_id}", headers=headers_a)
    assert mem_detail.status_code == 200
    assert mem_detail.json()["current_version_id"] == str(v1_id)
    assert mem_detail.json()["summary"] == "Redis TTL is 300 seconds for session keys."

    # 5. Idempotency replay & conflict
    replay_mem = await client.post(
        f"/api/v1/memories/{item_id}/corrections",
        headers={**headers_a, "Idempotency-Key": "mem-corr-key-1"},
        json=mem_corr_payload,
    )
    assert replay_mem.status_code == 202
    assert replay_mem.json() == corr_body

    async with db_pool.acquire() as conn:
        draft_cnt = await conn.fetchval(
            "SELECT COUNT(*) FROM ingest_drafts WHERE item_id = $1;",
            item_id,
        )
        job_cnt = await conn.fetchval(
            "SELECT COUNT(*) FROM knowledge_jobs WHERE ingest_id = $1;",
            corr_ingest_id,
        )
        assert draft_cnt == 1
        assert job_cnt == 1

    conflict_mem = await client.post(
        f"/api/v1/memories/{item_id}/corrections",
        headers={**headers_a, "Idempotency-Key": "mem-corr-key-1"},
        json={
            "expected_version_id": str(v1_id),
            "text": "Conflicting payload with reused key.",
        },
    )
    assert conflict_mem.status_code == 409
    assert conflict_mem.json()["code"] == "IDEMPOTENCY_KEY_CONFLICT"

    # 6. Concurrent version advancement before confirmation -> confirm_draft rejects with 409 MEMORY_VERSION_CONFLICT
    ingest_repo = IngestRepository()
    mem_repo = MemoryRepository()
    async with db_pool.acquire() as conn:
        await ingest_repo.transition_status(
            ingest_id=corr_ingest_id,
            to_status="EXTRACTING",
            conn=conn,
        )
        await ingest_repo.transition_status(
            ingest_id=corr_ingest_id,
            to_status="ANALYZING",
            conn=conn,
        )
        await ingest_repo.save_analysis_result(
            ingest_id=corr_ingest_id,
            proposed_title="Production Cache Policy",
            proposed_summary="Redis TTL is 900 seconds for session keys.",
            proposed_topics=["Caching"],
            proposed_entities=["Redis"],
            proposed_claims=["Redis TTL is 900 seconds for session keys."],
            analyzed_source_revision_id=corr_rev_id,
            analyzed_manifest_fingerprint="sha256:manifest-corr",
            conn=conn,
        )
        v2_published = await mem_repo.publish_item_version(
            workspace_id=seeded_user["workspace_id"],
            user_id=seeded_user["user_id"],
            org_id=seeded_user["org_id"],
            target_item_id=item_id,
            title="Production Cache Policy v2",
            summary="Concurrent v2 update published first.",
            extracted_text="Concurrent v2 text",
            conn=conn,
        )
    v2_id = v2_published["version"]["id"]

    stale_confirm = await client.post(
        f"/api/v1/ingest/{corr_ingest_id}/confirm",
        headers=headers_a,
        json={"review_revision": 1},
    )
    assert stale_confirm.status_code == 409
    assert stale_confirm.json()["code"] == "MEMORY_VERSION_CONFLICT"

    async with db_pool.acquire() as conn:
        item_after = await conn.fetchrow("SELECT * FROM items WHERE id = $1;", item_id)
        assert item_after is not None
        assert item_after["current_version_id"] == v2_id
        version_count = await conn.fetchval(
            "SELECT COUNT(*) FROM item_versions WHERE item_id = $1;",
            item_id,
        )
        assert version_count == 2


@pytest.mark.asyncio
async def test_patch_ingest_claims_policy_v2_vs_legacy_v1(
    client: AsyncClient,
    db_pool: asyncpg.Pool,
    seeded_user: dict[str, Any],
    knowledge_harness: KnowledgeTestHarness,
) -> None:
    headers = _auth_headers(knowledge_harness, seeded_user)

    # 1. Draft with source_revision_id (v2 draft), even with flag False -> rejects claims[] with 422
    knowledge_harness.update_settings(KNOWLEDGE_ACCURACY_V2_ENABLED=False)
    v2_seeded = await _seed_v2_awaiting_review_draft(
        db_pool,
        workspace_id=seeded_user["workspace_id"],
        user_id=seeded_user["user_id"],
    )
    v2_ingest_id = v2_seeded["draft"]["id"]
    v2_rev_id = str(v2_seeded["revision"]["id"])

    reject_claims_resp = await client.patch(
        f"/api/v1/ingest/{v2_ingest_id}",
        headers=headers,
        json={"review_revision": 1, "claims": ["Arbitrary mutated claim"]},
    )
    assert reject_claims_resp.status_code == 422
    reject_body = reject_claims_resp.json()
    assert reject_body["code"] == "FACTUAL_CLAIMS_READ_ONLY"
    assert "correction" in reject_body["detail"].lower()

    # Title/summary presentation edits succeed on v2 draft without altering source_revision_id
    pres_resp = await client.patch(
        f"/api/v1/ingest/{v2_ingest_id}",
        headers=headers,
        json={
            "review_revision": 1,
            "title": "Presentation Title Only",
            "summary": "Presentation summary only",
        },
    )
    assert pres_resp.status_code == 200
    pres_body = pres_resp.json()
    assert pres_body["review_revision"] == 2
    assert pres_body["title"] == "Presentation Title Only"
    assert pres_body["summary"] == "Presentation summary only"
    assert pres_body["source_revision_id"] == v2_rev_id

    # 2. Legacy v1 draft (source_revision_id is None):
    #    - With flag disabled, claims[] mutation remains compatible (200).
    #    - With flag enabled, claims[] mutation is rejected with 422 FACTUAL_CLAIMS_READ_ONLY.
    ingest_repo = IngestRepository()
    async with db_pool.acquire() as conn:
        v1_draft = await ingest_repo.create_draft(
            workspace_id=seeded_user["workspace_id"],
            user_id=seeded_user["user_id"],
            raw_text_input="Legacy note text",
            conn=conn,
        )
        await ingest_repo.transition_status(ingest_id=v1_draft["id"], to_status="EXTRACTING", conn=conn)
        await ingest_repo.transition_status(ingest_id=v1_draft["id"], to_status="ANALYZING", conn=conn)
        await ingest_repo.save_analysis_result(
            ingest_id=v1_draft["id"],
            proposed_title="Legacy Title",
            proposed_summary="Legacy summary",
            proposed_claims=["Original v1 claim"],
            conn=conn,
        )

    v1_ingest_id = v1_draft["id"]
    legacy_ok = await client.patch(
        f"/api/v1/ingest/{v1_ingest_id}",
        headers=headers,
        json={
            "review_revision": 1,
            "title": "Updated Legacy Title",
            "claims": ["Updated v1 claim"],
        },
    )
    assert legacy_ok.status_code == 200
    assert legacy_ok.json()["review_revision"] == 2
    assert legacy_ok.json()["title"] == "Updated Legacy Title"
    assert legacy_ok.json()["claims"] == ["Updated v1 claim"]

    knowledge_harness.update_settings(KNOWLEDGE_ACCURACY_V2_ENABLED=True)
    flagged_reject = await client.patch(
        f"/api/v1/ingest/{v1_ingest_id}",
        headers=headers,
        json={"review_revision": 2, "claims": ["Rejected under v2 flag"]},
    )
    assert flagged_reject.status_code == 422
    assert flagged_reject.json()["code"] == "FACTUAL_CLAIMS_READ_ONLY"
