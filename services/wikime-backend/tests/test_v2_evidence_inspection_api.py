"""Integration tests for Phase 11 Stage 11.1 backend evidence inspection endpoint."""

from __future__ import annotations

import json
import uuid
from datetime import UTC, datetime
from typing import Any

import asyncpg
import pytest
from httpx import AsyncClient
from wikime_db.hashing import (
    compute_approx_fingerprint,
    compute_exact_source_sha256,
)
from wikime_db.repositories import KnowledgeEvidenceRepository, MemoryRepository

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


@pytest.mark.asyncio
async def test_inspect_active_v2_chunk_returns_metadata_spans_and_assertions(
    client: AsyncClient,
    db_pool: asyncpg.Pool,
    seeded_user: dict[str, Any],
    knowledge_harness: KnowledgeTestHarness,
) -> None:
    headers = _auth_headers(knowledge_harness, seeded_user)
    ws_id = seeded_user["workspace_id"]
    uid = seeded_user["user_id"]

    chunk0_text = "Postgres 18 handles advisory locks per workspace."
    chunk1_text = "Qdrant serves only derived vectors with PG verification."
    full_text = f"{chunk0_text}\n{chunk1_text}"
    c0_start = 0
    c0_end = len(chunk0_text)
    c1_start = len(chunk0_text) + 1
    c1_end = len(full_text)
    source_ts = datetime(2026, 12, 10, 14, 30, tzinfo=UTC)

    evidence_repo = KnowledgeEvidenceRepository()
    memory_repo = MemoryRepository()

    async with db_pool.acquire() as conn:
        rev1 = await evidence_repo.create_source_revision(
            workspace_id=ws_id,
            user_id=uid,
            source_kind="file",
            exact_text="Initial draft text.",
            exact_sha256=compute_exact_source_sha256("Initial draft text."),
            approx_fingerprint=compute_approx_fingerprint("Initial draft text."),
            provenance_quality="extracted_file",
            metadata={"original_filename": "architecture-v1.md"},
            ingested_at=source_ts,
            conn=conn,
        )
        rev2 = await evidence_repo.create_source_revision(
            workspace_id=ws_id,
            user_id=uid,
            source_kind="file",
            exact_text=full_text,
            exact_sha256=compute_exact_source_sha256(full_text),
            approx_fingerprint=compute_approx_fingerprint(full_text),
            predecessor_revision_id=rev1["id"],
            provenance_quality="extracted_file",
            metadata={
                "original_filename": "architecture-v2.md",
                "canonical_url": "https://docs.wikime.dev/architecture",
            },
            ingested_at=source_ts,
            conn=conn,
        )
        blocks = await evidence_repo.insert_blocks(
            source_revision_id=rev2["id"],
            workspace_id=ws_id,
            user_id=uid,
            blocks=[
                {
                    "block_order": 0,
                    "block_type": "paragraph",
                    "heading_path": ["Architecture", "Locking"],
                    "char_start": c0_start,
                    "char_end": c0_end,
                    "block_text": chunk0_text,
                },
                {
                    "block_order": 1,
                    "block_type": "paragraph",
                    "heading_path": ["Architecture", "Vectors"],
                    "char_start": c1_start,
                    "char_end": c1_end,
                    "block_text": chunk1_text,
                },
            ],
            conn=conn,
        )
        a_included = await evidence_repo.create_assertion(
            source_revision_id=rev2["id"],
            workspace_id=ws_id,
            user_id=uid,
            assertion_kind="fact",
            assertion_text="Postgres 18 handles advisory locks per workspace.",
            verification_status="SUPPORTED",
            manifest_fingerprint=compute_exact_source_sha256("a1"),
            manifest_json={"a": 1},
            conn=conn,
        )
        await evidence_repo.add_assertion_evidence(
            assertion_id=a_included["id"],
            source_revision_id=rev2["id"],
            block_id=blocks[0]["id"],
            workspace_id=ws_id,
            user_id=uid,
            char_start=c0_start,
            char_end=c0_end,
            quotation=chunk0_text,
            conn=conn,
        )
        a_superseded = await evidence_repo.create_assertion(
            source_revision_id=rev2["id"],
            workspace_id=ws_id,
            user_id=uid,
            assertion_kind="decision",
            assertion_text="Locks used to be global before workspace isolation.",
            verification_status="SUPPORTED",
            manifest_fingerprint=compute_exact_source_sha256("a2"),
            manifest_json={"a": 2},
            conn=conn,
        )
        await evidence_repo.add_assertion_evidence(
            assertion_id=a_superseded["id"],
            source_revision_id=rev2["id"],
            block_id=blocks[0]["id"],
            workspace_id=ws_id,
            user_id=uid,
            char_start=0,
            char_end=11,
            quotation="Postgres 18",
            conn=conn,
        )
        a_other_chunk = await evidence_repo.create_assertion(
            source_revision_id=rev2["id"],
            workspace_id=ws_id,
            user_id=uid,
            assertion_kind="fact",
            assertion_text="Qdrant serves derived vectors only.",
            verification_status="SUPPORTED",
            manifest_fingerprint=compute_exact_source_sha256("a3"),
            manifest_json={"a": 3},
            conn=conn,
        )
        await evidence_repo.add_assertion_evidence(
            assertion_id=a_other_chunk["id"],
            source_revision_id=rev2["id"],
            block_id=blocks[1]["id"],
            workspace_id=ws_id,
            user_id=uid,
            char_start=c1_start,
            char_end=c1_end,
            quotation=chunk1_text,
            conn=conn,
        )

        published = await memory_repo.publish_item_version(
            workspace_id=ws_id,
            user_id=uid,
            title="Storage Architecture",
            summary="Locks and vector verification.",
            extracted_text=full_text,
            topics=["Architecture"],
            entities=["Postgres", "Qdrant"],
            claims=["Postgres 18 handles advisory locks per workspace."],
            chunks=[
                {
                    "chunk_index": 0,
                    "source_filename": "architecture-v2.md",
                    "section_heading": "Locking",
                    "chunk_text": chunk0_text,
                    "token_count": 7,
                }
            ],
            conn=conn,
        )
        item_id = published["item"]["id"]
        version_id = published["version"]["id"]

        await evidence_repo.record_memory_version_sources(
            item_version_id=version_id,
            workspace_id=ws_id,
            user_id=uid,
            sources=[{"source_revision_id": rev2["id"], "source_role": "primary"}],
            conn=conn,
        )
        await evidence_repo.record_memory_version_assertions(
            item_version_id=version_id,
            workspace_id=ws_id,
            user_id=uid,
            assertions=[
                {"assertion_id": a_included["id"], "inclusion_status": "INCLUDED"},
                {
                    "assertion_id": a_superseded["id"],
                    "inclusion_status": "SUPERSEDED",
                    "superseded_by_assertion_id": a_included["id"],
                },
                {"assertion_id": a_other_chunk["id"], "inclusion_status": "INCLUDED"},
            ],
            conn=conn,
        )

        build = await evidence_repo.create_index_build(
            item_id=item_id,
            item_version_id=version_id,
            workspace_id=ws_id,
            user_id=uid,
            manifest_fingerprint=compute_exact_source_sha256("build-v2"),
            manifest_json={"item_id": str(item_id)},
            expected_summary_count=1,
            expected_chunk_count=2,
            expected_identifier_count=0,
            conn=conn,
        )
        await evidence_repo.transition_build_state(
            build_id=build["id"],
            workspace_id=ws_id,
            user_id=uid,
            to_state="BUILDING",
            conn=conn,
        )
        qdrant_point_0 = uuid.uuid4()
        inserted_chunks = await evidence_repo.insert_build_chunks(
            build_id=build["id"],
            workspace_id=ws_id,
            user_id=uid,
            chunks=[
                {
                    "source_revision_id": rev2["id"],
                    "parent_block_id": blocks[0]["id"],
                    "section_heading_path": ["Architecture", "Locking"],
                    "chunk_index": 0,
                    "exact_text": chunk0_text,
                    "contextual_prefix": "Storage Architecture > Locking",
                    "retrieval_text": f"Storage Architecture > Locking\n{chunk0_text}",
                    "exact_token_count": 7,
                    "retrieval_token_count": 10,
                    "source_spans": [
                        {
                            "block_id": str(blocks[0]["id"]),
                            "start": c0_start,
                            "end": c0_end,
                        }
                    ],
                    "qdrant_point_id": qdrant_point_0,
                },
                {
                    "source_revision_id": rev2["id"],
                    "parent_block_id": blocks[1]["id"],
                    "section_heading_path": ["Architecture", "Vectors"],
                    "chunk_index": 1,
                    "exact_text": chunk1_text,
                    "contextual_prefix": "Storage Architecture > Vectors",
                    "retrieval_text": f"Storage Architecture > Vectors\n{chunk1_text}",
                    "exact_token_count": 8,
                    "retrieval_token_count": 11,
                    "source_spans": [
                        {
                            "block_id": str(blocks[1]["id"]),
                            "start": c1_start,
                            "end": c1_end,
                        }
                    ],
                },
            ],
            conn=conn,
        )
        await evidence_repo.transition_build_state(
            build_id=build["id"],
            workspace_id=ws_id,
            user_id=uid,
            to_state="VALIDATED",
            conn=conn,
        )
        await evidence_repo.activate_build(
            build_id=build["id"],
            workspace_id=ws_id,
            user_id=uid,
            conn=conn,
        )
        chunk0_id = inserted_chunks[0]["id"]

    # Query by chunk_id
    resp = await client.get(
        f"/api/v1/memories/{item_id}/evidence/{chunk0_id}",
        headers=headers,
    )
    assert resp.status_code == 200
    body = resp.json()
    assert body["item_id"] == str(item_id)
    assert body["evidence_id"] == str(chunk0_id)
    assert body["chunk_id"] == str(chunk0_id)
    assert body["item_version_id"] == str(version_id)
    assert body["source_revision_id"] == str(rev2["id"])
    assert body["build_id"] == str(build["id"])
    assert body["chunk_index"] == 0
    assert body["title"] == "Storage Architecture"
    assert body["filename"] == "architecture-v2.md"
    assert body["source_url"] == "https://docs.wikime.dev/architecture"
    assert body["source_kind"] == "file"
    assert body["revision_number"] == 2
    assert body["version_number"] == 1
    assert body["source_created_at"].startswith("2026-12-10T14:30:00")
    assert body["excerpt"] == chunk0_text
    assert body["contextual_prefix"] == "Storage Architecture > Locking"
    assert body["section_heading_path"] == ["Architecture", "Locking"]
    assert body["source_spans"] == [
        {"block_id": str(blocks[0]["id"]), "start": c0_start, "end": c0_end}
    ]
    assert body["is_historical"] is False
    assert body["available"] is True

    assertions_by_id = {a["assertion_id"]: a for a in body["assertions"]}
    assert str(a_included["id"]) in assertions_by_id
    assert str(a_superseded["id"]) in assertions_by_id
    # Chunk 1 assertion does not overlap chunk 0 source_spans -> excluded
    assert str(a_other_chunk["id"]) not in assertions_by_id
    assert assertions_by_id[str(a_included["id"])]["status"] == "INCLUDED"
    assert assertions_by_id[str(a_included["id"])]["evidence_excerpts"][0]["quotation"] == chunk0_text
    assert assertions_by_id[str(a_superseded["id"])]["status"] == "SUPERSEDED"
    assert assertions_by_id[str(a_superseded["id"])]["superseded_by_assertion_id"] == str(a_included["id"])

    # Also resolves cleanly by qdrant_point_id
    q_resp = await client.get(
        f"/api/v1/memories/{item_id}/evidence/{qdrant_point_0}",
        headers=headers,
    )
    assert q_resp.status_code == 200
    assert q_resp.json()["chunk_id"] == str(chunk0_id)
    assert q_resp.json()["evidence_id"] == str(qdrant_point_0)


