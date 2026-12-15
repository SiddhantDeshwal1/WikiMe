"""Integration tests for PUT /api/v1/memories/{item_id}/tags (V1_044 A1)."""

from __future__ import annotations

import uuid
from typing import Any

import asyncpg
import pytest
from app.auth.deps import AuthContext, get_auth_context
from app.main import app
from httpx import AsyncClient
from wikime_db.repositories import MemoryRepository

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


async def _seed_memory(
    db_pool: asyncpg.Pool,
    *,
    user: dict[str, Any],
    title: str = "Tagged Memory",
) -> uuid.UUID:
    memory_repo = MemoryRepository()
    async with db_pool.acquire() as conn:
        published = await memory_repo.publish_item_version(
            workspace_id=user["workspace_id"],
            user_id=user["user_id"],
            title=title,
            summary="Summary",
            extracted_text="Body text for tag API verification.",
            topics=["V2"],
            entities=["WikiMe"],
            claims=["Body text"],
            chunks=[
                {
                    "chunk_index": 0,
                    "chunk_text": "Body text for tag API verification.",
                    "token_count": 6,
                }
            ],
            conn=conn,
        )
        return published["item"]["id"]


@pytest.mark.asyncio
async def test_put_memory_tags_normalizes_is_idempotent_and_queues_sync_job(
    client: AsyncClient,
    db_pool: asyncpg.Pool,
    knowledge_harness: KnowledgeTestHarness,
) -> None:
    user = await create_user_with_workspace(
        db_pool,
        email="tags-owner@wikime.dev",
        display_name="Tags Owner",
    )
    item_id = await _seed_memory(db_pool, user=user)
    headers = _auth_headers(knowledge_harness, user)

    # First edit normalizes, persists revision=1, and creates sync job
    resp_1 = await client.put(
        f"/api/v1/memories/{item_id}/tags",
        json={"tags": ["  Finance\t", "Q4", "finance", "  "]},
        headers=headers,
    )
    assert resp_1.status_code == 200
    assert resp_1.json() == {
        "item_id": str(item_id),
        "tags": ["finance", "q4"],
        "tag_revision": 1,
    }

    async with db_pool.acquire() as conn:
        job_1 = await conn.fetchrow(
            """
            SELECT target_revision, applied_revision, state
            FROM knowledge_vector_sync_jobs
            WHERE item_id = $1;
            """,
            item_id,
        )
        assert job_1 is not None
        assert job_1["target_revision"] == 1
        assert job_1["applied_revision"] == 0
        assert job_1["state"] == "PENDING"

    # Equivalent normalized tag set is a no-op (tag_revision stays 1)
    resp_noop = await client.put(
        f"/api/v1/memories/{item_id}/tags",
        json={"tags": ["Q4", "FINANCE"]},
        headers=headers,
    )
    assert resp_noop.status_code == 200
    assert resp_noop.json() == {
        "item_id": str(item_id),
        "tags": ["finance", "q4"],
        "tag_revision": 1,
    }

    # Replacing tags bumps revision to 2 and raises sync job target_revision
    resp_2 = await client.put(
        f"/api/v1/memories/{item_id}/tags",
        json={"tags": ["security"]},
        headers=headers,
    )
    assert resp_2.status_code == 200
    assert resp_2.json() == {
        "item_id": str(item_id),
        "tags": ["security"],
        "tag_revision": 2,
    }

    async with db_pool.acquire() as conn:
        job_2 = await conn.fetchrow(
            """
            SELECT target_revision, state
            FROM knowledge_vector_sync_jobs
            WHERE item_id = $1;
            """,
            item_id,
        )
        assert job_2 is not None
        assert job_2["target_revision"] == 2
        assert job_2["state"] == "PENDING"


