"""Tests for V1_053 multi-source batch ingest, unit repo delegation, and section heading search."""

from __future__ import annotations

import uuid
from typing import Any
from unittest.mock import patch

import asyncpg
import pytest
from app.security import hash_password
from httpx import AsyncClient
from wikime_db.repositories import (
    KnowledgeSectionsRepository,
    KnowledgeUnitsRepository,
    MemoryRepository,
)

from tests.conftest import KnowledgeTestHarness


@pytest.mark.asyncio
async def test_staged_item_version_is_invisible_until_index_activation(
    db_pool: asyncpg.Pool,
    seeded_user: dict[str, Any],
) -> None:
    repo = MemoryRepository()
    identity = {
        "workspace_id": seeded_user["workspace_id"],
        "user_id": seeded_user["user_id"],
    }
    async with db_pool.acquire() as conn, conn.transaction():
        staged = await repo.publish_item_version(
            **identity,
            title="Staged source",
            summary="",
            extracted_text="A source that must wait for vector parity.",
            publish_immediately=False,
            conn=conn,
        )
        item_id = staged["item"]["id"]
        version_id = staged["version"]["id"]
        state = await conn.fetchrow(
            "SELECT lifecycle_status, current_version_id FROM items WHERE id = $1;", item_id
        )
        assert state["lifecycle_status"] == "INDEXING"
        assert state["current_version_id"] is None
        assert await conn.fetchval(
            "SELECT status FROM item_versions WHERE id = $1;", version_id
        ) == "INDEXING"

        await repo.activate_staged_item_version(
            **identity, item_id=item_id, item_version_id=version_id,
            source_kind="file", conn=conn,
        )
        current = await conn.fetchrow(
            "SELECT lifecycle_status, current_version_id FROM items WHERE id = $1;", item_id
        )
        assert current["lifecycle_status"] == "INDEXED"
        assert current["current_version_id"] == version_id

        correction = await repo.publish_item_version(
            **identity, title="Correction", summary="",
            extracted_text="A corrected source pending vector parity.",
            target_item_id=item_id, publish_immediately=False, conn=conn,
        )
        correction_id = correction["version"]["id"]
        assert await conn.fetchval(
            "SELECT current_version_id FROM items WHERE id = $1;", item_id
        ) == version_id
        await repo.fail_staged_item_version(
            **identity, item_id=item_id, item_version_id=correction_id, conn=conn,
        )
        assert await conn.fetchval(
            "SELECT status FROM item_versions WHERE id = $1;", correction_id
        ) == "FAILED"
        assert await conn.fetchval(
            "SELECT current_version_id FROM items WHERE id = $1;", item_id
        ) == version_id


def _auth_headers(harness: KnowledgeTestHarness, user: dict[str, Any]) -> dict[str, str]:
    token = harness.issue_token(
        user_id=user["user_id"],
        email=user["email"],
        org_id=user["org_id"],
        workspace_id=user["workspace_id"],
    )
    return {"Authorization": f"Bearer {token}"}


async def _seed_second_user(db_pool: asyncpg.Pool, *, email: str = "other@wikime.dev") -> dict[str, Any]:
    password_hash = hash_password("AnotherStrongPassword!1")
    async with db_pool.acquire() as conn, conn.transaction():
        org_id = await conn.fetchval(
            "INSERT INTO organizations (name) VALUES ($1) RETURNING id;",
            "Other Org",
        )
        workspace_id = await conn.fetchval(
            "INSERT INTO workspaces (org_id, name) VALUES ($1, $2) RETURNING id;",
            org_id,
            "Other Personal",
        )
        user_id = await conn.fetchval(
            """
            INSERT INTO users (email, display_name, is_active, email_verified_at)
            VALUES ($1, $2, TRUE, NOW())
            RETURNING id;
            """,
            email,
            "Other User",
        )
        await conn.execute(
            "INSERT INTO user_credentials (user_id, password_hash) VALUES ($1, $2);",
            user_id,
            password_hash,
        )
        await conn.execute(
            """
            INSERT INTO workspace_members (workspace_id, user_id, role)
            VALUES ($1, $2, 'owner');
            """,
            workspace_id,
            user_id,
        )
    return {
        "user_id": user_id if isinstance(user_id, uuid.UUID) else uuid.UUID(str(user_id)),
        "email": email,
        "org_id": org_id if isinstance(org_id, uuid.UUID) else uuid.UUID(str(org_id)),
        "workspace_id": (
            workspace_id if isinstance(workspace_id, uuid.UUID) else uuid.UUID(str(workspace_id))
        ),
    }


