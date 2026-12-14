"""Integration tests for Phase 6 Stage 6.3 source-wide deletion, merged memory retention, and historical citation rechecks."""

from __future__ import annotations

import json
import uuid
from typing import Any

import asyncpg
import pytest
from httpx import AsyncClient
from wikime_db.hashing import (
    compute_approx_fingerprint,
    compute_exact_source_sha256,
)
from wikime_db.repositories import (
    ConversationRepository,
    IngestRepository,
    KnowledgeEvidenceRepository,
    MemoryRepository,
)

from tests.conftest import KnowledgeTestHarness, create_user_with_workspace


def _auth_headers(harness: KnowledgeTestHarness, user: dict[str, Any]) -> dict[str, str]:
    token = harness.issue_token(
        user_id=user["user_id"],
        email=user["email"],
        org_id=user["org_id"],
        workspace_id=user["workspace_id"],
        role=str(user.get("role", "owner")),
    )
    return {"Authorization": f"Bearer {token}"}


def _attach_build_vector_spy(
    harness: KnowledgeTestHarness,
    *,
    fail_with: Exception | None = None,
) -> list[dict[str, str | None]]:
    calls: list[dict[str, str | None]] = []

    async def _delete_build_vectors(
        *,
        workspace_id: uuid.UUID | str,
        user_id: uuid.UUID | str,
        item_id: uuid.UUID | str | None = None,
        build_id: uuid.UUID | str | None = None,
        exclude_build_id: uuid.UUID | str | None = None,
        source_revision_id: uuid.UUID | str | None = None,
    ) -> None:
        calls.append(
            {
                "workspace_id": str(workspace_id),
                "user_id": str(user_id),
                "item_id": str(item_id) if item_id is not None else None,
                "build_id": str(build_id) if build_id is not None else None,
                "exclude_build_id": (
                    str(exclude_build_id) if exclude_build_id is not None else None
                ),
                "source_revision_id": (
                    str(source_revision_id) if source_revision_id is not None else None
                ),
            }
        )
        if fail_with is not None:
            raise fail_with

    harness.qdrant_store.delete_build_vectors = _delete_build_vectors  # type: ignore[attr-defined]
    return calls


async def _seed_source_revision_with_assertion(
    conn: asyncpg.Connection,
    *,
    workspace_id: uuid.UUID,
    user_id: uuid.UUID,
    ingest_id: uuid.UUID | None,
    source_text: str,
    assertion_text: str,
) -> tuple[dict[str, Any], dict[str, Any]]:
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
    blocks = await evidence_repo.insert_blocks(
        source_revision_id=rev["id"],
        workspace_id=workspace_id,
        user_id=user_id,
        blocks=[
            {
                "block_order": 0,
                "block_type": "paragraph",
                "heading_path": [],
                "char_start": 0,
                "char_end": len(source_text),
                "block_text": source_text,
            }
        ],
        conn=conn,
    )
    assertion = await evidence_repo.create_assertion(
        source_revision_id=rev["id"],
        workspace_id=workspace_id,
        user_id=user_id,
        assertion_kind="fact",
        assertion_text=assertion_text,
        verification_status="SUPPORTED",
        manifest_fingerprint=compute_exact_source_sha256(json.dumps({"a": assertion_text})),
        manifest_json={"a": assertion_text},
        conn=conn,
    )
    await evidence_repo.add_assertion_evidence(
        assertion_id=assertion["id"],
        source_revision_id=rev["id"],
        block_id=blocks[0]["id"],
        workspace_id=workspace_id,
        user_id=user_id,
        char_start=0,
        char_end=len(source_text),
        quotation=source_text,
        conn=conn,
    )
    return rev, assertion