@pytest.mark.asyncio
async def test_inspect_evidence_supports_version_and_source_revision_context(
    client: AsyncClient,
    db_pool: asyncpg.Pool,
    seeded_user: dict[str, Any],
    knowledge_harness: KnowledgeTestHarness,
) -> None:
    headers = _auth_headers(knowledge_harness, seeded_user)
    ws_id = seeded_user["workspace_id"]
    uid = seeded_user["user_id"]

    evidence_repo = KnowledgeEvidenceRepository()
    memory_repo = MemoryRepository()

    v1_text = "Initial v1 deployment policy uses single-region standby."
    v2_text = "Updated v2 deployment policy uses multi-region active-active."

    async with db_pool.acquire() as conn:
        rev1 = await evidence_repo.create_source_revision(
            workspace_id=ws_id,
            user_id=uid,
            source_kind="pasted_text",
            exact_text=v1_text,
            exact_sha256=compute_exact_source_sha256(v1_text),
            approx_fingerprint=compute_approx_fingerprint(v1_text),
            conn=conn,
        )
        blocks1 = await evidence_repo.insert_blocks(
            source_revision_id=rev1["id"],
            workspace_id=ws_id,
            user_id=uid,
            blocks=[
                {
                    "block_order": 0,
                    "block_type": "paragraph",
                    "heading_path": ["Deployment"],
                    "char_start": 0,
                    "char_end": len(v1_text),
                    "block_text": v1_text,
                }
            ],
            conn=conn,
        )
        a1 = await evidence_repo.create_assertion(
            source_revision_id=rev1["id"],
            workspace_id=ws_id,
            user_id=uid,
            assertion_kind="fact",
            assertion_text="Deployment uses single-region standby.",
            verification_status="SUPPORTED",
            manifest_fingerprint=compute_exact_source_sha256("v1-a1"),
            manifest_json={"v": 1},
            conn=conn,
        )
        await evidence_repo.add_assertion_evidence(
            assertion_id=a1["id"],
            source_revision_id=rev1["id"],
            block_id=blocks1[0]["id"],
            workspace_id=ws_id,
            user_id=uid,
            char_start=0,
            char_end=len(v1_text),
            quotation=v1_text,
            conn=conn,
        )

        pub1 = await memory_repo.publish_item_version(
            workspace_id=ws_id,
            user_id=uid,
            title="Deployment Policy v1",
            summary="Single-region standby.",
            extracted_text=v1_text,
            topics=["Infra"],
            entities=["Postgres"],
            claims=["Single-region standby."],
            chunks=[
                {
                    "chunk_index": 0,
                    "section_heading": "Deployment",
                    "chunk_text": v1_text,
                    "token_count": 7,
                }
            ],
            conn=conn,
        )
        item_id = pub1["item"]["id"]
        v1_id = pub1["version"]["id"]
        await evidence_repo.record_memory_version_sources(
            item_version_id=v1_id,
            workspace_id=ws_id,
            user_id=uid,
            sources=[{"source_revision_id": rev1["id"], "source_role": "primary"}],
            conn=conn,
        )
        await evidence_repo.record_memory_version_assertions(
            item_version_id=v1_id,
            workspace_id=ws_id,
            user_id=uid,
            assertions=[{"assertion_id": a1["id"], "inclusion_status": "INCLUDED"}],
            conn=conn,
        )
        b1 = await evidence_repo.create_index_build(
            item_id=item_id,
            item_version_id=v1_id,
            workspace_id=ws_id,
            user_id=uid,
            manifest_fingerprint=compute_exact_source_sha256("b1"),
            manifest_json={"v": 1},
            expected_summary_count=1,
            expected_chunk_count=1,
            expected_identifier_count=0,
            conn=conn,
        )
        await evidence_repo.transition_build_state(
            build_id=b1["id"],
            workspace_id=ws_id,
            user_id=uid,
            to_state="BUILDING",
            conn=conn,
        )
        c1_rows = await evidence_repo.insert_build_chunks(
            build_id=b1["id"],
            workspace_id=ws_id,
            user_id=uid,
            chunks=[
                {
                    "source_revision_id": rev1["id"],
                    "section_heading_path": ["Deployment"],
                    "chunk_index": 0,
                    "exact_text": v1_text,
                    "contextual_prefix": "Deployment Policy v1",
                    "retrieval_text": v1_text,
                    "exact_token_count": 7,
                    "retrieval_token_count": 7,
                    "source_spans": [{"start": 0, "end": len(v1_text)}],
                }
            ],
            conn=conn,
        )
        await evidence_repo.transition_build_state(
            build_id=b1["id"],
            workspace_id=ws_id,
            user_id=uid,
            to_state="VALIDATED",
            conn=conn,
        )
        await evidence_repo.activate_build(
            build_id=b1["id"],
            workspace_id=ws_id,
            user_id=uid,
            conn=conn,
        )
        v1_chunk_id = c1_rows[0]["id"]

        # Now publish v2 and activate a new build (which transitions b1 -> VALIDATED)
        rev2 = await evidence_repo.create_source_revision(
            workspace_id=ws_id,
            user_id=uid,
            source_kind="correction",
            exact_text=v2_text,
            exact_sha256=compute_exact_source_sha256(v2_text),
            approx_fingerprint=compute_approx_fingerprint(v2_text),
            predecessor_revision_id=rev1["id"],
            provenance_quality="user_correction",
            conn=conn,
        )
        pub2 = await memory_repo.publish_item_version(
            workspace_id=ws_id,
            user_id=uid,
            target_item_id=item_id,
            created_from_version_id=v1_id,
            title="Deployment Policy v2",
            summary="Multi-region active-active.",
            extracted_text=v2_text,
            topics=["Infra"],
            entities=["Postgres"],
            claims=["Multi-region active-active."],
            chunks=[
                {
                    "chunk_index": 0,
                    "section_heading": "Deployment",
                    "chunk_text": v2_text,
                    "token_count": 7,
                }
            ],
            conn=conn,
        )
        v2_id = pub2["version"]["id"]
        await evidence_repo.record_memory_version_sources(
            item_version_id=v2_id,
            workspace_id=ws_id,
            user_id=uid,
            sources=[{"source_revision_id": rev2["id"], "source_role": "correction"}],
            conn=conn,
        )
        b2 = await evidence_repo.create_index_build(
            item_id=item_id,
            item_version_id=v2_id,
            workspace_id=ws_id,
            user_id=uid,
            manifest_fingerprint=compute_exact_source_sha256("b2"),
            manifest_json={"v": 2},
            expected_summary_count=1,
            expected_chunk_count=1,
            expected_identifier_count=0,
            conn=conn,
        )
        await evidence_repo.transition_build_state(
            build_id=b2["id"],
            workspace_id=ws_id,
            user_id=uid,
            to_state="BUILDING",
            conn=conn,
        )
        c2_rows = await evidence_repo.insert_build_chunks(
            build_id=b2["id"],
            workspace_id=ws_id,
            user_id=uid,
            chunks=[
                {
                    "source_revision_id": rev2["id"],
                    "section_heading_path": ["Deployment"],
                    "chunk_index": 0,
                    "exact_text": v2_text,
                    "contextual_prefix": "Deployment Policy v2",
                    "retrieval_text": v2_text,
                    "exact_token_count": 7,
                    "retrieval_token_count": 7,
                    "source_spans": [{"start": 0, "end": len(v2_text)}],
                }
            ],
            conn=conn,
        )
        await evidence_repo.transition_build_state(
            build_id=b2["id"],
            workspace_id=ws_id,
            user_id=uid,
            to_state="VALIDATED",
            conn=conn,
        )
        await evidence_repo.activate_build(
            build_id=b2["id"],
            workspace_id=ws_id,
            user_id=uid,
            conn=conn,
        )
        v2_chunk_id = c2_rows[0]["id"]

    # Without version_id, old v1 chunk is NOT current -> 404 EVIDENCE_UNAVAILABLE
    no_ctx = await client.get(
        f"/api/v1/memories/{item_id}/evidence/{v1_chunk_id}",
        headers=headers,
    )
    assert no_ctx.status_code == 404
    assert no_ctx.json()["code"] == "EVIDENCE_UNAVAILABLE"

    # With ?version_id=v1_id&source_revision_id=rev1, historical v1 chunk resolves cleanly
    hist_resp = await client.get(
        f"/api/v1/memories/{item_id}/evidence/{v1_chunk_id}",
        params={"version_id": str(v1_id), "source_revision_id": str(rev1["id"])},
        headers=headers,
    )
    assert hist_resp.status_code == 200
    hist_body = hist_resp.json()
    assert hist_body["is_historical"] is True
    assert hist_body["item_version_id"] == str(v1_id)
    assert hist_body["version_number"] == 1
    assert hist_body["revision_number"] == 1
    assert hist_body["title"] == "Deployment Policy v1"
    assert hist_body["excerpt"] == v1_text
    assert hist_body["assertions"][0]["status"] == "HISTORICAL"

    # Mismatched source_revision_id on current chunk returns 404
    mismatch = await client.get(
        f"/api/v1/memories/{item_id}/evidence/{v2_chunk_id}",
        params={"source_revision_id": str(rev1["id"])},
        headers=headers,
    )
    assert mismatch.status_code == 404
    assert mismatch.json()["code"] == "EVIDENCE_UNAVAILABLE"

    # Matching source_revision_id on current chunk succeeds
    curr_resp = await client.get(
        f"/api/v1/memories/{item_id}/evidence/{v2_chunk_id}",
        params={"source_revision_id": str(rev2["id"])},
        headers=headers,
    )
    assert curr_resp.status_code == 200
    assert curr_resp.json()["is_historical"] is False
    assert curr_resp.json()["version_number"] == 2
    assert curr_resp.json()["revision_number"] == 2
    assert curr_resp.json()["excerpt"] == v2_text