async def _seed_reindexed_item(
    db_pool: asyncpg.Pool,
    *,
    workspace_id: uuid.UUID,
    user_id: uuid.UUID,
    title: str,
    summary: str,
    extracted_text: str,
    heading_display: str,
    heading_path: list[str],
    section_text: str,
    build_state: str = "ACTIVE",
    set_active_build: bool = True,
    chunk_text: str | None = None,
) -> dict[str, uuid.UUID]:
    async with db_pool.acquire() as conn, conn.transaction():
        mem = await MemoryRepository().publish_item_version(
            workspace_id=workspace_id,
            user_id=user_id,
            title=title,
            summary=summary,
            extracted_text=extracted_text,
            conn=conn,
        )
        item_id: uuid.UUID = mem["item"]["id"]
        ver_id: uuid.UUID = mem["version"]["id"]
        src_rev_id: uuid.UUID = await conn.fetchval(
            """
            INSERT INTO knowledge_source_revisions (
                workspace_id, user_id, source_kind, exact_text, exact_sha256
            )
            VALUES ($1, $2, 'pasted_text', $3, $4)
            RETURNING id;
            """,
            workspace_id,
            user_id,
            extracted_text,
            f"sha256-{uuid.uuid4().hex}",
        )
        build_id: uuid.UUID = await conn.fetchval(
            """
            INSERT INTO knowledge_index_builds (
                workspace_id, user_id, item_id, item_version_id,
                manifest_fingerprint, state
            )
            VALUES ($1, $2, $3, $4, $5, $6)
            RETURNING id;
            """,
            workspace_id,
            user_id,
            item_id,
            ver_id,
            f"fp-{uuid.uuid4().hex}",
            build_state,
        )
        if set_active_build:
            await conn.execute(
                "UPDATE items SET active_knowledge_build_id = $2 WHERE id = $1;",
                item_id,
                build_id,
            )
        await KnowledgeSectionsRepository().insert_build_sections(
            build_id,
            item_id,
            ver_id,
            src_rev_id,
            workspace_id,
            user_id,
            [
                {
                    "section_order": 0,
                    "heading_path": heading_path,
                    "heading_display": heading_display,
                    "char_start": 0,
                    "char_end": max(1, len(section_text)),
                    "line_start": 1,
                    "line_end": max(1, section_text.count("\n") + 1),
                    "exact_text": section_text,
                    "block_count": 1,
                }
            ],
            conn=conn,
        )
        if chunk_text is not None:
            await conn.execute(
                """
                INSERT INTO memory_chunks (
                    item_id, item_version_id, workspace_id, user_id,
                    chunk_index, chunk_text, token_count
                )
                VALUES ($1, $2, $3, $4, 0, $5, 10);
                """,
                item_id,
                ver_id,
                workspace_id,
                user_id,
                chunk_text,
            )
        return {
            "item_id": item_id,
            "version_id": ver_id,
            "source_revision_id": src_rev_id,
            "build_id": build_id,
        }