async def _seed_v2_memory_with_build(
    conn: asyncpg.Connection,
    *,
    workspace_id: uuid.UUID,
    user_id: uuid.UUID,
    title: str,
    summary: str,
    extracted_text: str,
    source_revisions: list[tuple[uuid.UUID, str]],
    assertion_ids: list[uuid.UUID],
    upload_source_id: uuid.UUID | None = None,
) -> dict[str, Any]:
    evidence_repo = KnowledgeEvidenceRepository()
    memory_repo = MemoryRepository()

    published = await memory_repo.publish_item_version(
        workspace_id=workspace_id,
        user_id=user_id,
        title=title,
        summary=summary,
        extracted_text=extracted_text,
        topics=["V2"],
        entities=["WikiMe"],
        claims=[summary],
        chunks=[
            {
                "chunk_index": 0,
                "upload_source_id": upload_source_id,
                "source_filename": "source.md" if upload_source_id else None,
                "section_heading": title,
                "chunk_text": extracted_text,
                "token_count": max(1, len(extracted_text.split())),
            }
        ],
        conn=conn,
    )
    item_id = published["item"]["id"]
    version_id = published["version"]["id"]

    await evidence_repo.record_memory_version_sources(
        item_version_id=version_id,
        workspace_id=workspace_id,
        user_id=user_id,
        sources=[
            {"source_revision_id": rev_id, "source_role": role}
            for rev_id, role in source_revisions
        ],
        conn=conn,
    )
    if assertion_ids:
        await evidence_repo.record_memory_version_assertions(
            item_version_id=version_id,
            workspace_id=workspace_id,
            user_id=user_id,
            assertions=[{"assertion_id": aid, "inclusion_status": "INCLUDED"} for aid in assertion_ids],
            conn=conn,
        )

    build = await evidence_repo.create_index_build(
        item_id=item_id,
        item_version_id=version_id,
        workspace_id=workspace_id,
        user_id=user_id,
        manifest_fingerprint=compute_exact_source_sha256(
            json.dumps({"item_id": str(item_id), "title": title}, sort_keys=True)
        ),
        manifest_json={"item_id": str(item_id)},
        expected_summary_count=1,
        expected_chunk_count=1,
        expected_identifier_count=0,
        conn=conn,
    )
    await evidence_repo.transition_build_state(
        build_id=build["id"],
        workspace_id=workspace_id,
        user_id=user_id,
        to_state="BUILDING",
        conn=conn,
    )
    await evidence_repo.insert_build_chunks(
        build_id=build["id"],
        workspace_id=workspace_id,
        user_id=user_id,
        chunks=[
            {
                "source_revision_id": source_revisions[0][0],
                "chunk_index": 0,
                "exact_text": extracted_text,
                "contextual_prefix": title,
                "retrieval_text": f"{title}\n{extracted_text}",
                "exact_token_count": max(1, len(extracted_text.split())),
                "retrieval_token_count": max(1, len(extracted_text.split())) + 1,
                "source_spans": [],
            }
        ],
        conn=conn,
    )
    await evidence_repo.transition_build_state(
        build_id=build["id"],
        workspace_id=workspace_id,
        user_id=user_id,
        to_state="VALIDATED",
        conn=conn,
    )
    activated = await evidence_repo.activate_build(
        build_id=build["id"],
        workspace_id=workspace_id,
        user_id=user_id,
        conn=conn,
    )
    return {
        "item_id": item_id,
        "version_id": version_id,
        "build_id": activated["id"],
    }