@pytest.mark.asyncio
async def test_put_memory_tags_returns_422_on_invalid_tags(
    client: AsyncClient,
    db_pool: asyncpg.Pool,
    knowledge_harness: KnowledgeTestHarness,
) -> None:
    user = await create_user_with_workspace(
        db_pool,
        email="tags-invalid@wikime.dev",
        display_name="Tags Invalid",
    )
    item_id = await _seed_memory(db_pool, user=user)
    headers = _auth_headers(knowledge_harness, user)

    # Too many distinct tags (> 32)
    resp_many = await client.put(
        f"/api/v1/memories/{item_id}/tags",
        json={"tags": [f"tag-{i}" for i in range(33)]},
        headers=headers,
    )
    assert resp_many.status_code == 422
    assert resp_many.json()["code"] == "INVALID_TAGS"

    # Single tag too long (> 64 chars)
    resp_long = await client.put(
        f"/api/v1/memories/{item_id}/tags",
        json={"tags": ["a" * 65]},
        headers=headers,
    )
    assert resp_long.status_code == 422
    assert resp_long.json()["code"] == "INVALID_TAGS"

    # Control character in tag
    resp_ctrl = await client.put(
        f"/api/v1/memories/{item_id}/tags",
        json={"tags": ["bad\x00tag"]},
        headers=headers,
    )
    assert resp_ctrl.status_code == 422
    assert resp_ctrl.json()["code"] == "INVALID_TAGS"


@pytest.mark.asyncio
async def test_put_memory_tags_returns_404_for_foreign_deleted_or_non_member(
    client: AsyncClient,
    db_pool: asyncpg.Pool,
    knowledge_harness: KnowledgeTestHarness,
) -> None:
    owner = await create_user_with_workspace(
        db_pool,
        email="tags-iso-owner@wikime.dev",
        display_name="Owner",
    )
    stranger = await create_user_with_workspace(
        db_pool,
        email="tags-iso-stranger@wikime.dev",
        display_name="Stranger",
    )
    item_id = await _seed_memory(db_pool, user=owner)

    # Unauthenticated request rejected
    unauth = await client.put(
        f"/api/v1/memories/{item_id}/tags",
        json={"tags": ["ops"]},
    )
    assert unauth.status_code == 401

    # Non-existent item -> 404
    missing_resp = await client.put(
        f"/api/v1/memories/{uuid.uuid4()}/tags",
        json={"tags": ["ops"]},
        headers=_auth_headers(knowledge_harness, owner),
    )
    assert missing_resp.status_code == 404
    assert missing_resp.json()["code"] == "MEMORY_NOT_FOUND"

    # Foreign tenant -> 404
    foreign_resp = await client.put(
        f"/api/v1/memories/{item_id}/tags",
        json={"tags": ["stolen"]},
        headers=_auth_headers(knowledge_harness, stranger),
    )
    assert foreign_resp.status_code == 404
    assert foreign_resp.json()["code"] == "MEMORY_NOT_FOUND"

    # Revoked workspace membership (even with cached AuthContext) -> 404
    async with db_pool.acquire() as conn:
        await conn.execute(
            "DELETE FROM workspace_members WHERE workspace_id = $1 AND user_id = $2;",
            owner["workspace_id"],
            owner["user_id"],
        )
    stale_auth = AuthContext(
        user_id=owner["user_id"],
        email=owner["email"],
        display_name=owner["display_name"],
        workspace_id=owner["workspace_id"],
        org_id=owner["org_id"],
        workspace_name="Personal",
        role="owner",
    )
    app.dependency_overrides[get_auth_context] = lambda: stale_auth
    try:
        non_member_resp = await client.put(
            f"/api/v1/memories/{item_id}/tags",
            json={"tags": ["revoked"]},
        )
        assert non_member_resp.status_code == 404
        assert non_member_resp.json()["code"] == "MEMORY_NOT_FOUND"
    finally:
        app.dependency_overrides.pop(get_auth_context, None)

    # Restore membership and soft-delete item -> 404
    async with db_pool.acquire() as conn:
        await conn.execute(
            "INSERT INTO workspace_members (workspace_id, user_id, role) VALUES ($1, $2, 'owner');",
            owner["workspace_id"],
            owner["user_id"],
        )
        await conn.execute(
            "UPDATE items SET deleted_at = CURRENT_TIMESTAMP WHERE id = $1;",
            item_id,
        )
    deleted_resp = await client.put(
        f"/api/v1/memories/{item_id}/tags",
        json={"tags": ["after-delete"]},
        headers=_auth_headers(knowledge_harness, owner),
    )
    assert deleted_resp.status_code == 404
    assert deleted_resp.json()["code"] == "MEMORY_NOT_FOUND"