@pytest.mark.asyncio
async def test_multi_source_batch_creates_separate_drafts_sources_and_jobs(
    client: AsyncClient,
    db_pool: asyncpg.Pool,
    seeded_user: dict[str, Any],
    knowledge_harness: KnowledgeTestHarness,
) -> None:
    headers = _auth_headers(knowledge_harness, seeded_user)
    pasted_body = "Pasted note body about Kyoto train schedule"

    # 1. multi_source_batch=true with 1 pasted note + 2 valid files + 1 disguised %PDF- .txt
    resp = await client.post(
        "/api/v1/ingest",
        headers={**headers, "Idempotency-Key": "batch-idem-1"},
        data={
            "multi_source_batch": "true",
            "text": pasted_body,
            "title": "Trip Notes",
        },
        files=[
            ("files", ("hotel.txt", b"Hotel reservation near Kyoto station", "text/plain")),
            ("files", ("itinerary.md", b"# Day 1\nFushimi Inari morning hike", "text/markdown")),
            ("files", ("disguised.txt", b"%PDF-1.7\nfake binary body", "text/plain")),
        ],
    )
    assert resp.status_code == 202
    body = resp.json()
    assert body["batch_id"] is not None
    assert len(body["items"]) == 3
    assert len(body["rejected_files"]) == 1
    assert body["rejected_files"][0]["filename"] == "disguised.txt"
    assert body["rejected_files"][0]["code"] == "BINARY_CONTENT_IN_TEXT_FILE"
    assert [item["source_kind"] for item in body["items"]] == [
        "pasted_text", "file", "file"
    ]
    assert [item["source_filename"] for item in body["items"]] == [
        None, "hotel.txt", "itinerary.md"
    ]

    batch_id = uuid.UUID(body["batch_id"])
    ingest_ids = [uuid.UUID(item["ingest_id"]) for item in body["items"]]
    job_ids = [uuid.UUID(item["job_id"]) for item in body["items"]]
    assert len(set(ingest_ids)) == 3
    assert len(set(job_ids)) == 3

    async with db_pool.acquire() as conn:
        batch_rows = await conn.fetch(
            "SELECT * FROM ingest_batches WHERE id = $1;",
            batch_id,
        )
        assert len(batch_rows) == 1
        assert batch_rows[0]["source_count"] == 3

        draft_rows = await conn.fetch(
            "SELECT * FROM ingest_drafts WHERE batch_id = $1 ORDER BY created_at ASC, id ASC;",
            batch_id,
        )
        assert len(draft_rows) == 3

        pasted_drafts = [r for r in draft_rows if r["raw_text_input"] is not None]
        file_drafts = [r for r in draft_rows if r["raw_text_input"] is None]
        assert len(pasted_drafts) == 1
        assert pasted_drafts[0]["raw_text_input"] == pasted_body
        assert len(file_drafts) == 2

        source_rows = await conn.fetch(
            "SELECT * FROM upload_sources WHERE ingest_id = ANY($1::uuid[]);",
            ingest_ids,
        )
        assert len(source_rows) == 3
        sources_by_ingest: dict[uuid.UUID, list[asyncpg.Record]] = {}
        for sr in source_rows:
            sources_by_ingest.setdefault(sr["ingest_id"], []).append(sr)
        for iid in ingest_ids:
            assert len(sources_by_ingest[iid]) == 1

        filenames = sorted(
            sr["original_filename"] for sr in source_rows if sr["source_kind"] == "file"
        )
        assert filenames == ["hotel.txt", "itinerary.md"]
        assert sum(1 for sr in source_rows if sr["source_kind"] == "pasted_text") == 1

        job_rows = await conn.fetch(
            "SELECT * FROM knowledge_jobs WHERE ingest_id = ANY($1::uuid[]);",
            ingest_ids,
        )
        assert len(job_rows) == 3
        assert all(jr["job_type"] == "INGEST_SOURCE_INDEX" for jr in job_rows)

    # 2. Idempotency replay returns the same batch without creating duplicate rows
    replay = await client.post(
        "/api/v1/ingest",
        headers={**headers, "Idempotency-Key": "batch-idem-1"},
        data={
            "multi_source_batch": "true",
            "text": pasted_body,
            "title": "Trip Notes",
        },
        files=[
            ("files", ("hotel.txt", b"Hotel reservation near Kyoto station", "text/plain")),
            ("files", ("itinerary.md", b"# Day 1\nFushimi Inari morning hike", "text/markdown")),
            ("files", ("disguised.txt", b"%PDF-1.7\nfake binary body", "text/plain")),
        ],
    )
    assert replay.status_code == 202
    assert replay.json() == body

    json_batch = await client.post(
        "/api/v1/ingest",
        headers=headers,
        json={"multi_source_batch": True, "text": "Independent JSON note"},
    )
    assert json_batch.status_code == 202
    assert len(json_batch.json()["items"]) == 1
    assert json_batch.json()["items"][0]["source_kind"] == "pasted_text"

    # 3. Default legacy POST /api/v1/ingest remains 100% backward compatible
    legacy = await client.post(
        "/api/v1/ingest",
        headers=headers,
        data={"text": "Legacy single note"},
        files=[("files", ("single.txt", b"Single attached file", "text/plain"))],
    )
    assert legacy.status_code == 202
    legacy_body = legacy.json()
    assert "ingest_id" in legacy_body
    assert "job_id" in legacy_body
    assert "items" not in legacy_body
    async with db_pool.acquire() as conn:
        legacy_job_type = await conn.fetchval(
            "SELECT job_type FROM knowledge_jobs WHERE id = $1;",
            uuid.UUID(legacy_body["job_id"]),
        )
        assert legacy_job_type == "PROCESS_UPLOAD"