@pytest.mark.asyncio
async def test_delete_source_revision_confirmation_and_tenant_isolation(
    client: AsyncClient,
    db_pool: asyncpg.Pool,
    seeded_user: dict[str, Any],
    knowledge_harness: KnowledgeTestHarness,
) -> None:
    headers = _auth_headers(knowledge_harness, seeded_user)
    other = await create_user_with_workspace(db_pool, email="other-src-del@wikime.dev")
    other_headers = _auth_headers(knowledge_harness, other)

    async with db_pool.acquire() as conn:
        rev, assertion = await _seed_source_revision_with_assertion(
            conn,
            workspace_id=seeded_user["workspace_id"],
            user_id=seeded_user["user_id"],
            ingest_id=None,
            source_text="PostgreSQL advisory locks serialize writes per workspace.",
            assertion_text="Advisory locks serialize writes per workspace.",
        )
        mem1 = await _seed_v2_memory_with_build(
            conn,
            workspace_id=seeded_user["workspace_id"],
            user_id=seeded_user["user_id"],
            title="Locking Overview",
            summary="Advisory locks serialize writes.",
            extracted_text="PostgreSQL advisory locks serialize writes per workspace.",
            source_revisions=[(rev["id"], "primary")],
            assertion_ids=[assertion["id"]],
        )
        mem2 = await _seed_v2_memory_with_build(
            conn,
            workspace_id=seeded_user["workspace_id"],
            user_id=seeded_user["user_id"],
            title="Concurrency Merged Note",
            summary="Merged locking note.",
            extracted_text="PostgreSQL advisory locks serialize writes per workspace.",
            source_revisions=[(rev["id"], "merged")],
            assertion_ids=[assertion["id"]],
        )

    # Without ?confirm=true -> 409 listing affected memories
    unconfirmed = await client.delete(f"/api/v1/sources/{rev['id']}", headers=headers)
    assert unconfirmed.status_code == 409
    body = unconfirmed.json()
    assert body["code"] == "SOURCE_DELETE_CONFIRMATION_REQUIRED"
    assert body["source_revision_id"] == str(rev["id"])
    affected_by_item = {m["item_id"]: m for m in body["affected_memories"]}
    assert str(mem1["item_id"]) in affected_by_item
    assert str(mem2["item_id"]) in affected_by_item
    assert affected_by_item[str(mem1["item_id"])]["source_role"] == "primary"
    assert affected_by_item[str(mem1["item_id"])]["is_current_version"] is True
    assert affected_by_item[str(mem2["item_id"])]["source_role"] == "merged"

    # Cross-tenant delete returns 404 and leaves source intact
    cross_unconfirmed = await client.delete(
        f"/api/v1/sources/{rev['id']}",
        headers=other_headers,
    )
    assert cross_unconfirmed.status_code == 404
    assert cross_unconfirmed.json()["code"] == "SOURCE_NOT_FOUND"

    cross_confirmed = await client.delete(
        f"/api/v1/sources/{rev['id']}?confirm=true",
        headers=other_headers,
    )
    assert cross_confirmed.status_code == 404

    async with db_pool.acquire() as conn:
        deleted_at = await conn.fetchval(
            "SELECT deleted_at FROM knowledge_source_revisions WHERE id = $1;",
            rev["id"],
        )
        assert deleted_at is None


