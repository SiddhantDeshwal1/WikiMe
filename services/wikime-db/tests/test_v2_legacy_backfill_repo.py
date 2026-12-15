"""PostgreSQL 18 integration tests for Phase 12 Stage 12.1 legacy backfill repository methods."""

from __future__ import annotations

import os
import sys
import uuid
from pathlib import Path
from typing import Any

import asyncpg
import pytest
import pytest_asyncio

DB_SERVICE_DIR = Path(__file__).resolve().parents[1]
if str(DB_SERVICE_DIR) not in sys.path:
    sys.path.insert(0, str(DB_SERVICE_DIR))

from main import DEFAULT_MIGRATIONS_DIR, run_migrations
from wikime_db import (
    close_pool,
    compute_approx_fingerprint,
    compute_exact_source_sha256,
    create_pool,
)
from wikime_db.repositories import (
    ImmutableSourceRevisionError,
    KnowledgeEvidenceRepository,
    UnsafeBuildRollbackError,
)

ALL_MANAGED_TABLES = (
    "schema_migrations",
    "knowledge_vector_sync_jobs",
    "knowledge_item_tags",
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
    "email_webhook_inbox",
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


def _get_test_postgres_url() -> str:
    url = os.getenv("POSTGRES_URL", "").strip()
    if not url:
        if os.getenv("CI"):
            pytest.fail("POSTGRES_URL must be set in CI for repository tests.")
        pytest.skip("POSTGRES_URL is not set; skipping PostgreSQL repository tests.")
    return url


async def _drop_all_managed_tables(conn: asyncpg.Connection) -> None:
    for table in ALL_MANAGED_TABLES:
        await conn.execute(f"DROP TABLE IF EXISTS {table} CASCADE;")


@pytest_asyncio.fixture
async def clean_pg_url() -> str:
    """Provide a reachable PostgreSQL URL with a clean schema before and after each test."""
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
    email: str = "backfill@wikime.dev",
    org_name: str = "WikiMe",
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
            VALUES ($1, 'Backfill Tester', CURRENT_TIMESTAMP)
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


async def _seed_legacy_item(
    pool: asyncpg.Pool,
    *,
    org_id: uuid.UUID,
    workspace_id: uuid.UUID,
    user_id: uuid.UUID,
    item_id: uuid.UUID | None = None,
    title: str = "Legacy Title",
    summary: str = "Approved legacy summary.",
    source_kind: str = "pasted_text",
    lifecycle_status: str = "INDEXED",
    version_status: str = "INDEXED",
    extracted_text: str = "",
    raw_text_input: str | None = None,
    create_ingest_draft: bool = True,
    upload_source: dict[str, Any] | None = None,
    deleted: bool = False,
    model_metadata: str = "{}",
) -> dict[str, uuid.UUID | None]:
    iid = item_id or uuid.uuid4()
    ver_id = uuid.uuid4()
    ingest_id: uuid.UUID | None = None

    async with pool.acquire() as conn, conn.transaction():
        await conn.execute(
            """
            INSERT INTO items (
                id, org_id, workspace_id, user_id,
                title, summary, source_kind, lifecycle_status,
                deleted_at
            )
            VALUES (
                $1, $2, $3, $4,
                $5, $6, $7, $8,
                CASE WHEN $9 THEN CURRENT_TIMESTAMP ELSE NULL END
            );
            """,
            iid,
            org_id,
            workspace_id,
            user_id,
            title,
            summary,
            source_kind,
            lifecycle_status,
            deleted,
        )
        await conn.execute(
            """
            INSERT INTO item_versions (
                id, item_id, workspace_id, user_id,
                version_number, title, summary, extracted_text,
                model_metadata, status
            )
            VALUES ($1, $2, $3, $4, 1, $5, $6, $7, $8::jsonb, $9);
            """,
            ver_id,
            iid,
            workspace_id,
            user_id,
            title,
            summary,
            extracted_text,
            model_metadata,
            version_status,
        )
        await conn.execute(
            "UPDATE items SET current_version_id = $2 WHERE id = $1;",
            iid,
            ver_id,
        )

        if create_ingest_draft or upload_source is not None:
            ingest_id = uuid.uuid4()
            await conn.execute(
                """
                INSERT INTO ingest_drafts (
                    id, workspace_id, user_id, item_id, item_version_id,
                    status, raw_text_input, proposed_title, proposed_summary
                )
                VALUES ($1, $2, $3, $4, $5, 'INDEXED', $6, $7, $8);
                """,
                ingest_id,
                workspace_id,
                user_id,
                iid,
                ver_id,
                raw_text_input,
                title,
                summary,
            )

        if upload_source is not None:
            await conn.execute(
                """
                INSERT INTO upload_sources (
                    ingest_id, item_id, item_version_id, workspace_id, user_id,
                    source_kind, original_filename, declared_mime, detected_mime,
                    byte_size, sha256_hash, storage_key, extraction_status
                )
                VALUES (
                    $1, $2, $3, $4, $5,
                    $6, $7, $8, $9,
                    $10, $11, $12, 'EXTRACTED'
                );
                """,
                ingest_id,
                iid,
                ver_id,
                workspace_id,
                user_id,
                upload_source.get("source_kind", "file"),
                upload_source.get("original_filename"),
                upload_source.get("declared_mime"),
                upload_source.get("detected_mime"),
                int(upload_source.get("byte_size", 128)),
                upload_source.get("sha256_hash", "0" * 64),
                upload_source.get("storage_key"),
            )

    return {"item_id": iid, "item_version_id": ver_id, "ingest_id": ingest_id}


@pytest.mark.asyncio
async def test_list_legacy_items_for_backfill_filters_and_paginates(
    db_pool: asyncpg.Pool,
) -> None:
    repo = KnowledgeEvidenceRepository(db_pool)
    tenant = await _seed_tenant(db_pool, email="inv@wikime.dev")
    other = await _seed_tenant(db_pool, email="other-inv@wikime.dev", org_name="OtherOrg")

    id_pasted = uuid.UUID("00000000-0000-0000-0000-000000000001")
    id_extracted = uuid.UUID("00000000-0000-0000-0000-000000000002")
    id_file = uuid.UUID("00000000-0000-0000-0000-000000000003")
    id_summary = uuid.UUID("00000000-0000-0000-0000-000000000004")

    await _seed_legacy_item(
        db_pool,
        org_id=tenant["org_id"],
        workspace_id=tenant["workspace_id"],
        user_id=tenant["user_id"],
        item_id=id_pasted,
        title="Deploy Policy",
        summary="Approved deploy summary.",
        source_kind="pasted_text",
        extracted_text="Deploy only on Tuesdays.",
        raw_text_input="Full pasted deploy policy: deploy only on Tuesdays.",
        upload_source={"source_kind": "pasted_text"},
    )
    await _seed_legacy_item(
        db_pool,
        org_id=tenant["org_id"],
        workspace_id=tenant["workspace_id"],
        user_id=tenant["user_id"],
        item_id=id_extracted,
        title="Rotation Note",
        summary="Approved rotation summary.",
        source_kind="pasted_text",
        extracted_text="Rotate keys every 30 days.",
        raw_text_input=None,
        create_ingest_draft=False,
    )
    await _seed_legacy_item(
        db_pool,
        org_id=tenant["org_id"],
        workspace_id=tenant["workspace_id"],
        user_id=tenant["user_id"],
        item_id=id_file,
        title="Runbook PDF",
        summary="Approved PDF summary.",
        source_kind="file",
        extracted_text="PDF extracted content.",
        raw_text_input=None,
        upload_source={
            "source_kind": "file",
            "original_filename": "runbook.pdf",
            "declared_mime": "application/pdf",
            "detected_mime": "application/pdf",
            "storage_key": "uploads/runbook.pdf",
        },
    )
    await _seed_legacy_item(
        db_pool,
        org_id=tenant["org_id"],
        workspace_id=tenant["workspace_id"],
        user_id=tenant["user_id"],
        item_id=id_summary,
        title="Summary Only",
        summary="Only summary survived.",
        source_kind="pasted_text",
        extracted_text="",
        raw_text_input=None,
        create_ingest_draft=False,
    )

    # Excluded items: deleted, non-INDEXED, already v2 active, and other tenant.
    await _seed_legacy_item(
        db_pool,
        org_id=tenant["org_id"],
        workspace_id=tenant["workspace_id"],
        user_id=tenant["user_id"],
        title="Deleted Legacy",
        deleted=True,
    )
    await _seed_legacy_item(
        db_pool,
        org_id=tenant["org_id"],
        workspace_id=tenant["workspace_id"],
        user_id=tenant["user_id"],
        title="Draft Legacy",
        lifecycle_status="DRAFT",
        version_status="DRAFT",
    )
    v2_active_seed = await _seed_legacy_item(
        db_pool,
        org_id=tenant["org_id"],
        workspace_id=tenant["workspace_id"],
        user_id=tenant["user_id"],
        title="Already V2",
        extracted_text="Already has v2 build.",
    )
    active_build = await repo.create_index_build(
        item_id=v2_active_seed["item_id"],
        item_version_id=v2_active_seed["item_version_id"],
        workspace_id=tenant["workspace_id"],
        user_id=tenant["user_id"],
        manifest_fingerprint="a" * 64,
    )
    await repo.transition_build_state(
        build_id=active_build["id"],
        workspace_id=tenant["workspace_id"],
        user_id=tenant["user_id"],
        to_state="BUILDING",
    )
    await repo.transition_build_state(
        build_id=active_build["id"],
        workspace_id=tenant["workspace_id"],
        user_id=tenant["user_id"],
        to_state="VALIDATED",
    )
    async with db_pool.acquire() as conn:
        await conn.execute(
            "UPDATE items SET active_knowledge_build_id = $2 WHERE id = $1;",
            v2_active_seed["item_id"],
            active_build["id"],
        )

    await _seed_legacy_item(
        db_pool,
        org_id=other["org_id"],
        workspace_id=other["workspace_id"],
        user_id=other["user_id"],
        title="Other Tenant Item",
        extracted_text="Secret text",
    )

    page1 = await repo.list_legacy_items_for_backfill(
        workspace_id=tenant["workspace_id"],
        user_id=tenant["user_id"],
        limit=2,
    )
    assert [r["item_id"] for r in page1] == [id_pasted, id_extracted]

    page2 = await repo.list_legacy_items_for_backfill(
        workspace_id=tenant["workspace_id"],
        user_id=tenant["user_id"],
        limit=2,
        after_item_id=page1[-1]["item_id"],
    )
    assert [r["item_id"] for r in page2] == [id_file, id_summary]

    page3 = await repo.list_legacy_items_for_backfill(
        workspace_id=tenant["workspace_id"],
        user_id=tenant["user_id"],
        limit=2,
        after_item_id=page2[-1]["item_id"],
    )
    assert page3 == []

    all_rows = page1 + page2
    by_id = {r["item_id"]: r for r in all_rows}
    for row in all_rows:
        for required_key in (
            "item_id",
            "item_version_id",
            "title",
            "summary",
            "source_kind",
            "extracted_text",
            "raw_text_input",
            "upload_sources",
            "ingest_id",
            "lifecycle_status",
            "version_status",
        ):
            assert required_key in row

    assert by_id[id_pasted]["raw_text_input"] == "Full pasted deploy policy: deploy only on Tuesdays."
    assert by_id[id_pasted]["ingest_id"] is not None
    assert len(by_id[id_pasted]["upload_sources"]) == 1
    assert by_id[id_extracted]["raw_text_input"] is None
    assert by_id[id_extracted]["extracted_text"] == "Rotate keys every 30 days."
    assert by_id[id_file]["upload_source_kind"] == "file"
    assert by_id[id_file]["original_filename"] == "runbook.pdf"
    assert by_id[id_file]["storage_key"] == "uploads/runbook.pdf"
    assert by_id[id_summary]["extracted_text"] == ""
    assert by_id[id_summary]["upload_sources"] == []


@pytest.mark.asyncio
async def test_create_backfill_source_revision_idempotent_and_preserves_title_summary(
    db_pool: asyncpg.Pool,
) -> None:
    repo = KnowledgeEvidenceRepository(db_pool)
    tenant = await _seed_tenant(db_pool, email="rev@wikime.dev")
    other = await _seed_tenant(db_pool, email="other-rev@wikime.dev", org_name="OtherOrg")

    seeded = await _seed_legacy_item(
        db_pool,
        org_id=tenant["org_id"],
        workspace_id=tenant["workspace_id"],
        user_id=tenant["user_id"],
        title="Approved Human Title",
        summary="Approved Human Summary.",
        raw_text_input="Original pasted source text for backfill.",
        extracted_text="Original extracted text.",
    )
    exact_text = "Original pasted source text for backfill."
    sha = compute_exact_source_sha256(exact_text)
    approx = compute_approx_fingerprint(exact_text)

    rev1 = await repo.create_backfill_source_revision(
        workspace_id=tenant["workspace_id"],
        user_id=tenant["user_id"],
        item_id=seeded["item_id"],
        item_version_id=seeded["item_version_id"],
        ingest_id=seeded["ingest_id"],
        source_kind="pasted_text",
        exact_text=exact_text,
        exact_sha256=sha,
        approx_fingerprint=approx,
        provenance_quality="exact_original",
        metadata={"recovery_path": "ingest_drafts.raw_text_input"},
    )
    assert rev1["exact_text"] == exact_text
    assert rev1["exact_sha256"] == sha
    assert rev1["provenance_quality"] == "exact_original"
    assert rev1["metadata"]["backfill"] is True
    assert rev1["metadata"]["provenance_quality"] == "exact_original"
    assert rev1["metadata"]["item_id"] == str(seeded["item_id"])
    assert rev1["metadata"]["item_version_id"] == str(seeded["item_version_id"])

    # Re-calling with identical inputs reuses the immutable revision idempotently.
    rev2 = await repo.create_backfill_source_revision(
        workspace_id=tenant["workspace_id"],
        user_id=tenant["user_id"],
        item_id=seeded["item_id"],
        item_version_id=seeded["item_version_id"],
        ingest_id=seeded["ingest_id"],
        source_kind="pasted_text",
        exact_text=exact_text,
        exact_sha256=sha,
        approx_fingerprint=approx,
        provenance_quality="exact_original",
    )
    assert rev2["id"] == rev1["id"]

    # Verify memory_version_sources link exists once and title/summary were never overwritten.
    async with db_pool.acquire() as conn:
        mvs_count = await conn.fetchval(
            """
            SELECT COUNT(*) FROM memory_version_sources
            WHERE item_version_id = $1 AND source_revision_id = $2;
            """,
            seeded["item_version_id"],
            rev1["id"],
        )
        item_row = await conn.fetchrow(
            "SELECT title, summary FROM items WHERE id = $1;",
            seeded["item_id"],
        )
        ver_row = await conn.fetchrow(
            "SELECT title, summary, extracted_text FROM item_versions WHERE id = $1;",
            seeded["item_version_id"],
        )
    assert mvs_count == 1
    assert item_row["title"] == "Approved Human Title"
    assert item_row["summary"] == "Approved Human Summary."
    assert ver_row["title"] == "Approved Human Title"
    assert ver_row["summary"] == "Approved Human Summary."
    assert ver_row["extracted_text"] == "Original extracted text."

    # Tenant isolation check.
    with pytest.raises(LookupError):
        await repo.create_backfill_source_revision(
            workspace_id=other["workspace_id"],
            user_id=other["user_id"],
            item_id=seeded["item_id"],
            item_version_id=seeded["item_version_id"],
            ingest_id=None,
            source_kind="pasted_text",
            exact_text=exact_text,
            exact_sha256=sha,
            approx_fingerprint=approx,
            provenance_quality="exact_original",
        )

    # Soft-deleted backfill revision cannot be resurrected.
    await repo.mark_source_revision_deleted(
        source_revision_id=rev1["id"],
        workspace_id=tenant["workspace_id"],
        user_id=tenant["user_id"],
    )
    with pytest.raises(ImmutableSourceRevisionError):
        await repo.create_backfill_source_revision(
            workspace_id=tenant["workspace_id"],
            user_id=tenant["user_id"],
            item_id=seeded["item_id"],
            item_version_id=seeded["item_version_id"],
            ingest_id=seeded["ingest_id"],
            source_kind="pasted_text",
            exact_text=exact_text,
            exact_sha256=sha,
            approx_fingerprint=approx,
            provenance_quality="exact_original",
        )


@pytest.mark.asyncio
async def test_backfill_checkpoints_atomic_and_preserve_version_fields(
    db_pool: asyncpg.Pool,
) -> None:
    repo = KnowledgeEvidenceRepository(db_pool)
    tenant = await _seed_tenant(db_pool, email="cp@wikime.dev")
    other = await _seed_tenant(db_pool, email="other-cp@wikime.dev", org_name="OtherOrg")

    seeded = await _seed_legacy_item(
        db_pool,
        org_id=tenant["org_id"],
        workspace_id=tenant["workspace_id"],
        user_id=tenant["user_id"],
        title="Checkpoint Title",
        summary="Checkpoint Summary",
        extracted_text="Checkpoint extracted text.",
        model_metadata='{"prior_key": "keep_me"}',
    )
    async with db_pool.acquire() as conn:
        await conn.execute(
            "UPDATE item_versions SET claims = $2::jsonb WHERE id = $1;",
            seeded["item_version_id"],
            '[{"claim": "preserved"}]',
        )

    fp1 = "1" * 64
    fp2 = "2" * 64
    assert (
        await repo.get_backfill_checkpoint(
            workspace_id=tenant["workspace_id"],
            user_id=tenant["user_id"],
            item_version_id=seeded["item_version_id"],
            manifest_fingerprint=fp1,
        )
        is None
    )

    rev_id = uuid.uuid4()
    build_id = uuid.uuid4()
    saved1 = await repo.save_backfill_checkpoint(
        workspace_id=tenant["workspace_id"],
        user_id=tenant["user_id"],
        item_id=seeded["item_id"],
        item_version_id=seeded["item_version_id"],
        manifest_fingerprint=fp1,
        source_revision_id=rev_id,
        build_id=None,
        status="in_progress",
        provenance_quality="exact_original",
        action="source_revision_created",
        details={"step": 1},
    )
    assert saved1["status"] == "in_progress"
    assert saved1["source_revision_id"] == str(rev_id)

    saved1_done = await repo.save_backfill_checkpoint(
        workspace_id=tenant["workspace_id"],
        user_id=tenant["user_id"],
        item_id=seeded["item_id"],
        item_version_id=seeded["item_version_id"],
        manifest_fingerprint=fp1,
        source_revision_id=rev_id,
        build_id=build_id,
        status="completed",
        provenance_quality="exact_original",
        action="staged_v2_beside_v1",
        details={"build_state": "VALIDATED"},
    )
    assert saved1_done["status"] == "completed"
    assert saved1_done["build_id"] == str(build_id)

    saved2 = await repo.save_backfill_checkpoint(
        workspace_id=tenant["workspace_id"],
        user_id=tenant["user_id"],
        item_id=seeded["item_id"],
        item_version_id=seeded["item_version_id"],
        manifest_fingerprint=fp2,
        source_revision_id=rev_id,
        build_id=None,
        status="failed",
        provenance_quality="reconstructed",
        action="staged_v2_beside_v1",
        details={"validation_errors": ["simulated"]},
    )
    assert saved2["status"] == "failed"

    loaded1 = await repo.get_backfill_checkpoint(
        workspace_id=tenant["workspace_id"],
        user_id=tenant["user_id"],
        item_version_id=seeded["item_version_id"],
        manifest_fingerprint=fp1,
    )
    loaded2 = await repo.get_backfill_checkpoint(
        workspace_id=tenant["workspace_id"],
        user_id=tenant["user_id"],
        item_version_id=seeded["item_version_id"],
        manifest_fingerprint=fp2,
    )
    assert loaded1 is not None and loaded1["status"] == "completed"
    assert loaded1["details"] == {"build_state": "VALIDATED"}
    assert loaded2 is not None and loaded2["status"] == "failed"

    # Non-backfill metadata and version content columns remained intact.
    async with db_pool.acquire() as conn:
        ver_row = await conn.fetchrow(
            "SELECT title, summary, claims, extracted_text, model_metadata FROM item_versions WHERE id = $1;",
            seeded["item_version_id"],
        )
    assert ver_row["title"] == "Checkpoint Title"
    assert ver_row["summary"] == "Checkpoint Summary"
    assert "preserved" in str(ver_row["claims"])
    assert ver_row["extracted_text"] == "Checkpoint extracted text."
    assert '"prior_key"' in str(ver_row["model_metadata"])

    # Cross-tenant isolation.
    assert (
        await repo.get_backfill_checkpoint(
            workspace_id=other["workspace_id"],
            user_id=other["user_id"],
            item_version_id=seeded["item_version_id"],
            manifest_fingerprint=fp1,
        )
        is None
    )
    with pytest.raises(LookupError):
        await repo.save_backfill_checkpoint(
            workspace_id=other["workspace_id"],
            user_id=other["user_id"],
            item_id=seeded["item_id"],
            item_version_id=seeded["item_version_id"],
            manifest_fingerprint=fp1,
            source_revision_id=rev_id,
            build_id=build_id,
            status="completed",
            provenance_quality="exact_original",
            action="staged_v2_beside_v1",
        )


@pytest.mark.asyncio
async def test_rollback_build_safely_guards_and_succeeds(
    db_pool: asyncpg.Pool,
) -> None:
    repo = KnowledgeEvidenceRepository(db_pool)
    tenant = await _seed_tenant(db_pool, email="rb@wikime.dev")
    ws_id = tenant["workspace_id"]
    uid = tenant["user_id"]

    seeded = await _seed_legacy_item(
        db_pool,
        org_id=tenant["org_id"],
        workspace_id=ws_id,
        user_id=uid,
        title="Rollback Policy",
        summary="Rollback summary.",
        raw_text_input="Original policy text: timeout is 30s.",
    )
    item_id = seeded["item_id"]
    ver_id = seeded["item_version_id"]
    assert item_id is not None and ver_id is not None

    text_v1 = "Original policy text: timeout is 30s."
    rev1 = await repo.create_backfill_source_revision(
        workspace_id=ws_id,
        user_id=uid,
        item_id=item_id,
        item_version_id=ver_id,
        ingest_id=seeded["ingest_id"],
        source_kind="pasted_text",
        exact_text=text_v1,
        exact_sha256=compute_exact_source_sha256(text_v1),
        approx_fingerprint=compute_approx_fingerprint(text_v1),
        provenance_quality="exact_original",
    )

    fp_a = "a" * 64
    fp_b = "b" * 64

    async def _make_validated_build(fp: str, rev_id: uuid.UUID) -> dict[str, Any]:
        b = await repo.create_index_build(
            item_id=item_id,
            item_version_id=ver_id,
            workspace_id=ws_id,
            user_id=uid,
            manifest_fingerprint=fp,
            manifest_json={"source_revision_id": str(rev_id)},
            expected_chunk_count=1,
        )
        await repo.transition_build_state(
            build_id=b["id"], workspace_id=ws_id, user_id=uid, to_state="BUILDING"
        )
        await repo.insert_build_chunks(
            build_id=b["id"],
            workspace_id=ws_id,
            user_id=uid,
            chunks=[
                {
                    "source_revision_id": rev_id,
                    "chunk_index": 0,
                    "exact_text": text_v1,
                    "retrieval_text": text_v1,
                    "exact_token_count": 6,
                    "retrieval_token_count": 6,
                }
            ],
        )
        return await repo.transition_build_state(
            build_id=b["id"], workspace_id=ws_id, user_id=uid, to_state="VALIDATED"
        )

    build_a = await _make_validated_build(fp_a, rev1["id"])
    build_b = await _make_validated_build(fp_b, rev1["id"])
    await repo.activate_build(build_id=build_b["id"], workspace_id=ws_id, user_id=uid)

    # 1) Manifest fingerprint mismatch is rejected.
    with pytest.raises(UnsafeBuildRollbackError, match="manifest_fingerprint mismatch"):
        await repo.rollback_build_safely(
            workspace_id=ws_id,
            user_id=uid,
            target_build_id=build_a["id"],
            expected_manifest_fingerprint=fp_b,
        )

    # 2) Compatible rollback to build_a succeeds.
    rolled = await repo.rollback_build_safely(
        workspace_id=ws_id,
        user_id=uid,
        target_build_id=build_a["id"],
        expected_manifest_fingerprint=fp_a,
    )
    assert rolled["id"] == build_a["id"]
    assert rolled["state"] == "ACTIVE"
    refreshed_b = await repo.get_index_build(build_id=build_b["id"], workspace_id=ws_id, user_id=uid)
    assert refreshed_b is not None and refreshed_b["state"] == "VALIDATED"

    # 3) Newer user correction revision blocks rolling back to pre-correction build_b.
    corr_rev = await repo.create_user_correction_revision(
        workspace_id=ws_id,
        user_id=uid,
        ingest_id=seeded["ingest_id"],
        correction_text="Corrected policy text: timeout is 60s.",
        predecessor_revision_id=rev1["id"],
    )
    await repo.record_memory_version_sources(
        item_version_id=ver_id,
        workspace_id=ws_id,
        user_id=uid,
        sources=[{"source_revision_id": corr_rev["id"], "source_role": "correction"}],
    )
    with pytest.raises(UnsafeBuildRollbackError, match="pre-correction|correction|superseded"):
        await repo.rollback_build_safely(
            workspace_id=ws_id,
            user_id=uid,
            target_build_id=build_b["id"],
            expected_manifest_fingerprint=fp_b,
        )

    # 4) Deleting target build's source revision blocks rollback.
    await repo.mark_source_revision_deleted(
        source_revision_id=rev1["id"],
        workspace_id=ws_id,
        user_id=uid,
    )
    with pytest.raises(UnsafeBuildRollbackError, match="deleted source revision"):
        await repo.rollback_build_safely(
            workspace_id=ws_id,
            user_id=uid,
            target_build_id=build_b["id"],
            expected_manifest_fingerprint=fp_b,
        )