@pytest.mark.asyncio
async def test_list_and_decide_draft_units_delegate_with_tenant_isolation(
    client: AsyncClient,
    db_pool: asyncpg.Pool,
    seeded_user: dict[str, Any],
    knowledge_harness: KnowledgeTestHarness,
) -> None:
    other_user = await _seed_second_user(db_pool)
    headers_a = _auth_headers(knowledge_harness, seeded_user)
    headers_b = _auth_headers(knowledge_harness, other_user)

    ws_a = seeded_user["workspace_id"]
    uid_a = seeded_user["user_id"]

    async with db_pool.acquire() as conn, conn.transaction():
        mem = await MemoryRepository().publish_item_version(
            workspace_id=ws_a,
            user_id=uid_a,
            title="Units Item",
            summary="Units summary",
            extracted_text="Units raw text",
            conn=conn,
        )
        item_id = mem["item"]["id"]
        ver_id = mem["version"]["id"]
        draft_id: uuid.UUID = await conn.fetchval(
            """
            INSERT INTO ingest_drafts (
                workspace_id, user_id, item_id, status, review_revision, raw_text_input
            )
            VALUES ($1, $2, $3, 'AWAITING_REVIEW', 1, 'Units raw text')
            RETURNING id;
            """,
            ws_a,
            uid_a,
            item_id,
        )
        other_draft_id: uuid.UUID = await conn.fetchval(
            """
            INSERT INTO ingest_drafts (
                workspace_id, user_id, status, review_revision, raw_text_input
            )
            VALUES ($1, $2, 'AWAITING_REVIEW', 1, 'Other draft')
            RETURNING id;
            """,
            ws_a,
            uid_a,
        )
        src_rev_id: uuid.UUID = await conn.fetchval(
            """
            INSERT INTO knowledge_source_revisions (
                workspace_id, user_id, ingest_id, source_kind, exact_text, exact_sha256
            )
            VALUES ($1, $2, $3, 'pasted_text', 'Units raw text', $4)
            RETURNING id;
            """,
            ws_a,
            uid_a,
            draft_id,
            f"sha256-{uuid.uuid4().hex}",
        )
        other_src_rev_id: uuid.UUID = await conn.fetchval(
            """
            INSERT INTO knowledge_source_revisions (
                workspace_id, user_id, ingest_id, source_kind, exact_text, exact_sha256
            )
            VALUES ($1, $2, $3, 'pasted_text', 'Other draft', $4)
            RETURNING id;
            """,
            ws_a,
            uid_a,
            other_draft_id,
            f"sha256-{uuid.uuid4().hex}",
        )
        build_id: uuid.UUID = await conn.fetchval(
            """
            INSERT INTO knowledge_index_builds (
                workspace_id, user_id, item_id, item_version_id,
                manifest_fingerprint, state
            )
            VALUES ($1, $2, $3, $4, $5, 'ACTIVE')
            RETURNING id;
            """,
            ws_a,
            uid_a,
            item_id,
            ver_id,
            f"fp-{uuid.uuid4().hex}",
        )
        await conn.execute(
            "UPDATE ingest_drafts SET source_revision_id = $2 WHERE id = $1;",
            draft_id,
            src_rev_id,
        )
        await conn.execute(
            "UPDATE ingest_drafts SET source_revision_id = $2 WHERE id = $1;",
            other_draft_id,
            other_src_rev_id,
        )
        seeded_units = await KnowledgeUnitsRepository().insert_build_units(
            build_id,
            item_id,
            ver_id,
            src_rev_id,
            ws_a,
            uid_a,
            [
                {
                    "extraction_origin": "bounded_ai",
                    "unit_type": "fact",
                    "subject_scope": "self_personal",
                    "exact_text": "Confirm me",
                    "publication_state": "NEEDS_REVIEW",
                },
                {
                    "extraction_origin": "bounded_ai",
                    "unit_type": "fact",
                    "subject_scope": "self_personal",
                    "exact_text": "Reject me",
                    "publication_state": "NEEDS_REVIEW",
                },
                {
                    "extraction_origin": "bounded_ai",
                    "unit_type": "fact",
                    "subject_scope": "self_personal",
                    "exact_text": "Not personal fact",
                    "publication_state": "NEEDS_REVIEW",
                },
                {
                    "extraction_origin": "bounded_ai",
                    "unit_type": "fact",
                    "subject_scope": "self_personal",
                    "exact_text": "Original wrong fact",
                    "publication_state": "NEEDS_REVIEW",
                },
            ],
            conn=conn,
        )

    u_confirm, u_reject, u_not_personal, u_edit = [u["id"] for u in seeded_units]

    orig_list_for_draft = KnowledgeUnitsRepository.list_units_for_draft
    orig_decide = KnowledgeUnitsRepository.decide_unit_review
    with (
        patch.object(
            KnowledgeUnitsRepository,
            "list_units_for_draft",
            autospec=True,
            side_effect=orig_list_for_draft,
        ) as spy_list,
        patch.object(
            KnowledgeUnitsRepository,
            "decide_unit_review",
            autospec=True,
            side_effect=orig_decide,
        ) as spy_decide,
    ):
        # 1. list_draft_units with publication_state=NEEDS_REVIEW delegates to repo
        r_list = await client.get(
            f"/api/v1/ingest/{draft_id}/units?publication_state=NEEDS_REVIEW",
            headers=headers_a,
        )
        assert r_list.status_code == 200
        assert r_list.json()["total"] == 4
        assert spy_list.call_count == 1

        # 2. confirm
        r_confirm = await client.post(
            f"/api/v1/ingest/{draft_id}/units/{u_confirm}/decision",
            headers=headers_a,
            json={"action": "confirm"},
        )
        assert r_confirm.status_code == 200
        assert r_confirm.json()["publication_state"] == "USER_CONFIRMED"

        # 3. reject
        r_reject = await client.post(
            f"/api/v1/ingest/{draft_id}/units/{u_reject}/decision",
            headers=headers_a,
            json={"action": "reject"},
        )
        assert r_reject.status_code == 200
        assert r_reject.json()["publication_state"] == "REJECTED"

        # 4. mark_not_personal
        r_np = await client.post(
            f"/api/v1/ingest/{draft_id}/units/{u_not_personal}/decision",
            headers=headers_a,
            json={"action": "mark_not_personal"},
        )
        assert r_np.status_code == 200
        assert r_np.json()["subject_scope"] == "general_reference"
        assert r_np.json()["publication_state"] == "USER_CONFIRMED"

        # 5. edit_correction (non-destructive supersession)
        r_edit = await client.post(
            f"/api/v1/ingest/{draft_id}/units/{u_edit}/decision",
            headers=headers_a,
            json={"action": "edit_correction", "corrected_text": "Corrected accurate fact"},
        )
        assert r_edit.status_code == 200
        edit_body = r_edit.json()
        new_unit_id = uuid.UUID(edit_body["superseded_by_unit_id"])
        assert new_unit_id != u_edit
        assert edit_body["publication_state"] == "USER_CONFIRMED"
        assert edit_body["unit"]["exact_text"] == "Corrected accurate fact"
        assert edit_body["unit"]["extraction_origin"] == "user_correction"
        assert spy_decide.call_count == 4

        # 5b. Unfiltered paginated list also delegates to list_units_for_draft across all states
        r_all = await client.get(
            f"/api/v1/ingest/{draft_id}/units?limit=2&offset=1",
            headers=headers_a,
        )
        assert r_all.status_code == 200
        assert r_all.json()["total"] == 5
        assert len(r_all.json()["items"]) == 2
        assert spy_list.call_count == 2

    # Verify old unit preserved non-destructively as HISTORICAL + audit events written
    async with db_pool.acquire() as conn:
        old_row = await conn.fetchrow(
            "SELECT publication_state, superseded_by_unit_id, valid_to FROM knowledge_units WHERE id = $1;",
            u_edit,
        )
        assert old_row is not None
        assert old_row["publication_state"] == "HISTORICAL"
        assert old_row["superseded_by_unit_id"] == new_unit_id
        assert old_row["valid_to"] is not None

        audit_actions = [
            r["action"]
            for r in await conn.fetch(
                "SELECT action FROM audit_logs WHERE action LIKE 'ingest.unit.%' ORDER BY created_at ASC;"
            )
        ]
        assert audit_actions == [
            "ingest.unit.confirm",
            "ingest.unit.reject",
            "ingest.unit.mark_not_personal",
            "ingest.unit.edit_correction",
        ]

    # 6. Cross-draft unit_id returns 404
    r_cross_draft = await client.post(
        f"/api/v1/ingest/{other_draft_id}/units/{u_confirm}/decision",
        headers=headers_a,
        json={"action": "confirm"},
    )
    assert r_cross_draft.status_code == 404

    # 7. Tenant isolation: second user gets 404 on both list and decide
    r_b_list = await client.get(f"/api/v1/ingest/{draft_id}/units", headers=headers_b)
    assert r_b_list.status_code == 404

    r_b_decide = await client.post(
        f"/api/v1/ingest/{draft_id}/units/{u_confirm}/decision",
        headers=headers_b,
        json={"action": "confirm"},
    )
    assert r_b_decide.status_code == 404


