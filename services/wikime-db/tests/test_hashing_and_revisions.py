"""Tests for shared exact vs approximate hashing (P02.S2.T4) and revision-aware IngestRepository (P02.S2.T2)."""

from __future__ import annotations

import ast
import hashlib
import importlib.util
import os
import sys
import types
import uuid
from datetime import UTC, datetime, timedelta
from pathlib import Path

import asyncpg
import pytest
import pytest_asyncio

DB_SERVICE_DIR = Path(__file__).resolve().parents[1]
SERVICES_ROOT = DB_SERVICE_DIR.parent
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
    IngestRepository,
    InvalidDraftTransitionError,
    RevisionConflictError,
)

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


def _get_test_postgres_url() -> str:
    url = os.getenv("POSTGRES_URL", "").strip()
    if not url:
        if os.getenv("CI"):
            pytest.fail("POSTGRES_URL must be set in CI for hashing/revision tests.")
        pytest.skip("POSTGRES_URL is not set; skipping PostgreSQL revision tests.")
    return url


async def _drop_all_managed_tables(conn: asyncpg.Connection) -> None:
    for table in ALL_MANAGED_TABLES:
        await conn.execute(f"DROP TABLE IF EXISTS {table} CASCADE;")


@pytest_asyncio.fixture
async def db_pool() -> asyncpg.Pool:
    """Provide a migrated asyncpg pool on a clean v1+v2 schema."""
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

    await run_migrations(
        postgres_url,
        migrations_dir=DEFAULT_MIGRATIONS_DIR,
        max_retries=2,
        retry_delay_seconds=0.1,
    )
    pool = await create_pool(postgres_url, min_size=2, max_size=6)
    try:
        yield pool
    finally:
        await close_pool(pool)
        cleanup = await asyncpg.connect(postgres_url, timeout=5.0)
        try:
            await _drop_all_managed_tables(cleanup)
        finally:
            await cleanup.close()


async def _seed_tenant(pool: asyncpg.Pool) -> dict[str, uuid.UUID]:
    async with pool.acquire() as conn, conn.transaction():
        org_id = await conn.fetchval(
            "INSERT INTO organizations (name) VALUES ('WikiMe') RETURNING id;"
        )
        ws_id = await conn.fetchval(
            "INSERT INTO workspaces (org_id, name) VALUES ($1, 'Personal') RETURNING id;",
            org_id,
        )
        user_id = await conn.fetchval(
            """
            INSERT INTO users (email, display_name, email_verified_at)
            VALUES ('rev-tester@wikime.dev', 'Revision Tester', CURRENT_TIMESTAMP)
            RETURNING id;
            """
        )
        await conn.execute(
            "INSERT INTO workspace_members (workspace_id, user_id, role) VALUES ($1, $2, 'owner');",
            ws_id,
            user_id,
        )
    return {"org_id": org_id, "workspace_id": ws_id, "user_id": user_id}


async def _insert_source_revision(
    conn: asyncpg.Connection,
    *,
    workspace_id: uuid.UUID,
    user_id: uuid.UUID,
    exact_text: str,
    ingest_id: uuid.UUID | None = None,
    source_kind: str = "pasted_text",
) -> uuid.UUID:
    return await conn.fetchval(
        """
        INSERT INTO knowledge_source_revisions (
            workspace_id, user_id, ingest_id, source_kind,
            exact_text, exact_sha256, approx_fingerprint
        )
        VALUES ($1, $2, $3, $4, $5, $6, $7)
        RETURNING id;
        """,
        workspace_id,
        user_id,
        ingest_id,
        source_kind,
        exact_text,
        compute_exact_source_sha256(exact_text),
        compute_approx_fingerprint(exact_text),
    )


# ---------------------------------------------------------------------------
# P02.S2.T4: Shared exact hashing vs approximate fingerprint
# ---------------------------------------------------------------------------


def test_exact_source_sha256_preserves_bytes_and_rejects_non_str() -> None:
    base = "def check():\n    return 'Café — ERR_WAL_CRC_801'\n"

    assert compute_exact_source_sha256(base) == hashlib.sha256(base.encode("utf-8")).hexdigest()
    assert compute_exact_source_sha256("") == hashlib.sha256(b"").hexdigest()

    # Case sensitivity
    assert compute_exact_source_sha256("ERR_WAL_CRC_801") != compute_exact_source_sha256(
        "err_wal_crc_801"
    )
    # Symbols / punctuation
    assert compute_exact_source_sha256("a+b=c") != compute_exact_source_sha256("a-b=c")
    # Indentation
    assert compute_exact_source_sha256("  line") != compute_exact_source_sha256("    line")
    # Unicode accents
    assert compute_exact_source_sha256("Cafe") != compute_exact_source_sha256("Café")
    # Line breaks and whitespace
    assert compute_exact_source_sha256("a\nb") != compute_exact_source_sha256("a b")
    assert compute_exact_source_sha256("a\r\nb") != compute_exact_source_sha256("a\nb")
    assert compute_exact_source_sha256("a ") != compute_exact_source_sha256("a")

    for bad in (None, b"bytes", 123, ["list"]):
        with pytest.raises(TypeError):
            compute_exact_source_sha256(bad)  # type: ignore[arg-type]