@pytest.mark.asyncio
async def test_deleted_source_and_deleted_memory_return_404_without_leaking_text(
    client: AsyncClient,
    db_pool: asyncpg.Pool,
    seeded_user: dict[str, Any],
    knowledge_harness: KnowledgeTestHarness,
) -> None:
    headers = _auth_headers(knowledge_harness, seeded_user)
    ws_id = seeded_user["workspace_id"]
    uid = seeded_user["user_id"]
    evidence_repo = KnowledgeEvidenceRepository()
    memory_repo = MemoryRepository()

    secret_source_text = "CONFIDENTIAL_SOURCE_REVOKED_EXCERPT_TOKEN_123"
    secret_mem_text = "CONFIDENTIAL_MEMORY_DELETED_EXCERPT_TOKEN_456"

    async def _create_simple_v2(text: str, fname: str) -> tuple[uuid.UUID, uuid.UUID, uuid.UUID, uuid.UUID]:
        async with db_pool.acquire() as conn:
            rev = await evidence_repo.create_source_revision(
                workspace_id=ws_id,
                user_id=uid,
                source_kind="file",
                exact_text=text,
                exact_sha256=compute_exact_source_sha256(text),
                approx_fingerprint=compute_approx_fingerprint(text),
                metadata={"original_filename": fname},
                conn=conn,
            )
            pub = await memory_repo.publish_item_version(
                workspace_id=ws_id,
                user_id=uid,
                title=f"Title for {fname}",
                summary="Summary",
                extracted_text=text,
                topics=["Test"],
                entities=[],
                claims=[text],
                chunks=[{"chunk_index": 0, "chunk_text": text, "token_count": 3}],
                conn=conn,
            )
            iid = pub["item"]["id"]
            vid = pub["version"]["id"]
            await evidence_repo.record_memory_version_sources(
                item_version_id=vid,
                workspace_id=ws_id,
                user_id=uid,
                sources=[{"source_revision_id": rev["id"], "source_role": "primary"}],
                conn=conn,
            )
            build = await evidence_repo.create_index_build(
                item_id=iid,
                item_version_id=vid,
                workspace_id=ws_id,
                user_id=uid,
                manifest_fingerprint=compute_exact_source_sha256(json.dumps({"f": fname})),
                manifest_json={"f": fname},
                expected_summary_count=1,
                expected_chunk_count=1,
                expected_identifier_count=0,
                conn=conn,
            )
            await evidence_repo.transition_build_state(
                build_id=build["id"], workspace_id=ws_id, user_id=uid, to_state="BUILDING", conn=conn
            )
            chunks = await evidence_repo.insert_build_chunks(
                build_id=build["id"],
                workspace_id=ws_id,
                user_id=uid,
                chunks=[
                    {
                        "source_revision_id": rev["id"],
                        "chunk_index": 0,
                        "exact_text": text,
                        "contextual_prefix": "",
                        "retrieval_text": text,
                        "exact_token_count": 3,
                        "retrieval_token_count": 3,
                        "source_spans": [{"start": 0, "end": len(text)}],
                    }
                ],
                conn=conn,
            )
            await evidence_repo.transition_build_state(
                build_id=build["id"], workspace_id=ws_id, user_id=uid, to_state="VALIDATED", conn=conn
            )
            await evidence_repo.activate_build(
                build_id=build["id"], workspace_id=ws_id, user_id=uid, conn=conn
            )
            return iid, vid, rev["id"], chunks[0]["id"]

    src_item_id, src_ver_id, rev_id, src_chunk_id = await _create_simple_v2(
        secret_source_text, "revoked-secret.md"
    )
    mem_item_id, _, _, mem_chunk_id = await _create_simple_v2(
        secret_mem_text, "deleted-secret.md"
    )

    # Delete source revision everywhere
    del_src = await client.delete(f"/api/v1/sources/{rev_id}?confirm=true", headers=headers)
    assert del_src.status_code == 200

    # Both current and explicit version_id inspection must return 404 with zero leaked text
    for params in (None, {"version_id": str(src_ver_id)}):
        r = await client.get(
            f"/api/v1/memories/{src_item_id}/evidence/{src_chunk_id}",
            params=params,
            headers=headers,
        )
        assert r.status_code == 404
        assert r.json()["code"] == "EVIDENCE_UNAVAILABLE"
        assert secret_source_text not in r.text
        assert "revoked-secret.md" not in r.text

    # Soft-delete second memory
    del_mem = await client.delete(f"/api/v1/memories/{mem_item_id}", headers=headers)
    assert del_mem.status_code == 200

    r_mem = await client.get(
        f"/api/v1/memories/{mem_item_id}/evidence/{mem_chunk_id}",
        headers=headers,
    )
    assert r_mem.status_code == 404
    assert r_mem.json()["code"] == "EVIDENCE_UNAVAILABLE"
    assert secret_mem_text not in r_mem.text
    assert "deleted-secret.md" not in r_mem.text