@pytest.mark.asyncio
async def test_active_section_heading_search_with_legacy_fallback_and_isolation(
    client: AsyncClient,
    db_pool: asyncpg.Pool,
    seeded_user: dict[str, Any],
    knowledge_harness: KnowledgeTestHarness,
) -> None:
    other_user = await _seed_second_user(db_pool, email="search-other@wikime.dev")
    headers_a = _auth_headers(knowledge_harness, seeded_user)
    headers_b = _auth_headers(knowledge_harness, other_user)

    # 1. Reindexed item matched ONLY via knowledge_sections heading FTS
    sec_only = await _seed_reindexed_item(
        db_pool,
        workspace_id=seeded_user["workspace_id"],
        user_id=seeded_user["user_id"],
        title="Lab Notes",
        summary="General lab notes",
        extracted_text="Cooldown procedure step one.",
        heading_display="Quantum Cryogenics Calibration",
        heading_path=["Lab", "Quantum Cryogenics Calibration"],
        section_text="Step one cooldown check.",
        chunk_text="Routine valve inspection.",
    )

    # 2. Inactive (BUILDING) section build must NOT appear in search results
    await _seed_reindexed_item(
        db_pool,
        workspace_id=seeded_user["workspace_id"],
        user_id=seeded_user["user_id"],
        title="Unpublished Lab Notes",
        summary="Draft",
        extracted_text="Draft text",
        heading_display="Quantum Cryogenics Unready",
        heading_path=["Draft", "Quantum Cryogenics Unready"],
        section_text="Not active yet.",
        build_state="BUILDING",
        set_active_build=False,
    )

    # 3. Reindexed item matching BOTH heading AND chunk (verify zero duplicate hits)
    both_match = await _seed_reindexed_item(
        db_pool,
        workspace_id=seeded_user["workspace_id"],
        user_id=seeded_user["user_id"],
        title="Protocol Doc",
        summary="Overview",
        extracted_text="NebulaProtocol specification details.",
        heading_display="NebulaProtocol Rollout",
        heading_path=["NebulaProtocol Rollout"],
        section_text="Rollout checklist for NebulaProtocol.",
        chunk_text="NebulaProtocol uses staged rollouts with verification.",
    )

    # 4. Legacy pre-reindex item (NO knowledge_sections, NO active_knowledge_build_id)
    async with db_pool.acquire() as conn, conn.transaction():
        legacy_mem = await MemoryRepository().publish_item_version(
            workspace_id=seeded_user["workspace_id"],
            user_id=seeded_user["user_id"],
            title="Legacy Manual",
            summary="Old manual",
            extracted_text="LegacyTurbineManual operating procedures.",
            conn=conn,
        )
        legacy_item_id: uuid.UUID = legacy_mem["item"]["id"]
        await conn.execute(
            """
            INSERT INTO memory_chunks (
                item_id, item_version_id, workspace_id, user_id,
                chunk_index, chunk_text, token_count
            )
            VALUES ($1, $2, $3, $4, 0, $5, 10);
            """,
            legacy_item_id,
            legacy_mem["version"]["id"],
            seeded_user["workspace_id"],
            seeded_user["user_id"],
            "LegacyTurbineManual operating procedures and safety checks.",
        )

    # 5. Tenant B item with same heading text must remain strictly isolated
    other_item = await _seed_reindexed_item(
        db_pool,
        workspace_id=other_user["workspace_id"],
        user_id=other_user["user_id"],
        title="Other User Cryo",
        summary="Private",
        extracted_text="Private details",
        heading_display="Quantum Cryogenics Calibration",
        heading_path=["Quantum Cryogenics Calibration"],
        section_text="Private user B section.",
    )

    # Search heading-only term as User A: finds sec_only, excludes BUILDING build and User B item
    r_cryo = await client.get(
        "/api/v1/search?q=Cryogenics&category=memories",
        headers=headers_a,
    )
    assert r_cryo.status_code == 200
    cryo_ids = [r["item_id"] for r in r_cryo.json()["results"]]
    assert cryo_ids == [str(sec_only["item_id"])]
    assert "Quantum Cryogenics Calibration" in r_cryo.json()["results"][0]["snippet"]

    # Search heading-only term as User B: sees ONLY User B's item
    r_cryo_b = await client.get(
        "/api/v1/search?q=Cryogenics&category=memories",
        headers=headers_b,
    )
    assert r_cryo_b.status_code == 200
    assert [r["item_id"] for r in r_cryo_b.json()["results"]] == [str(other_item["item_id"])]

    # Search term matching both heading and chunk: strictly 1 hit (zero duplicates)
    r_both = await client.get(
        "/api/v1/search?q=NebulaProtocol&category=memories",
        headers=headers_a,
    )
    assert r_both.status_code == 200
    both_ids = [r["item_id"] for r in r_both.json()["results"]]
    assert both_ids == [str(both_match["item_id"])]

    # Search legacy pre-reindex item: falls back seamlessly to chunk search
    r_legacy = await client.get(
        "/api/v1/search?q=LegacyTurbineManual&category=memories",
        headers=headers_a,
    )
    assert r_legacy.status_code == 200
    assert [r["item_id"] for r in r_legacy.json()["results"]] == [str(legacy_item_id)]
