"""Integration tests for V1_028 upload staging, validation, review, retry, discard, and feature flags."""

from __future__ import annotations

import io
import uuid
import zipfile
from typing import Any

import asyncpg
import pytest
from httpx import AsyncClient
from wikime_db.repositories import IngestRepository, MemoryRepository

from tests.conftest import KnowledgeTestHarness, create_user_with_workspace


def _make_docx_bytes(body_text: str = "WikiMe DOCX content") -> bytes:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        zf.writestr(
            "word/document.xml",
            f'<?xml version="1.0"?><w:document><w:body><w:p><w:r><w:t>{body_text}</w:t></w:r></w:p></w:body></w:document>',
        )
    return buf.getvalue()


@pytest.mark.asyncio
async def test_ingest_json_and_multipart_commit_db_and_stage_files(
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

    # 1. JSON ingest
    resp = await client.post(
        "/api/v1/ingest",
        headers={**headers, "Idempotency-Key": "json-ingest-1"},
        json={"title": "Advisory Locks", "text": "Use pg_advisory_xact_lock to serialize writes."},
    )
    assert resp.status_code == 202
    body = resp.json()
    assert body["status"] == "QUEUED"
    assert body["review_revision"] == 1
    assert body["message"] == "Upload received—processing."

    # Idempotency replay returns identical 202 without duplicate draft
    replay = await client.post(
        "/api/v1/ingest",
        headers={**headers, "Idempotency-Key": "json-ingest-1"},
        json={"title": "Advisory Locks", "text": "Use pg_advisory_xact_lock to serialize writes."},
    )
    assert replay.status_code == 202
    assert replay.json()["ingest_id"] == body["ingest_id"]

    # Idempotency conflict on mismatched payload
    conflict = await client.post(
        "/api/v1/ingest",
        headers={**headers, "Idempotency-Key": "json-ingest-1"},
        json={"title": "Different", "text": "Different text."},
    )
    assert conflict.status_code == 409
    assert conflict.json()["code"] == "IDEMPOTENCY_KEY_CONFLICT"

    # 2. Multipart ingest with .txt, .md, .pdf, .docx using files[] field name
    pdf_bytes = b"%PDF-1.4\n1 0 obj\n<<>>\nendobj\ntrailer\n<<>>\n%%EOF"
    docx_bytes = _make_docx_bytes("Project notes")
    mp_resp = await client.post(
        "/api/v1/ingest",
        headers=headers,
        data={"text": "Combined note", "title": "Multi File Batch"},
        files=[
            ("files[]", ("note.txt", b"Plain UTF-8 note", "text/plain")),
            ("files[]", ("readme.md", b"# Heading\nMarkdown body", "text/markdown")),
            ("files[]", ("spec.pdf", pdf_bytes, "application/pdf")),
            (
                "files[]",
                (
                    "doc.docx",
                    docx_bytes,
                    "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
                ),
            ),
        ],
    )
    assert mp_resp.status_code == 202
    mp_id = uuid.UUID(mp_resp.json()["ingest_id"])

    async with db_pool.acquire() as conn:
        job_count = await conn.fetchval(
            "SELECT COUNT(*) FROM knowledge_jobs WHERE ingest_id = $1 AND job_type = 'PROCESS_UPLOAD';",
            mp_id,
        )
        assert job_count == 1
        sources = await conn.fetch(
            "SELECT source_kind, detected_mime, storage_key FROM upload_sources WHERE ingest_id = $1 ORDER BY created_at;",
            mp_id,
        )
        assert len(sources) == 5
        file_keys = [r["storage_key"] for r in sources if r["storage_key"]]
        assert len(file_keys) == 4
        for key in file_keys:
            assert (knowledge_harness.upload_root / key).is_file()


@pytest.mark.asyncio
async def test_ingest_rejects_oversized_and_invalid_files_and_cleans_up(
    client: AsyncClient,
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

    # 1. >5 files -> 413
    too_many = [
        ("files", (f"f{i}.txt", b"hello", "text/plain"))
        for i in range(6)
    ]
    r1 = await client.post("/api/v1/ingest", headers=headers, files=too_many)
    assert r1.status_code == 413
    assert r1.json()["code"] == "TOO_MANY_FILES"

    # 2. Single file > max_file_bytes -> 413 & deletes partial files immediately
    knowledge_harness.update_settings(
        MAX_UPLOAD_FILE_BYTES=1024,
        MAX_UPLOAD_TOTAL_BYTES=2048,
    )
    r2 = await client.post(
        "/api/v1/ingest",
        headers=headers,
        files=[
            ("files", ("ok.txt", b"valid small file", "text/plain")),
            ("files", ("big.txt", b"x" * 2000, "text/plain")),
        ],
    )
    assert r2.status_code == 413
    assert r2.json()["code"] == "FILE_TOO_LARGE"
    assert list(knowledge_harness.upload_root.rglob("*.*")) == []

    # 3. Combined total > max_total_bytes -> 413 & cleans up
    r3 = await client.post(
        "/api/v1/ingest",
        headers=headers,
        files=[
            ("files", ("a.txt", b"a" * 900, "text/plain")),
            ("files", ("b.txt", b"b" * 900, "text/plain")),
            ("files", ("c.txt", b"c" * 900, "text/plain")),
        ],
    )
    assert r3.status_code == 413
    assert r3.json()["code"] == "TOTAL_UPLOAD_TOO_LARGE"
    assert list(knowledge_harness.upload_root.rglob("*.*")) == []

    # 4. Invalid PDF magic bytes -> 415 & cleans up
    r4 = await client.post(
        "/api/v1/ingest",
        headers=headers,
        files=[("files", ("fake.pdf", b"NOT A PDF", "application/pdf"))],
    )
    assert r4.status_code == 415
    assert r4.json()["code"] == "INVALID_PDF_MAGIC"
    assert list(knowledge_harness.upload_root.rglob("*.*")) == []

    # 5. Plain zip disguised as docx -> 415 & cleans up
    zip_buf = io.BytesIO()
    with zipfile.ZipFile(zip_buf, "w") as zf:
        zf.writestr("hello.txt", "not a docx")
    r5 = await client.post(
        "/api/v1/ingest",
        headers=headers,
        files=[("files", ("fake.docx", zip_buf.getvalue(), "application/octet-stream"))],
    )
    assert r5.status_code == 415
    assert r5.json()["code"] == "INVALID_DOCX_STRUCTURE"
    assert list(knowledge_harness.upload_root.rglob("*.*")) == []

    # 6. NUL bytes in .txt -> 415 & cleans up
    r6 = await client.post(
        "/api/v1/ingest",
        headers=headers,
        files=[("files", ("binary.txt", b"abc\x00def", "text/plain"))],
    )
    assert r6.status_code == 415
    assert r6.json()["code"] == "BINARY_CONTENT_IN_TEXT_FILE"
    assert list(knowledge_harness.upload_root.rglob("*.*")) == []

    # 7. Empty JSON submission -> 422
    r7 = await client.post("/api/v1/ingest", headers=headers, json={"text": "   "})
    assert r7.status_code == 422
    assert r7.json()["code"] == "EMPTY_INGEST"


@pytest.mark.asyncio
async def test_ingest_review_patch_stale_revision_discard_retry_and_dead_reports(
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

    # Submit multipart file so we can verify discard cleans up disk file
    up_resp = await client.post(
        "/api/v1/ingest",
        headers=headers,
        files=[("files", ("notes.txt", b"Draft notes content", "text/plain"))],
    )
    assert up_resp.status_code == 202
    ingest_id = uuid.UUID(up_resp.json()["ingest_id"])

    # Move draft to AWAITING_REVIEW and seed an existing item + pending conflict
    async with db_pool.acquire() as conn:
        ingest_repo = IngestRepository()
        mem_repo = MemoryRepository()
        existing = await mem_repo.publish_item_version(
            workspace_id=seeded_user["workspace_id"],
            user_id=seeded_user["user_id"],
            title="Existing Topic",
            summary="Old summary",
            extracted_text="Existing text",
            conn=conn,
        )
        await ingest_repo.transition_status(ingest_id=ingest_id, to_status="EXTRACTING", conn=conn)
        await ingest_repo.transition_status(ingest_id=ingest_id, to_status="ANALYZING", conn=conn)
        await ingest_repo.save_analysis_result(
            ingest_id=ingest_id,
            proposed_title="Draft Title",
            proposed_summary="Original proposed summary",
            proposed_topics=["Tech"],
            proposed_entities=["WikiMe"],
            proposed_claims=["Claim A"],
            conn=conn,
        )
        await conn.execute(
            """
            INSERT INTO conflicts (
                ingest_id, workspace_id, user_id, existing_item_id,
                existing_version_id, review_revision, conflict_scope,
                match_kind, similarity_score, requires_resolution
            )
            VALUES ($1, $2, $3, $4, $5, 1, 'upload_review', 'HIGH_SIMILARITY', 0.92, TRUE);
            """,
            ingest_id,
            seeded_user["workspace_id"],
            seeded_user["user_id"],
            existing["item"]["id"],
            existing["version"]["id"],
        )

    # Configure fake AI recheck to return a new conflict after summary edit
    knowledge_harness.ai_client.recheck_conflicts = [
        {
            "existing_item_id": str(existing["item"]["id"]),
            "existing_version_id": str(existing["version"]["id"]),
            "match_kind": "HIGH_SIMILARITY",
            "similarity_score": 0.94,
            "requires_resolution": True,
            "claim_comparison": {"reason": "Updated summary still overlaps."},
        }
    ]

    # PATCH with valid review_revision=1
    patch_resp = await client.patch(
        f"/api/v1/ingest/{ingest_id}",
        headers=headers,
        json={"review_revision": 1, "title": "Edited Title", "summary": "Edited summary text"},
    )
    assert patch_resp.status_code == 200
    patched = patch_resp.json()
    assert patched["review_revision"] == 2
    assert patched["title"] == "Edited Title"
    assert patched["summary"] == "Edited summary text"
    assert len(knowledge_harness.ai_client.recheck_calls) == 1
    assert len(patched["conflicts"]) == 1
    assert patched["conflicts"][0]["similarity_score"] == pytest.approx(0.94)

    # Stale PATCH with old review_revision=1 -> 409 with latest_draft
    stale_resp = await client.patch(
        f"/api/v1/ingest/{ingest_id}",
        headers=headers,
        json={"review_revision": 1, "title": "Should Fail"},
    )
    assert stale_resp.status_code == 409
    assert stale_resp.json()["code"] == "REVIEW_REVISION_CONFLICT"
    assert stale_resp.json()["latest_draft"]["review_revision"] == 2

    # Discard draft -> 200 and staged file deleted from disk
    assert len(list(knowledge_harness.upload_root.rglob("*.txt"))) == 1
    disc_resp = await client.post(
        f"/api/v1/ingest/{ingest_id}/discard",
        headers=headers,
        json={"review_revision": 2},
    )
    assert disc_resp.status_code == 200
    assert disc_resp.json()["status"] == "DISCARDED"
    assert list(knowledge_harness.upload_root.rglob("*.txt")) == []

    # Test FAILED -> dead-reports & retry
    up2 = await client.post("/api/v1/ingest", headers=headers, json={"text": "Retry me"})
    id2 = uuid.UUID(up2.json()["ingest_id"])
    async with db_pool.acquire() as conn:
        await IngestRepository().mark_failed(
            ingest_id=id2,
            failure_stage="EXTRACTION",
            failure_code="PDF_CORRUPT",
            failure_message="Bad PDF header",
            retryable=True,
            conn=conn,
        )

    dead_resp = await client.get("/api/v1/dead-reports", headers=headers)
    assert dead_resp.status_code == 200
    assert len(dead_resp.json()["items"]) == 1
    assert dead_resp.json()["items"][0]["error_code"] == "PDF_CORRUPT"

    retry_resp = await client.post(f"/api/v1/ingest/{id2}/retry", headers=headers)
    assert retry_resp.status_code == 202
    assert retry_resp.json()["status"] == "QUEUED"

    dead_after = await client.get("/api/v1/dead-reports", headers=headers)
    assert dead_after.status_code == 200
    assert dead_after.json()["items"] == []


@pytest.mark.asyncio
async def test_feature_flag_gate_and_cors_headers(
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

    # Disabled globally -> 503 on knowledge/chat routes, 200 on healthz & /auth/me
    knowledge_harness.update_settings(KNOWLEDGE_RAG_ENABLED=False)
    for method, path in (
        ("GET", "/api/v1/ingest"),
        ("GET", "/api/v1/memories"),
        ("GET", "/api/v1/search?q=test"),
        ("GET", "/api/v1/conflicts"),
        ("GET", "/api/v1/conversations"),
        ("POST", "/api/v1/chat"),
    ):
        resp = await client.request(
            method,
            path,
            headers=headers,
            json={"query": "hello"} if path == "/api/v1/chat" else None,
        )
        assert resp.status_code == 503
        assert resp.json()["code"] == "KNOWLEDGE_FEATURE_DISABLED"

    assert (await client.get("/healthz")).status_code == 200
    assert (await client.get("/api/v1/auth/me", headers=headers)).status_code == 200

    # Enabled with allowlist: allowed user passes, non-allowed user gets 503
    other = await create_user_with_workspace(db_pool, email="blocked@wikime.dev")
    other_token = knowledge_harness.issue_token(
        user_id=other["user_id"],
        email=other["email"],
        org_id=other["org_id"],
        workspace_id=other["workspace_id"],
    )
    knowledge_harness.update_settings(
        KNOWLEDGE_RAG_ENABLED=True,
        KNOWLEDGE_RAG_ALLOWED_EMAILS=seeded_user["email"],
    )
    assert (await client.get("/api/v1/ingest", headers=headers)).status_code == 200
    blocked_resp = await client.get(
        "/api/v1/ingest",
        headers={"Authorization": f"Bearer {other_token}"},
    )
    assert blocked_resp.status_code == 503
    assert blocked_resp.json()["code"] == "KNOWLEDGE_FEATURE_DISABLED"

    # Verify CORS preflight allows PATCH, Idempotency-Key, and X-Request-Id
    cors_resp = await client.options(
        "/api/v1/ingest/00000000-0000-0000-0000-000000000001",
        headers={
            "Origin": "https://wikime.dev",
            "Access-Control-Request-Method": "PATCH",
            "Access-Control-Request-Headers": "Authorization,Content-Type,Idempotency-Key,X-Request-Id",
        },
    )
    assert cors_resp.status_code == 200
    assert "PATCH" in cors_resp.headers.get("access-control-allow-methods", "")
    allow_hdrs = cors_resp.headers.get("access-control-allow-headers", "").lower()
    assert "idempotency-key" in allow_hdrs
    assert "x-request-id" in allow_hdrs