@pytest.mark.asyncio
async def test_delete_source_revision_confirmed_revokes_access_and_enqueues_cleanup(
    client: AsyncClient,
    db_pool: asyncpg.Pool,
    seeded_user: dict[str, Any],
    knowledge_harness: KnowledgeTestHarness,
) -> None:
    headers = _auth_headers(knowledge_harness, seeded_user)
    build_vector_calls = _attach_build_vector_spy(knowledge_harness)

    # Create upload_source + file via ingest endpoint
    up_resp = await client.post(
        "/api/v1/ingest",
        headers=headers,
        files=[("files", ("secrets.md", b"# Secrets\nVault holds production keys.", "text/markdown"))],
    )
    assert up_resp.status_code == 202
    ingest_id = uuid.UUID(up_resp.json()["ingest_id"])

    async with db_pool.acquire() as conn:
        draft = await IngestRepository().get_draft(
            ingest_id=ingest_id,
            workspace_id=seeded_user["workspace_id"],
            user_id=seeded_user["user_id"],
            conn=conn,
        )
        assert draft is not None
        upload_source_id = draft["sources"][0]["id"]

        rev, assertion = await _seed_source_revision_with_assertion(
            conn,
            workspace_id=seeded_user["workspace_id"],
            user_id=seeded_user["user_id"],
            ingest_id=ingest_id,
            source_text="# Secrets\nVault holds production keys.",
            assertion_text="Vault holds production keys.",
        )
        await conn.execute(
            """
            UPDATE ingest_drafts
            SET source_revision_id = $2,
                analyzed_source_revision_id = $2,
                status = 'INDEXED'
            WHERE id = $1;
            """,
            ingest_id,
            rev["id"],
        )

        mem = await _seed_v2_memory_with_build(
            conn,
            workspace_id=seeded_user["workspace_id"],
            user_id=seeded_user["user_id"],
            title="Vault Secrets",
            summary="Vault holds production keys.",
            extracted_text="# Secrets\nVault holds production keys.",
            source_revisions=[(rev["id"], "primary")],
            assertion_ids=[assertion["id"]],
            upload_source_id=upload_source_id,
        )
        await conn.execute(
            "UPDATE upload_sources SET item_id = $2, item_version_id = $3 WHERE id = $1;",
            upload_source_id,
            mem["item_id"],
            mem["version_id"],
        )
        await conn.execute(
            "UPDATE ingest_drafts SET item_id = $2, item_version_id = $3 WHERE id = $1;",
            ingest_id,
            mem["item_id"],
            mem["version_id"],
        )
        rev_before = await conn.fetchval(
            "SELECT knowledge_revision FROM workspaces WHERE id = $1;",
            seeded_user["workspace_id"],
        )

    del_resp = await client.delete(
        f"/api/v1/sources/{rev['id']}?confirm=true",
        headers=headers,
    )
    assert del_resp.status_code == 200
    payload = del_resp.json()
    assert payload["source_revision_id"] == str(rev["id"])
    assert payload["status"] == "DELETED"
    assert str(mem["build_id"]) in payload["invalidated_build_ids"]
    assert payload["cleanup_job_id"] is not None
    assert len(payload["affected_memories"]) == 1
    assert payload["affected_memories"][0]["item_id"] == str(mem["item_id"])

    # Verify Qdrant source + build purge calls
    assert any(c["source_revision_id"] == str(rev["id"]) for c in build_vector_calls)
    assert any(c["build_id"] == str(mem["build_id"]) for c in build_vector_calls)

    # Verify PG canonical state, revision bump, cleanup job, and audit event
    async with db_pool.acquire() as conn:
        rev_after = await conn.fetchval(
            "SELECT knowledge_revision FROM workspaces WHERE id = $1;",
            seeded_user["workspace_id"],
        )
        assert int(rev_after) > int(rev_before)

        src_deleted = await conn.fetchval(
            "SELECT deleted_at FROM knowledge_source_revisions WHERE id = $1;",
            rev["id"],
        )
        assert src_deleted is not None

        assertion_deleted = await conn.fetchval(
            "SELECT deleted_at FROM knowledge_assertions WHERE id = $1;",
            assertion["id"],
        )
        assert assertion_deleted is not None

        job_row = await conn.fetchrow(
            "SELECT * FROM knowledge_jobs WHERE id = $1;",
            uuid.UUID(payload["cleanup_job_id"]),
        )
        assert job_row is not None
        assert job_row["job_type"] == "REBUILD_VECTORS"
        assert job_row["max_attempts"] == 3

        audit_count = await conn.fetchval(
            """
            SELECT COUNT(*) FROM audit_logs
            WHERE action = 'source_revision.deleted'
              AND resource_id = $1;
            """,
            str(rev["id"]),
        )
        assert int(audit_count or 0) == 1

    # Source previews & memory access are immediately revoked
    mem_get = await client.get(f"/api/v1/memories/{mem['item_id']}", headers=headers)
    assert mem_get.status_code == 404

    dl_get = await client.get(
        f"/api/v1/memories/{mem['item_id']}/sources/{upload_source_id}",
        headers=headers,
    )
    assert dl_get.status_code == 404

    draft_get = await client.get(f"/api/v1/ingest/{ingest_id}", headers=headers)
    assert draft_get.status_code == 200
    assert draft_get.json()["extracted_text_preview"] is None
    assert draft_get.json()["assertion_previews"] == []

    assertions_get = await client.get(f"/api/v1/ingest/{ingest_id}/assertions", headers=headers)
    assert assertions_get.status_code == 200
    assert assertions_get.json()["items"] == []
    assert assertions_get.json()["total"] == 0

    # Idempotent repeat delete returns 404
    repeat = await client.delete(
        f"/api/v1/sources/{rev['id']}?confirm=true",
        headers=headers,
    )
    assert repeat.status_code == 404


