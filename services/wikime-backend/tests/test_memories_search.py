"""Integration tests for V1_030 memories CRUD, source downloads, search, and tenant isolation."""

from __future__ import annotations

import uuid
from typing import Any

import asyncpg
import pytest
from httpx import AsyncClient
from wikime_db.repositories import (
    ConversationRepository,
    IngestRepository,
    MemoryRepository,
)

from tests.conftest import KnowledgeTestHarness, create_user_with_workspace


@pytest.mark.asyncio
async def test_memories_crud_source_download_and_delete(
    client: AsyncClient,
    db_pool: asyncpg.Pool,
    seeded_user: dict[str, Any],
    knowledge_harness: KnowledgeTestHarness,
) -> None:
    token = knowledge_harness.issue_token(
        user_id=seeded_user["user_id"],
        email=seeded_user["email"],
        org_id=seeded_user["org_id"],
        workspace_id=seeded_user["workspace_id"],
    )
    headers = {"Authorization": f"Bearer {token}"}

    # Stage an upload via POST /api/v1/ingest so upload_sources + file exist on disk
    up_resp = await client.post(
        "/api/v1/ingest",
        headers=headers,
        files=[("files", ("architecture.md", b"# Architecture\nPostgreSQL + Qdrant", "text/markdown"))],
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
        source_id = draft["sources"][0]["id"]
        storage_key = draft["sources"][0]["storage_key"]

        published = await MemoryRepository().publish_item_version(
            workspace_id=seeded_user["workspace_id"],
            user_id=seeded_user["user_id"],
            title="Architecture Overview",
            summary="Uses PostgreSQL FTS and Qdrant 2048-dim vectors.",
            extracted_text="PostgreSQL FTS and Qdrant 2048-dim vectors.",
            topics=["Architecture"],
            entities=["PostgreSQL", "Qdrant"],
            claims=["Uses 2048-dim vectors."],
            chunks=[
                {
                    "chunk_index": 0,
                    "upload_source_id": source_id,
                    "source_filename": "architecture.md",
                    "section_heading": "Architecture",
                    "chunk_text": "PostgreSQL FTS and Qdrant 2048-dim vectors.",
                    "token_count": 8,
                }
            ],
            conn=conn,
        )
        item_id = published["item"]["id"]
        await conn.execute(
            "UPDATE upload_sources SET item_id = $2, item_version_id = $3 WHERE id = $1;",
            source_id,
            item_id,
            published["version"]["id"],
        )

    # 1. List memories
    list_resp = await client.get("/api/v1/memories", headers=headers)
    assert list_resp.status_code == 200
    assert list_resp.json()["total"] == 1
    assert list_resp.json()["items"][0]["item_id"] == str(item_id)
    assert list_resp.json()["items"][0]["chunks_count"] == 1
    assert list_resp.json()["items"][0]["source_count"] == 1

    # 2. Get memory detail
    detail_resp = await client.get(f"/api/v1/memories/{item_id}", headers=headers)
    assert detail_resp.status_code == 200
    detail = detail_resp.json()
    assert detail["title"] == "Architecture Overview"
    assert detail["version_number"] == 1
    assert detail["claims"] == ["Uses 2048-dim vectors."]
    assert len(detail["sources"]) == 1

    # 3. Authenticated source download with security headers
    dl_resp = await client.get(
        f"/api/v1/memories/{item_id}/sources/{source_id}",
        headers=headers,
    )
    assert dl_resp.status_code == 200
    assert dl_resp.content == b"# Architecture\nPostgreSQL + Qdrant"
    assert "attachment" in dl_resp.headers.get("content-disposition", "")
    assert "architecture.md" in dl_resp.headers.get("content-disposition", "")
    assert dl_resp.headers.get("x-content-type-options") == "nosniff"

    # Cross-user source download returns 404
    other = await create_user_with_workspace(db_pool, email="other-dl@wikime.dev")
    other_token = knowledge_harness.issue_token(
        user_id=other["user_id"],
        email=other["email"],
        org_id=other["org_id"],
        workspace_id=other["workspace_id"],
    )
    other_dl = await client.get(
        f"/api/v1/memories/{item_id}/sources/{source_id}",
        headers={"Authorization": f"Bearer {other_token}"},
    )
    assert other_dl.status_code == 404

    # 4. Delete memory -> soft-deletes in PG, purges Qdrant, deletes file, writes audit log
    del_resp = await client.delete(f"/api/v1/memories/{item_id}", headers=headers)
    assert del_resp.status_code == 200
    assert del_resp.json()["status"] == "DELETED"
    assert len(knowledge_harness.qdrant_store.deleted_items) == 1
    assert knowledge_harness.qdrant_store.deleted_items[0]["item_id"] == str(item_id)
    assert not (knowledge_harness.upload_root / storage_key).exists()

    assert (await client.get(f"/api/v1/memories/{item_id}", headers=headers)).status_code == 404
    assert (await client.get("/api/v1/memories", headers=headers)).json()["total"] == 0


@pytest.mark.asyncio
async def test_search_combines_fts_semantic_and_chats_and_excludes_deleted_superseded(
    client: AsyncClient,
    db_pool: asyncpg.Pool,
    seeded_user: dict[str, Any],
    knowledge_harness: KnowledgeTestHarness,
) -> None:
    token = knowledge_harness.issue_token(
        user_id=seeded_user["user_id"],
        email=seeded_user["email"],
        org_id=seeded_user["org_id"],
        workspace_id=seeded_user["workspace_id"],
    )
    headers = {"Authorization": f"Bearer {token}"}

    other = await create_user_with_workspace(db_pool, email="isolated-search@wikime.dev")
    other_token = knowledge_harness.issue_token(
        user_id=other["user_id"],
        email=other["email"],
        org_id=other["org_id"],
        workspace_id=other["workspace_id"],
    )

    async with db_pool.acquire() as conn:
        mem_repo = MemoryRepository()
        conv_repo = ConversationRepository()

        active = await mem_repo.publish_item_version(
            workspace_id=seeded_user["workspace_id"],
            user_id=seeded_user["user_id"],
            title="Kubernetes Runbook",
            summary="Podman and Kubernetes deployment guide",
            extracted_text="Deploy containers safely using rootless Podman.",
            chunks=[
                {
                    "chunk_index": 0,
                    "section_heading": "Deployment",
                    "chunk_text": "Deploy containers safely using rootless Podman.",
                    "token_count": 7,
                }
            ],
            conn=conn,
        )
        superseded = await mem_repo.publish_item_version(
            workspace_id=seeded_user["workspace_id"],
            user_id=seeded_user["user_id"],
            title="Old Podman Guide",
            summary="Superseded guide",
            extracted_text="Superseded rootless Podman instructions.",
            chunks=[
                {
                    "chunk_index": 0,
                    "chunk_text": "Superseded rootless Podman instructions.",
                    "token_count": 5,
                }
            ],
            conn=conn,
        )
        await mem_repo.mark_item_superseded(
            item_id=superseded["item"]["id"],
            workspace_id=seeded_user["workspace_id"],
            user_id=seeded_user["user_id"],
            conn=conn,
        )
        deleted = await mem_repo.publish_item_version(
            workspace_id=seeded_user["workspace_id"],
            user_id=seeded_user["user_id"],
            title="Deleted Podman Guide",
            summary="Deleted guide",
            extracted_text="Deleted rootless Podman instructions.",
            chunks=[
                {
                    "chunk_index": 0,
                    "chunk_text": "Deleted rootless Podman instructions.",
                    "token_count": 5,
                }
            ],
            conn=conn,
        )
        await mem_repo.soft_delete_memory(
            item_id=deleted["item"]["id"],
            workspace_id=seeded_user["workspace_id"],
            user_id=seeded_user["user_id"],
            conn=conn,
        )

        # Other user's memory with same keyword must never appear
        other_mem = await mem_repo.publish_item_version(
            workspace_id=other["workspace_id"],
            user_id=other["user_id"],
            title="Other User Podman Secret",
            summary="Private Podman notes",
            extracted_text="Private Podman secrets.",
            chunks=[{"chunk_index": 0, "chunk_text": "Private Podman secrets.", "token_count": 4}],
            conn=conn,
        )

        conv = await conv_repo.create_conversation(
            workspace_id=seeded_user["workspace_id"],
            user_id=seeded_user["user_id"],
            title="Podman Chat",
            conn=conn,
        )
        await conv_repo.append_message(
            conversation_id=conv["id"],
            workspace_id=seeded_user["workspace_id"],
            user_id=seeded_user["user_id"],
            role="user",
            content="How do we configure rootless Podman?",
            conn=conn,
        )

    # Inject a polluted semantic hit for the deleted/other-user version; PG verification must reject it!
    knowledge_harness.ai_client.semantic_hits = [
        {
            "item_id": str(other_mem["item"]["id"]),
            "item_version_id": str(other_mem["version"]["id"]),
            "score": 0.99,
            "snippet": "Should be blocked by PG verification",
        },
        {
            "item_id": str(superseded["item"]["id"]),
            "item_version_id": str(superseded["version"]["id"]),
            "score": 0.95,
            "snippet": "Superseded should also be blocked",
        },
    ]

    resp_all = await client.get("/api/v1/search?q=Podman&category=all", headers=headers)
    assert resp_all.status_code == 200
    results = resp_all.json()["results"]
    returned_item_ids = {r["item_id"] for r in results if r["category"] == "memories"}
    assert returned_item_ids == {str(active["item"]["id"])}
    returned_conv_ids = {r["conversation_id"] for r in results if r["category"] == "chats"}
    assert returned_conv_ids == {str(conv["id"])}

    # Even if semantic search returns Alice's active item, Bob's PG verification must drop it
    knowledge_harness.ai_client.semantic_hits = [
        {
            "item_id": str(active["item"]["id"]),
            "item_version_id": str(active["version"]["id"]),
            "score": 0.99,
            "snippet": "Alice's Kubernetes Runbook",
        }
    ]
    resp_other = await client.get(
        "/api/v1/search?q=Kubernetes&category=memories",
        headers={"Authorization": f"Bearer {other_token}"},
    )
    assert resp_other.status_code == 200
    assert resp_other.json()["results"] == []