def test_approx_fingerprint_is_separate_from_exact_sha256() -> None:
    raw = "  Hello\t  WikiMe \n ERR_WAL_CRC_801  "
    folded = "hello wikime err_wal_crc_801"

    assert compute_approx_fingerprint(raw) == compute_approx_fingerprint(folded)
    assert compute_approx_fingerprint(raw) != compute_exact_source_sha256(raw)
    assert compute_approx_fingerprint("Cafe") != compute_approx_fingerprint("Café")

    with pytest.raises(TypeError):
        compute_approx_fingerprint(b"raw-bytes")  # type: ignore[arg-type]


def test_backend_and_ai_reuse_shared_wikime_db_hashing(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # 1. Load wikime-ai/app/conflicts/rules.py directly
    rules_path = SERVICES_ROOT / "wikime-ai" / "app" / "conflicts" / "rules.py"
    rules_spec = importlib.util.spec_from_file_location("test_ai_rules", rules_path)
    assert rules_spec is not None and rules_spec.loader is not None
    rules_mod = importlib.util.module_from_spec(rules_spec)
    monkeypatch.setitem(sys.modules, "test_ai_rules", rules_mod)
    rules_spec.loader.exec_module(rules_mod)

    assert rules_mod.compute_exact_source_sha256 is compute_exact_source_sha256
    assert rules_mod.compute_approx_fingerprint is compute_approx_fingerprint
    sample = "  ERR_WAL_CRC_801 \n Indented  "
    assert rules_mod.compute_normalized_content_hash(sample) == compute_approx_fingerprint(sample)

    # 2. Load wikime-backend/app/knowledge/storage.py with lightweight stubs if FastAPI is absent
    storage_path = SERVICES_ROOT / "wikime-backend" / "app" / "knowledge" / "storage.py"
    if "fastapi" not in sys.modules:
        fake_fastapi = types.ModuleType("fastapi")
        fake_fastapi.status = types.SimpleNamespace(
            HTTP_400_BAD_REQUEST=400,
            HTTP_413_REQUEST_ENTITY_TOO_LARGE=413,
            HTTP_415_UNSUPPORTED_MEDIA_TYPE=415,
            HTTP_422_UNPROCESSABLE_ENTITY=422,
        )
        fake_starlette = types.ModuleType("starlette")
        fake_starlette_ds = types.ModuleType("starlette.datastructures")
        fake_starlette_ds.UploadFile = object
        fake_app = types.ModuleType("app")
        fake_app_auth = types.ModuleType("app.auth")
        fake_app_auth_deps = types.ModuleType("app.auth.deps")
        fake_app_auth_deps.ApiError = Exception
        for mod_name, mod_obj in (
            ("fastapi", fake_fastapi),
            ("starlette", fake_starlette),
            ("starlette.datastructures", fake_starlette_ds),
            ("app", fake_app),
            ("app.auth", fake_app_auth),
            ("app.auth.deps", fake_app_auth_deps),
        ):
            monkeypatch.setitem(sys.modules, mod_name, mod_obj)

    storage_spec = importlib.util.spec_from_file_location("test_backend_storage", storage_path)
    assert storage_spec is not None and storage_spec.loader is not None
    storage_mod = importlib.util.module_from_spec(storage_spec)
    monkeypatch.setitem(sys.modules, "test_backend_storage", storage_mod)
    storage_spec.loader.exec_module(storage_mod)

    assert storage_mod.compute_exact_source_sha256 is compute_exact_source_sha256
    assert storage_mod.compute_approx_fingerprint is compute_approx_fingerprint
    assert storage_mod.normalize_text_hash(sample) == compute_approx_fingerprint(sample)
    pasted = storage_mod.build_pasted_text_source_record(sample)
    assert pasted["sha256_hash"] == compute_exact_source_sha256(sample)

    # 3. Verify wikime-ai/app/worker.py imports and calls compute_exact_source_sha256
    worker_path = SERVICES_ROOT / "wikime-ai" / "app" / "worker.py"
    worker_tree = ast.parse(worker_path.read_text(encoding="utf-8"))
    imported_from_wikime_db = {
        alias.name
        for node in ast.walk(worker_tree)
        if isinstance(node, ast.ImportFrom) and node.module == "wikime_db"
        for alias in node.names
    }
    assert "compute_exact_source_sha256" in imported_from_wikime_db
    called_names = {
        node.func.id
        for node in ast.walk(worker_tree)
        if isinstance(node, ast.Call) and isinstance(node.func, ast.Name)
    }
    assert "compute_exact_source_sha256" in called_names


# ---------------------------------------------------------------------------
# P02.S2.T2: Revision-aware IngestRepository workflow
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_ingest_repository_revision_aware_workflow(db_pool: asyncpg.Pool) -> None:
    tenant = await _seed_tenant(db_pool)
    ws_id = tenant["workspace_id"]
    uid = tenant["user_id"]
    repo = IngestRepository(db_pool)
    t0 = datetime(2026, 12, 14, 5, 0, 0, tzinfo=UTC)

    async with db_pool.acquire() as conn:
        rev1 = await _insert_source_revision(
            conn,
            workspace_id=ws_id,
            user_id=uid,
            exact_text="Initial revision: ERR_WAL_CRC_801",
        )

    # 1. Capture stores source_revision_id
    draft = await repo.create_draft(
        workspace_id=ws_id,
        user_id=uid,
        raw_text_input="Initial revision: ERR_WAL_CRC_801",
        source_revision_id=rev1,
        now=t0,
    )
    assert draft["source_revision_id"] == rev1
    assert draft["review_revision"] == 1
    assert draft["analyzed_source_revision_id"] is None

    # Move through EXTRACTING -> ANALYZING for rev1
    await repo.transition_status(
        ingest_id=draft["id"],
        to_status="EXTRACTING",
        expected_review_revision=1,
        expected_source_revision_id=rev1,
        now=t0 + timedelta(seconds=1),
    )
    await repo.transition_status(
        ingest_id=draft["id"],
        to_status="ANALYZING",
        expected_review_revision=1,
        expected_source_revision_id=rev1,
        now=t0 + timedelta(seconds=2),
    )

    # Save analysis for rev1 succeeds with matching revision + manifest
    analyzed_v1 = await repo.save_analysis_result(
        ingest_id=draft["id"],
        proposed_title="Rev1 Title",
        proposed_summary="Rev1 Summary",
        expected_review_revision=1,
        expected_source_revision_id=rev1,
        analyzed_source_revision_id=rev1,
        analyzed_manifest_fingerprint="a" * 64,
        analyzed_knowledge_revision=3,
        now=t0 + timedelta(seconds=3),
    )
    assert analyzed_v1["status"] == "AWAITING_REVIEW"
    assert analyzed_v1["analyzed_source_revision_id"] == rev1
    assert analyzed_v1["analyzed_manifest_fingerprint"] == "a" * 64
    assert analyzed_v1["analyzed_knowledge_revision"] == 3

    # 2. Attach a newer source_revision_id -> advances review_revision and clears stale analyzed_* fields
    async with db_pool.acquire() as conn:
        rev2 = await _insert_source_revision(
            conn,
            workspace_id=ws_id,
            user_id=uid,
            ingest_id=draft["id"],
            exact_text="Updated revision: ERR_WAL_CRC_802",
        )

    # Stale expected_review_revision on attach_source_revision raises RevisionConflictError
    with pytest.raises(RevisionConflictError) as attach_conflict:
        await repo.attach_source_revision(
            ingest_id=draft["id"],
            workspace_id=ws_id,
            user_id=uid,
            source_revision_id=rev2,
            expected_review_revision=99,
            now=t0 + timedelta(seconds=4),
        )
    assert attach_conflict.value.latest_draft is not None
    assert attach_conflict.value.latest_draft["review_revision"] == 1

    attached = await repo.attach_source_revision(
        ingest_id=draft["id"],
        workspace_id=ws_id,
        user_id=uid,
        source_revision_id=rev2,
        expected_review_revision=1,
        now=t0 + timedelta(seconds=5),
    )
    assert attached["source_revision_id"] == rev2
    assert attached["review_revision"] == 2
    assert attached["analyzed_source_revision_id"] is None
    assert attached["analyzed_manifest_fingerprint"] is None
    assert attached["analyzed_knowledge_revision"] is None

    # Move back to FAILED -> QUEUED -> EXTRACTING -> ANALYZING for rev2
    await repo.mark_failed(
        ingest_id=draft["id"],
        failure_stage="ANALYZING",
        failure_code="REPROCESS",
        failure_message="Source revision updated",
        now=t0 + timedelta(seconds=6),
    )
    await repo.retry_draft(
        ingest_id=draft["id"],
        workspace_id=ws_id,
        user_id=uid,
        now=t0 + timedelta(seconds=7),
    )
    await repo.transition_status(
        ingest_id=draft["id"],
        to_status="EXTRACTING",
        now=t0 + timedelta(seconds=8),
    )
    await repo.transition_status(
        ingest_id=draft["id"],
        to_status="ANALYZING",
        now=t0 + timedelta(seconds=9),
    )

    # 3. Worker finishing old source_revision_id (rev1) raises RevisionConflictError
    with pytest.raises(RevisionConflictError) as old_src_exc:
        await repo.save_analysis_result(
            ingest_id=draft["id"],
            proposed_title="Stale Rev1 Title",
            proposed_summary="Stale Rev1 Summary",
            expected_source_revision_id=rev1,
            analyzed_source_revision_id=rev1,
            analyzed_manifest_fingerprint="b" * 64,
            analyzed_knowledge_revision=1,
            now=t0 + timedelta(seconds=10),
        )
    assert old_src_exc.value.latest_draft is not None
    assert old_src_exc.value.latest_draft["source_revision_id"] == rev2

    # Even if caller omits expected_source_revision_id, mismatched analyzed_source_revision_id is rejected
    with pytest.raises(RevisionConflictError):
        await repo.save_analysis_result(
            ingest_id=draft["id"],
            proposed_title="Stale Rev1 Title",
            proposed_summary="Stale Rev1 Summary",
            analyzed_source_revision_id=rev1,
            analyzed_manifest_fingerprint="b" * 64,
            now=t0 + timedelta(seconds=11),
        )

    # Stale review_revision (1 instead of 2) raises RevisionConflictError
    with pytest.raises(RevisionConflictError) as old_rev_exc:
        await repo.save_analysis_result(
            ingest_id=draft["id"],
            proposed_title="Stale Review Title",
            proposed_summary="Stale Review Summary",
            expected_review_revision=1,
            expected_source_revision_id=rev2,
            analyzed_source_revision_id=rev2,
            now=t0 + timedelta(seconds=12),
        )
    assert old_rev_exc.value.latest_draft is not None
    assert old_rev_exc.value.latest_draft["review_revision"] == 2

    # Confirm draft remained ANALYZING (never marked AWAITING_REVIEW by stale worker)
    still_analyzing = await repo.get_draft(
        ingest_id=draft["id"],
        workspace_id=ws_id,
        user_id=uid,
    )
    assert still_analyzing is not None
    assert still_analyzing["status"] == "ANALYZING"
    assert still_analyzing["analyzed_source_revision_id"] is None

    # 4. Current revision (rev2, review_revision=2) + manifest succeeds
    analyzed_v2 = await repo.save_analysis_result(
        ingest_id=draft["id"],
        proposed_title="Rev2 Title",
        proposed_summary="Rev2 Summary",
        expected_review_revision=2,
        expected_source_revision_id=rev2,
        analyzed_source_revision_id=rev2,
        analyzed_manifest_fingerprint="c" * 64,
        analyzed_knowledge_revision=7,
        now=t0 + timedelta(seconds=13),
    )
    assert analyzed_v2["status"] == "AWAITING_REVIEW"
    assert analyzed_v2["source_revision_id"] == rev2
    assert analyzed_v2["review_revision"] == 2
    assert analyzed_v2["analyzed_source_revision_id"] == rev2
    assert analyzed_v2["analyzed_manifest_fingerprint"] == "c" * 64
    assert analyzed_v2["analyzed_knowledge_revision"] == 7

    # 5. V1 legacy create_draft + save_analysis_result without revision args still works
    v1_draft = await repo.create_draft(
        workspace_id=ws_id,
        user_id=uid,
        raw_text_input="Legacy v1 note",
        now=t0 + timedelta(seconds=14),
    )
    assert v1_draft["source_revision_id"] is None
    await repo.transition_status(ingest_id=v1_draft["id"], to_status="EXTRACTING")
    await repo.transition_status(ingest_id=v1_draft["id"], to_status="ANALYZING")
    v1_saved = await repo.save_analysis_result(
        ingest_id=v1_draft["id"],
        proposed_title="V1 Title",
        proposed_summary="V1 Summary",
    )
    assert v1_saved["status"] == "AWAITING_REVIEW"
    assert v1_saved["analyzed_source_revision_id"] is None

    # Terminal status rejects attach_source_revision
    await repo.discard_draft(ingest_id=v1_draft["id"], workspace_id=ws_id, user_id=uid)
    with pytest.raises(InvalidDraftTransitionError):
        await repo.attach_source_revision(
            ingest_id=v1_draft["id"],
            workspace_id=ws_id,
            user_id=uid,
            source_revision_id=rev2,
        )