@pytest.mark.asyncio
async def test_delete_source_revision_survives_qdrant_error(
    client: AsyncClient,
    db_pool: asyncpg.Pool,
    seeded_user: dict[str, Any],
    knowledge_harness: KnowledgeTestHarness,
) -> None:
    headers = _auth_headers(knowledge_harness, seeded_user)
    _attach_build_vector_spy(knowledge_harness, fail_with=RuntimeError("Qdrant unavailable"))

    async with db_pool.acquire() as conn:
        rev, assertion = await _seed_source_revision_with_assertion(
            conn,
            workspace_id=seeded_user["workspace_id"],
            user_id=seeded_user["user_id"],
            ingest_id=None,
            source_text="Qdrant fallback resilience test source.",
            assertion_text="Fallback cleanup job guarantees eventual consistency.",
        )
        await _seed_v2_memory_with_build(
            conn,
            workspace_id=seeded_user["workspace_id"],
            user_id=seeded_user["user_id"],
            title="Fallback Test",
            summary="Fallback cleanup job.",
            extracted_text="Qdrant fallback resilience test source.",
            source_revisions=[(rev["id"], "primary")],
            assertion_ids=[assertion["id"]],
        )

    resp = await client.delete(
        f"/api/v1/sources/{rev['id']}?confirm=true",
        headers=headers,
    )
    assert resp.status_code == 200
    assert resp.json()["cleanup_job_id"] is not None


@pytest.mark.asyncio
async def test_merged_memory_deletion_retains_shared_source_until_unreferenced(
    client: AsyncClient,
    db_pool: asyncpg.Pool,
    seeded_user: dict[str, Any],
    knowledge_harness: KnowledgeTestHarness,
) -> None:
    headers = _auth_headers(knowledge_harness, seeded_user)

    async with db_pool.acquire() as conn:
        shared_rev, shared_assertion = await _seed_source_revision_with_assertion(
            conn,
            workspace_id=seeded_user["workspace_id"],
            user_id=seeded_user["user_id"],
            ingest_id=None,
            source_text="Shared Neon deployment runbook for alpha-home-01.",
            assertion_text="Shared Neon deployment runbook runs on alpha-home-01.",
        )
        mem_a = await _seed_v2_memory_with_build(
            conn,
            workspace_id=seeded_user["workspace_id"],
            user_id=seeded_user["user_id"],
            title="Memory Alpha Deployment",
            summary="Deployment note A referencing shared runbook.",
            extracted_text="Shared Neon deployment runbook for alpha-home-01.",
            source_revisions=[(shared_rev["id"], "primary")],
            assertion_ids=[shared_assertion["id"]],
        )
        mem_b = await _seed_v2_memory_with_build(
            conn,
            workspace_id=seeded_user["workspace_id"],
            user_id=seeded_user["user_id"],
            title="Memory Beta Runbook",
            summary="Deployment note B merged with shared runbook.",
            extracted_text="Shared Neon deployment runbook for alpha-home-01.",
            source_revisions=[(shared_rev["id"], "merged")],
            assertion_ids=[shared_assertion["id"]],
        )
        rev_0 = await conn.fetchval(
            "SELECT knowledge_revision FROM workspaces WHERE id = $1;",
            seeded_user["workspace_id"],
        )

    # 1. Delete Memory A -> shared source MUST remain active because Memory B still references it
    del_a = await client.delete(f"/api/v1/memories/{mem_a['item_id']}", headers=headers)
    assert del_a.status_code == 200
    assert del_a.json()["status"] == "DELETED"

    async with db_pool.acquire() as conn:
        rev_1 = await conn.fetchval(
            "SELECT knowledge_revision FROM workspaces WHERE id = $1;",
            seeded_user["workspace_id"],
        )
        assert int(rev_1) > int(rev_0)

        shared_deleted_after_a = await conn.fetchval(
            "SELECT deleted_at FROM knowledge_source_revisions WHERE id = $1;",
            shared_rev["id"],
        )
        assert shared_deleted_after_a is None

    # Memory B stays accessible and searchable
    get_b = await client.get(f"/api/v1/memories/{mem_b['item_id']}", headers=headers)
    assert get_b.status_code == 200
    assert get_b.json()["title"] == "Memory Beta Runbook"

    search_b = await client.get("/api/v1/search?q=Memory%20Beta&category=memories", headers=headers)
    assert search_b.status_code == 200
    assert any(r["item_id"] == str(mem_b["item_id"]) for r in search_b.json()["results"])

    # 2. Delete Memory B with Qdrant failure -> shared source is now pruned & REBUILD_VECTORS job queued
    async def _fail_delete_item(**kwargs: Any) -> None:
        raise RuntimeError("Qdrant delete_item_vectors failed")

    knowledge_harness.qdrant_store.delete_item_vectors = _fail_delete_item  # type: ignore[method-assign]

    del_b = await client.delete(f"/api/v1/memories/{mem_b['item_id']}", headers=headers)
    assert del_b.status_code == 200
    assert del_b.json()["status"] == "DELETED"

    async with db_pool.acquire() as conn:
        shared_deleted_after_b = await conn.fetchval(
            "SELECT deleted_at FROM knowledge_source_revisions WHERE id = $1;",
            shared_rev["id"],
        )
        assert shared_deleted_after_b is not None

        rebuild_jobs = await conn.fetch(
            """
            SELECT * FROM knowledge_jobs
            WHERE workspace_id = $1
              AND user_id = $2
              AND job_type = 'REBUILD_VECTORS'
            ORDER BY created_at DESC;
            """,
            seeded_user["workspace_id"],
            seeded_user["user_id"],
        )
        assert any(
            str(mem_b["item_id"]) in str(j["payload"]) and "MEMORY_DELETED" in str(j["payload"])
            for j in rebuild_jobs
        )