@pytest.mark.asyncio
async def test_cross_tenant_and_unauthenticated_access_blocked(
    client: AsyncClient,
    db_pool: asyncpg.Pool,
    seeded_user: dict[str, Any],
    knowledge_harness: KnowledgeTestHarness,
) -> None:
    headers = _auth_headers(knowledge_harness, seeded_user)
    other = await create_user_with_workspace(db_pool, email="other-ev@wikime.dev")
    other_headers = _auth_headers(knowledge_harness, other)

    ws_id = seeded_user["workspace_id"]
    uid = seeded_user["user_id"]
    secret_text = "TENANT_A_PRIVATE_EVIDENCE_999"

    evidence_repo = KnowledgeEvidenceRepository()
    memory_repo = MemoryRepository()

    async with db_pool.acquire() as conn:
        rev = await evidence_repo.create_source_revision(
            workspace_id=ws_id,
            user_id=uid,
            source_kind="pasted_text",
            exact_text=secret_text,
            exact_sha256=compute_exact_source_sha256(secret_text),
            approx_fingerprint=compute_approx_fingerprint(secret_text),
            conn=conn,
        )
        pub = await memory_repo.publish_item_version(
            workspace_id=ws_id,
            user_id=uid,
            title="Tenant A Private",
            summary="Private",
            extracted_text=secret_text,
            topics=["Private"],
            entities=[],
            claims=[secret_text],
            chunks=[{"chunk_index": 0, "chunk_text": secret_text, "token_count": 2}],
            conn=conn,
        )
        iid = pub["item"]["id"]
        vid = pub["version"]["id"]
        build = await evidence_repo.create_index_build(
            item_id=iid,
            item_version_id=vid,
            workspace_id=ws_id,
            user_id=uid,
            manifest_fingerprint=compute_exact_source_sha256("tenant-a"),
            manifest_json={},
            expected_summary_count=1,
            expected_chunk_count=1,
            expected_identifier_count=0,
            conn=conn,
        )
        await evidence_repo.transition_build_state(
            build_id=build["id"], workspace_id=ws_id, user_id=uid, to_state="BUILDING", conn=conn
        )
        chunks = await evidence_repo.insert_build_chunks(
            build_id=build["id"],
            workspace_id=ws_id,
            user_id=uid,
            chunks=[
                {
                    "source_revision_id": rev["id"],
                    "chunk_index": 0,
                    "exact_text": secret_text,
                    "contextual_prefix": "",
                    "retrieval_text": secret_text,
                    "exact_token_count": 2,
                    "retrieval_token_count": 2,
                    "source_spans": [],
                }
            ],
            conn=conn,
        )
        await evidence_repo.transition_build_state(
            build_id=build["id"], workspace_id=ws_id, user_id=uid, to_state="VALIDATED", conn=conn
        )
        await evidence_repo.activate_build(
            build_id=build["id"], workspace_id=ws_id, user_id=uid, conn=conn
        )
        chunk_id = chunks[0]["id"]

    # Owner succeeds
    ok_resp = await client.get(
        f"/api/v1/memories/{iid}/evidence/{chunk_id}",
        headers=headers,
    )
    assert ok_resp.status_code == 200

    # Cross-tenant returns 404 with zero leaked text
    cross_resp = await client.get(
        f"/api/v1/memories/{iid}/evidence/{chunk_id}",
        headers=other_headers,
    )
    assert cross_resp.status_code == 404
    assert cross_resp.json()["code"] == "EVIDENCE_UNAVAILABLE"
    assert secret_text not in cross_resp.text

    # Unauthenticated returns 401
    unauth_resp = await client.get(f"/api/v1/memories/{iid}/evidence/{chunk_id}")
    assert unauth_resp.status_code == 401