@pytest.mark.asyncio
async def test_historical_conversation_citation_recheck_and_delete(
    client: AsyncClient,
    db_pool: asyncpg.Pool,
    seeded_user: dict[str, Any],
    knowledge_harness: KnowledgeTestHarness,
) -> None:
    headers = _auth_headers(knowledge_harness, seeded_user)
    other = await create_user_with_workspace(db_pool, email="other-cit@wikime.dev")

    async with db_pool.acquire() as conn:
        rev_deleted_mem, assert_deleted_mem = await _seed_source_revision_with_assertion(
            conn,
            workspace_id=seeded_user["workspace_id"],
            user_id=seeded_user["user_id"],
            ingest_id=None,
            source_text="Deleted memory source text.",
            assertion_text="Deleted memory assertion.",
        )
        mem_deleted = await _seed_v2_memory_with_build(
            conn,
            workspace_id=seeded_user["workspace_id"],
            user_id=seeded_user["user_id"],
            title="Ephemeral Memory",
            summary="Will be deleted via memory delete.",
            extracted_text="Deleted memory source text.",
            source_revisions=[(rev_deleted_mem["id"], "primary")],
            assertion_ids=[assert_deleted_mem["id"]],
        )

        rev_deleted_src, assert_deleted_src = await _seed_source_revision_with_assertion(
            conn,
            workspace_id=seeded_user["workspace_id"],
            user_id=seeded_user["user_id"],
            ingest_id=None,
            source_text="Explicitly revoked source revision text.",
            assertion_text="Revoked source assertion.",
        )
        mem_src_deleted = await _seed_v2_memory_with_build(
            conn,
            workspace_id=seeded_user["workspace_id"],
            user_id=seeded_user["user_id"],
            title="Source-Revoked Memory",
            summary="Will lose its source revision.",
            extracted_text="Explicitly revoked source revision text.",
            source_revisions=[(rev_deleted_src["id"], "primary")],
            assertion_ids=[assert_deleted_src["id"]],
        )

        rev_active, assert_active = await _seed_source_revision_with_assertion(
            conn,
            workspace_id=seeded_user["workspace_id"],
            user_id=seeded_user["user_id"],
            ingest_id=None,
            source_text="Active retained memory source text.",
            assertion_text="Active retained assertion.",
        )
        mem_active = await _seed_v2_memory_with_build(
            conn,
            workspace_id=seeded_user["workspace_id"],
            user_id=seeded_user["user_id"],
            title="Retained Memory",
            summary="Remains active.",
            extracted_text="Active retained memory source text.",
            source_revisions=[(rev_active["id"], "primary")],
            assertion_ids=[assert_active["id"]],
        )

        other_rev, other_assert = await _seed_source_revision_with_assertion(
            conn,
            workspace_id=other["workspace_id"],
            user_id=other["user_id"],
            ingest_id=None,
            source_text="Cross-tenant confidential source.",
            assertion_text="Cross-tenant assertion.",
        )
        mem_other = await _seed_v2_memory_with_build(
            conn,
            workspace_id=other["workspace_id"],
            user_id=other["user_id"],
            title="Foreign Workspace Memory",
            summary="Belongs to another tenant.",
            extracted_text="Cross-tenant confidential source.",
            source_revisions=[(other_rev["id"], "primary")],
            assertion_ids=[other_assert["id"]],
        )

        conv_repo = ConversationRepository()
        conv = await conv_repo.create_conversation(
            workspace_id=seeded_user["workspace_id"],
            user_id=seeded_user["user_id"],
            title="Historical Citation Check",
            conn=conn,
        )
        await conv_repo.append_message(
            conversation_id=conv["id"],
            workspace_id=seeded_user["workspace_id"],
            user_id=seeded_user["user_id"],
            role="user",
            content="Summarize what we stored.",
            status="completed",
            conn=conn,
        )
        await conv_repo.append_message(
            conversation_id=conv["id"],
            workspace_id=seeded_user["workspace_id"],
            user_id=seeded_user["user_id"],
            role="assistant",
            content="Previously saved answer remains readable.",
            status="completed",
            citations=[
                {
                    "item_id": str(mem_deleted["item_id"]),
                    "source_revision_id": str(rev_deleted_mem["id"]),
                    "chunk_index": 0,
                    "title": "Ephemeral Memory",
                    "filename": "ephemeral.md",
                    "snippet": "Deleted memory source text.",
                    "quotation": "Deleted memory source text.",
                    "excerpt": "Deleted memory source text.",
                },
                {
                    "item_id": str(mem_src_deleted["item_id"]),
                    "source_revision_id": str(rev_deleted_src["id"]),
                    "chunk_index": 1,
                    "title": "Source-Revoked Memory",
                    "filename": "revoked.md",
                    "snippet": "Explicitly revoked source revision text.",
                    "text": "Explicitly revoked source revision text.",
                },
                {
                    "item_id": str(mem_other["item_id"]),
                    "source_revision_id": str(other_rev["id"]),
                    "chunk_index": 2,
                    "title": "Foreign Workspace Memory",
                    "extracted_text": "Cross-tenant confidential source.",
                    "snippet": "Cross-tenant confidential source.",
                },
                {
                    "item_id": str(mem_active["item_id"]),
                    "source_revision_id": str(rev_active["id"]),
                    "chunk_index": 3,
                    "title": "Retained Memory",
                    "filename": "retained.md",
                    "snippet": "Active retained memory source text.",
                },
            ],
            conn=conn,
        )

    # Delete mem_deleted and revoke rev_deleted_src
    del_mem = await client.delete(f"/api/v1/memories/{mem_deleted['item_id']}", headers=headers)
    assert del_mem.status_code == 200

    del_src = await client.delete(
        f"/api/v1/sources/{rev_deleted_src['id']}?confirm=true",
        headers=headers,
    )
    assert del_src.status_code == 200

    # Fetch conversation: saved assistant text survives, inaccessible citations are redacted
    conv_resp = await client.get(f"/api/v1/conversations/{conv['id']}", headers=headers)
    assert conv_resp.status_code == 200
    detail = conv_resp.json()
    assert detail["messages"][1]["content"] == "Previously saved answer remains readable."

    cits = detail["messages"][1]["citations"]
    assert len(cits) == 4

    for idx in (0, 1, 2):
        assert cits[idx]["source_unavailable"] is True
        assert cits[idx]["reason"] == "Source removed or inaccessible"
        assert cits[idx]["chunk_index"] == idx
        for forbidden_key in (
            "snippet",
            "quotation",
            "excerpt",
            "text",
            "extracted_text",
            "filename",
            "title",
        ):
            assert forbidden_key not in cits[idx]

    # Active citation retains full preview
    assert cits[3]["item_id"] == str(mem_active["item_id"])
    assert cits[3]["title"] == "Retained Memory"
    assert cits[3]["snippet"] == "Active retained memory source text."
    assert "source_unavailable" not in cits[3]

    # Conversation deletion semantics remain intact
    del_conv = await client.delete(f"/api/v1/conversations/{conv['id']}", headers=headers)
    assert del_conv.status_code == 200
    assert del_conv.json()["status"] == "DELETED"

    after_del = await client.get(f"/api/v1/conversations/{conv['id']}", headers=headers)
    assert after_del.status_code == 404