@pytest.mark.asyncio
async def test_path_traversal_and_invalid_evidence_ids_rejected(
    client: AsyncClient,
    seeded_user: dict[str, Any],
    knowledge_harness: KnowledgeTestHarness,
) -> None:
    headers = _auth_headers(knowledge_harness, seeded_user)
    item_id = uuid.uuid4()

    invalid_segments = [
        "..%2F..%2Fetc%2Fpasswd",
        "%2Fetc%2Fhosts",
        "etc/hosts",
        "..%5C..%5Cetc%5Cpasswd",
        "%2E%2E",
        "abc%00def",
        "not-a-uuid",
    ]
    for raw_seg in invalid_segments:
        resp = await client.get(
            f"/api/v1/memories/{item_id}/evidence/{raw_seg}",
            headers=headers,
        )
        assert resp.status_code == 400, f"Expected 400 for {raw_seg!r}, got {resp.status_code}"
        assert resp.json()["code"] == "INVALID_EVIDENCE_ID"
        assert "root:" not in resp.text
        assert "localhost" not in resp.text


@pytest.mark.asyncio
async def test_legacy_memory_chunks_fallback_retrieval(
    client: AsyncClient,
    db_pool: asyncpg.Pool,
    seeded_user: dict[str, Any],
    knowledge_harness: KnowledgeTestHarness,
) -> None:
    headers = _auth_headers(knowledge_harness, seeded_user)
    ws_id = seeded_user["workspace_id"]
    uid = seeded_user["user_id"]
    memory_repo = MemoryRepository()
    legacy_text = "Pre-v2 legacy memory chunk content."
    legacy_qdrant_id = uuid.uuid4()

    async with db_pool.acquire() as conn:
        published = await memory_repo.publish_item_version(
            workspace_id=ws_id,
            user_id=uid,
            title="Legacy Note",
            summary="Legacy summary",
            extracted_text=legacy_text,
            topics=["Legacy"],
            entities=[],
            claims=[legacy_text],
            chunks=[
                {
                    "chunk_index": 0,
                    "source_filename": "legacy-note.txt",
                    "section_heading": "Overview",
                    "page_number": 2,
                    "char_start": 0,
                    "char_end": len(legacy_text),
                    "chunk_text": legacy_text,
                    "token_count": 5,
                    "qdrant_point_id": legacy_qdrant_id,
                }
            ],
            conn=conn,
        )
        item_id = published["item"]["id"]
        version_id = published["version"]["id"]
        legacy_chunk_id = await conn.fetchval(
            "SELECT id FROM memory_chunks WHERE item_version_id = $1 LIMIT 1;",
            version_id,
        )

    resp = await client.get(
        f"/api/v1/memories/{item_id}/evidence/{legacy_chunk_id}",
        headers=headers,
    )
    assert resp.status_code == 200
    body = resp.json()
    assert body["item_id"] == str(item_id)
    assert body["evidence_id"] == str(legacy_chunk_id)
    assert body["chunk_id"] == str(legacy_chunk_id)
    assert body["item_version_id"] == str(version_id)
    assert body["source_revision_id"] is None
    assert body["build_id"] is None
    assert body["chunk_index"] == 0
    assert body["title"] == "Legacy Note"
    assert body["filename"] == "legacy-note.txt"
    assert body["source_kind"] == "file"
    assert body["revision_number"] is None
    assert body["version_number"] == 1
    assert body["excerpt"] == legacy_text
    assert body["contextual_prefix"] == ""
    assert body["section_heading_path"] == ["Overview"]
    assert body["source_spans"] == [
        {"start": 0, "end": len(legacy_text), "page_number": 2}
    ]
    assert body["assertions"] == []
    assert body["is_historical"] is False
    assert body["available"] is True

    # Also resolves via qdrant_point_id
    q_resp = await client.get(
        f"/api/v1/memories/{item_id}/evidence/{legacy_qdrant_id}",
        headers=headers,
    )
    assert q_resp.status_code == 200
    assert q_resp.json()["chunk_id"] == str(legacy_chunk_id)
