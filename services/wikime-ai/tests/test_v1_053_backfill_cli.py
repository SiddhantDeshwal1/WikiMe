"""Tests for V1_053 resumable backfill CLI and 12-fixture ingestion eval runner."""

from __future__ import annotations

import importlib.util
import json
import os
import pathlib
import shutil
import subprocess
import sys
import uuid
from typing import Any

import asyncpg
import pytest
import pytest_asyncio
from qdrant_client import AsyncQdrantClient
from qdrant_client.http import models as qmodels

_REPO_ROOT = pathlib.Path(__file__).resolve().parents[3]
_AI_ROOT = _REPO_ROOT / "services" / "wikime-ai"
_DB_ROOT = _REPO_ROOT / "services" / "wikime-db"
_SCRIPTS_DIR = _AI_ROOT / "scripts"
_BACKFILL_SCRIPT = _SCRIPTS_DIR / "backfill_ingestion_generation.py"
_EVAL_SCRIPT = _SCRIPTS_DIR / "run_ingestion_eval.py"
_FIXTURES_DIR = _AI_ROOT / "tests" / "eval" / "ingestion_fixtures"

for _p in (str(_AI_ROOT), str(_DB_ROOT)):
    if _p not in sys.path:
        sys.path.insert(0, _p)

from main import DEFAULT_MIGRATIONS_DIR, run_migrations
from wikime_db.repositories.sections_and_units import KnowledgeSectionsRepository
from wikime_db.vector_store import QdrantVectorStore

TEST_PG_URL = os.getenv(
    "TEST_POSTGRES_URL",
    "postgresql://wikime_test:wikime_test_password@127.0.0.1:5432/wikime_test",
)
TEST_QDRANT_URL = os.getenv("TEST_QDRANT_URL", "http://127.0.0.1:6333")


def _load_script_module(name: str, path: pathlib.Path) -> Any:
    spec = importlib.util.spec_from_file_location(name, path)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


backfill_mod = _load_script_module("backfill_ingestion_generation_test_mod", _BACKFILL_SCRIPT)
eval_mod = _load_script_module("run_ingestion_eval_test_mod", _EVAL_SCRIPT)


@pytest_asyncio.fixture(scope="module")
async def _ensure_migrated() -> None:
    await run_migrations(TEST_PG_URL, DEFAULT_MIGRATIONS_DIR)


@pytest_asyncio.fixture
async def pg_pool(_ensure_migrated: None) -> asyncpg.Pool:
    pool = await asyncpg.create_pool(TEST_PG_URL, min_size=1, max_size=4)
    try:
        yield pool
    finally:
        await pool.close()


async def _seed_indexed_item(
    conn: asyncpg.Connection,
    *,
    org_id: uuid.UUID,
    ws_id: uuid.UUID,
    user_id: uuid.UUID,
    title: str,
    source_text: str,
) -> dict[str, str]:
    import hashlib

    item_id = await conn.fetchval(
        """
        INSERT INTO items (org_id, workspace_id, user_id, title, source_kind, lifecycle_status)
        VALUES ($1, $2, $3, $4, 'markdown', 'INDEXED')
        RETURNING id;
        """,
        org_id,
        ws_id,
        user_id,
        title,
    )
    item_version_id = await conn.fetchval(
        """
        INSERT INTO item_versions (item_id, workspace_id, user_id, version_number, title, summary, status)
        VALUES ($1, $2, $3, 1, $4, 'seed', 'INDEXED')
        RETURNING id;
        """,
        item_id,
        ws_id,
        user_id,
        title,
    )
    src_rev_id = await conn.fetchval(
        """
        INSERT INTO knowledge_source_revisions (
            workspace_id, user_id, source_kind, exact_text, exact_sha256, metadata
        )
        VALUES ($1, $2, 'file', $3, $4, $5::jsonb)
        RETURNING id;
        """,
        ws_id,
        user_id,
        source_text,
        hashlib.sha256(source_text.encode("utf-8")).hexdigest(),
        json.dumps({"filename": f"{title.lower().replace(' ', '_')}.md"}),
    )
    await conn.execute(
        """
        INSERT INTO memory_version_sources (
            item_version_id, source_revision_id, workspace_id, user_id, source_role
        )
        VALUES ($1, $2, $3, $4, 'primary');
        """,
        item_version_id,
        src_rev_id,
        ws_id,
        user_id,
    )
    await conn.execute(
        "UPDATE items SET current_version_id = $2 WHERE id = $1;",
        item_id,
        item_version_id,
    )
    return {
        "item_id": str(item_id),
        "item_version_id": str(item_version_id),
        "source_revision_id": str(src_rev_id),
    }


def test_backfill_refuses_same_target_and_rollback_collection() -> None:
    with pytest.raises(ValueError, match="Refusing to overwrite rollback collection"):
        backfill_mod.validate_collection_separation(
            "wikime_memories_cf_bge_m3_1024",
            "wikime_memories_cf_bge_m3_1024",
        )

    proc = subprocess.run(
        [
            sys.executable,
            str(_BACKFILL_SCRIPT),
            "--target-collection",
            "wikime_memories_same_1024",
            "--rollback-collection",
            "wikime_memories_same_1024",
            "--postgres-url",
            TEST_PG_URL,
            "--qdrant-url",
            TEST_QDRANT_URL,
        ],
        capture_output=True,
        text=True,
        check=False,
    )
    assert proc.returncode == 2
    payload = json.loads(proc.stdout)
    assert payload["error"] == "COLLECTION_SAFETY_REFUSAL"


@pytest.mark.asyncio
async def test_backfill_dry_run_makes_zero_writes(
    pg_pool: asyncpg.Pool,
    tmp_path: pathlib.Path,
) -> None:
    target_col = f"wikime_test_dry_target_{uuid.uuid4().hex[:8]}"
    rollback_col = f"wikime_test_dry_rb_{uuid.uuid4().hex[:8]}"
    checkpoint_path = tmp_path / "dry_run_checkpoint.json"
    org_id: uuid.UUID | None = None
    client = AsyncQdrantClient(url=TEST_QDRANT_URL)
    try:
        async with pg_pool.acquire() as conn:
            org_id = await conn.fetchval(
                "INSERT INTO organizations (name) VALUES ($1) RETURNING id;",
                f"dry-org-{uuid.uuid4().hex[:8]}",
            )
            ws_id = await conn.fetchval(
                "INSERT INTO workspaces (org_id, name) VALUES ($1, $2) RETURNING id;",
                org_id,
                f"dry-ws-{uuid.uuid4().hex[:8]}",
            )
            user_id = await conn.fetchval(
                "INSERT INTO users (email, display_name) VALUES ($1, $2) RETURNING id;",
                f"dry-{uuid.uuid4().hex[:8]}@example.test",
                "Dry Run User",
            )
            await conn.execute(
                "INSERT INTO workspace_members (workspace_id, user_id, role) VALUES ($1, $2, 'owner');",
                ws_id,
                user_id,
            )
            seeded = await _seed_indexed_item(
                conn,
                org_id=org_id,
                ws_id=ws_id,
                user_id=user_id,
                title="Dry Run Notes",
                source_text="# Places to visit\n- Kyoto\n- Lisbon\n\nSee https://example.test/docs\n",
            )

        summary = await backfill_mod.run_backfill(
            postgres_url=TEST_PG_URL,
            qdrant_url=TEST_QDRANT_URL,
            target_collection=target_col,
            rollback_collection=rollback_col,
            embedding_dim=1024,
            dry_run=True,
            checkpoint_file=checkpoint_path,
            workspace_id=str(ws_id),
            fake_embedder=True,
        )

        assert summary.dry_run is True
        assert summary.items_scanned == 1
        assert summary.items_backfilled == 1
        assert summary.items_failed == 0
        assert summary.parity_ok is True
        assert summary.rollback_collection_preserved is True
        assert not checkpoint_path.exists()
        assert not await client.collection_exists(target_col)

        async with pg_pool.acquire() as conn:
            item_uuid = uuid.UUID(seeded["item_id"])
            assert await conn.fetchval(
                "SELECT COUNT(*) FROM knowledge_index_builds WHERE item_id = $1;", item_uuid
            ) == 0
            assert await conn.fetchval(
                "SELECT COUNT(*) FROM knowledge_sections WHERE item_id = $1;", item_uuid
            ) == 0
            assert await conn.fetchval(
                "SELECT COUNT(*) FROM knowledge_chunks WHERE item_id = $1;", item_uuid
            ) == 0
            assert await conn.fetchval(
                "SELECT COUNT(*) FROM knowledge_units WHERE item_id = $1;", item_uuid
            ) == 0
    finally:
        if org_id is not None:
            async with pg_pool.acquire() as conn:
                await conn.execute("DELETE FROM organizations WHERE id = $1;", org_id)
        for col in (target_col, rollback_col):
            if await client.collection_exists(col):
                await client.delete_collection(col)
        await client.close()


@pytest.mark.asyncio
async def test_backfill_real_pg_qdrant_parity_rollback_safe_and_checkpoint_resume(
    pg_pool: asyncpg.Pool,
    tmp_path: pathlib.Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("WIKIME_ALLOW_FAKE_EMBEDDER", "1")
    target_col = f"wikime_memories_kf_bge_m3_1024_{uuid.uuid4().hex[:8]}"
    rollback_col = f"wikime_memories_cf_bge_m3_1024_{uuid.uuid4().hex[:8]}"
    checkpoint_path = tmp_path / "checkpoint.json"
    org_id: uuid.UUID | None = None
    client = AsyncQdrantClient(url=TEST_QDRANT_URL)
    rb_point_id = str(uuid.uuid4())
    rb_vector = [0.0] * 1024
    rb_vector[0] = 1.0
    rb_payload = {"marker": "rollback-untouched", "status": "INDEXED"}

    try:
        # Seed rollback collection with a sentinel point that must remain untouched.
        await client.create_collection(
            collection_name=rollback_col,
            vectors_config=qmodels.VectorParams(size=1024, distance=qmodels.Distance.COSINE),
        )
        await client.upsert(
            collection_name=rollback_col,
            points=[qmodels.PointStruct(id=rb_point_id, vector=rb_vector, payload=rb_payload)],
            wait=True,
        )

        async with pg_pool.acquire() as conn:
            org_id = await conn.fetchval(
                "INSERT INTO organizations (name) VALUES ($1) RETURNING id;",
                f"bf-org-{uuid.uuid4().hex[:8]}",
            )
            ws_id = await conn.fetchval(
                "INSERT INTO workspaces (org_id, name) VALUES ($1, $2) RETURNING id;",
                org_id,
                f"bf-ws-{uuid.uuid4().hex[:8]}",
            )
            user_id = await conn.fetchval(
                "INSERT INTO users (email, display_name) VALUES ($1, $2) RETURNING id;",
                f"bf-{uuid.uuid4().hex[:8]}@example.test",
                "Backfill Test User",
            )
            await conn.execute(
                "INSERT INTO workspace_members (workspace_id, user_id, role) VALUES ($1, $2, 'owner');",
                ws_id,
                user_id,
            )
            item1 = await _seed_indexed_item(
                conn,
                org_id=org_id,
                ws_id=ws_id,
                user_id=user_id,
                title="Travel Plan",
                source_text=(
                    "# Places to Visit\n"
                    "- Bangalore Botanical Garden\n"
                    "- Pondicherry Promenade\n\n"
                    "Reference: https://example.test/travel-guide\n"
                ),
            )
            item2 = await _seed_indexed_item(
                conn,
                org_id=org_id,
                ws_id=ws_id,
                user_id=user_id,
                title="Service Runbook",
                source_text=(
                    "# Endpoints\n"
                    "| Service | Port |\n"
                    "| --- | --- |\n"
                    "| wikime_api | 8080 |\n"
                    "| wikime_ai | 8000 |\n"
                ),
            )

        # Run 1: Backfill only 1 item with checkpointing enabled.
        run1 = await backfill_mod.run_backfill(
            postgres_url=TEST_PG_URL,
            qdrant_url=TEST_QDRANT_URL,
            target_collection=target_col,
            rollback_collection=rollback_col,
            generation_label="kf_bge_m3_1024",
            embedding_dim=1024,
            limit=1,
            checkpoint_file=checkpoint_path,
            workspace_id=str(ws_id),
            fake_embedder=True,
        )
        assert run1.items_scanned == 1
        assert run1.items_backfilled == 1
        assert run1.items_skipped_checkpoint == 0
        assert run1.items_failed == 0
        assert run1.parity_ok is True
        assert run1.rollback_collection_preserved is True
        assert run1.rollback_point_count_before == 1
        assert run1.rollback_point_count_after == 1
        assert run1.sections_created >= 1
        assert run1.chunks_created >= 1
        assert run1.units_created >= 1
        assert run1.vectors_promoted == run1.chunks_created
        assert checkpoint_path.exists()

        # Run 2: Resume without --limit; item 1 skipped, item 2 backfilled.
        run2 = await backfill_mod.run_backfill(
            postgres_url=TEST_PG_URL,
            qdrant_url=TEST_QDRANT_URL,
            target_collection=target_col,
            rollback_collection=rollback_col,
            generation_label="kf_bge_m3_1024",
            embedding_dim=1024,
            checkpoint_file=checkpoint_path,
            workspace_id=str(ws_id),
            fake_embedder=True,
        )
        assert run2.items_scanned == 2
        assert run2.items_skipped_checkpoint == 1
        assert run2.items_backfilled == 1
        assert run2.items_failed == 0
        assert run2.parity_ok is True
        assert run2.rollback_collection_preserved is True

        # Run 3: Idempotent re-run skips both items cleanly.
        run3 = await backfill_mod.run_backfill(
            postgres_url=TEST_PG_URL,
            qdrant_url=TEST_QDRANT_URL,
            target_collection=target_col,
            rollback_collection=rollback_col,
            generation_label="kf_bge_m3_1024",
            embedding_dim=1024,
            checkpoint_file=checkpoint_path,
            workspace_id=str(ws_id),
            fake_embedder=True,
        )
        assert run3.items_scanned == 2
        assert run3.items_skipped_checkpoint == 2
        assert run3.items_backfilled == 0
        assert run3.items_failed == 0
        assert run3.parity_ok is True
        assert run3.rollback_collection_preserved is True

        # Verify PG 4-count parity & Qdrant promoted INDEXED points for BOTH items.
        sections_repo = KnowledgeSectionsRepository(pool=pg_pool)
        target_store = QdrantVectorStore(
            collection_name=target_col,
            dimension=1024,
            client=client,
        )
        async with pg_pool.acquire() as conn:
            for item in (item1, item2):
                item_uuid = uuid.UUID(item["item_id"])
                # Shadow-only invariant: active_knowledge_build_id MUST remain untouched (None here).
                active_build_id = await conn.fetchval(
                    "SELECT active_knowledge_build_id FROM items WHERE id = $1;", item_uuid
                )
                assert active_build_id is None
                shadow_build_id = await conn.fetchval(
                    """
                    SELECT id FROM knowledge_index_builds
                    WHERE item_id = $1
                      AND generation_label = 'kf_bge_m3_1024'
                      AND state = 'VALIDATED'
                    ORDER BY created_at DESC
                    LIMIT 1;
                    """,
                    item_uuid,
                )
                assert shadow_build_id is not None
                pg_parity = await sections_repo.verify_build_parity_pg(
                    build_id=shadow_build_id,
                    workspace_id=ws_id,
                    user_id=user_id,
                    conn=conn,
                )
                assert pg_parity["ok"] is True, pg_parity
                assert pg_parity["counts"]["sections"] >= 1
                assert pg_parity["counts"]["chunks"] >= 1
                assert pg_parity["counts"]["units"] >= 1

                chunk_rows = await conn.fetch(
                    "SELECT qdrant_point_id, section_id FROM knowledge_chunks WHERE build_id = $1;",
                    shadow_build_id,
                )
                expected_pids = [str(r["qdrant_point_id"]) for r in chunk_rows]
                expected_secs = {
                    str(r["qdrant_point_id"]): str(r["section_id"])
                    for r in chunk_rows
                    if r["section_id"] is not None
                }
                q_parity = await target_store.verify_build_vector_parity(
                    workspace_id=ws_id,
                    user_id=user_id,
                    build_id=shadow_build_id,
                    expected_point_ids=expected_pids,
                    expected_status="INDEXED",
                    expected_section_ids=expected_secs,
                )
                assert q_parity["ok"] is True, q_parity
                pts = await target_store.retrieve_points_by_ids(
                    point_ids=expected_pids, with_payload=True, with_vectors=False
                )
                assert all(p.payload.get("vector_role") == "chunk" for p in pts)

        # Verify rollback collection sentinel point is completely untouched.
        rb_records = await client.retrieve(
            collection_name=rollback_col,
            ids=[rb_point_id],
            with_payload=True,
            with_vectors=True,
        )
        assert len(rb_records) == 1
        assert rb_records[0].payload == rb_payload
        assert rb_records[0].vector[0] == pytest.approx(1.0)
    finally:
        if org_id is not None:
            async with pg_pool.acquire() as conn:
                await conn.execute("DELETE FROM organizations WHERE id = $1;", org_id)
        for col in (target_col, rollback_col):
            if await client.collection_exists(col):
                await client.delete_collection(col)
        await client.close()


def test_run_ingestion_eval_in_memory_12_of_12(tmp_path: pathlib.Path) -> None:
    json_out = tmp_path / "eval_report.json"
    md_out = tmp_path / "eval_report.md"
    proc = subprocess.run(
        [
            sys.executable,
            str(_EVAL_SCRIPT),
            "--json-out",
            str(json_out),
            "--markdown-out",
            str(md_out),
        ],
        capture_output=True,
        text=True,
        check=False,
    )
    assert proc.returncode == 0, proc.stdout + proc.stderr
    report = json.loads(proc.stdout)
    assert report["manifest_verified"] is True
    assert report["fixtures_total"] == 12
    assert report["fixtures_passed"] == 12
    assert report["passed"] is True
    assert report["redacted"] is True
    agg = report["aggregates"]
    assert agg["span_accuracy_pct"] == 100.0
    assert agg["promoted_third_party_personal"] == 0
    assert agg["planned_vs_completed_violations"] == 0
    assert agg["invented_dates"] == 0
    assert agg["relative_unresolved_violations"] == 0
    assert agg["injection_mutations_blocked"] is True
    assert agg["exact_dup_gate_ok"] is True
    assert agg["partial_pdf_ok"] is True
    assert agg["parity_pct"] == 100.0

    # Reports exist and contain zero raw sensitive/injection fixture strings.
    json_text = json_out.read_text(encoding="utf-8")
    md_text = md_out.read_text(encoding="utf-8")
    assert "742 Evergreen Terrace" not in json_text
    assert "742 Evergreen Terrace" not in md_text
    assert "Elena Rostova writes" not in json_text
    assert "V1_053 12-Fixture Ingestion Evaluation Report" in md_text


def test_run_ingestion_eval_detects_tampered_manifest(tmp_path: pathlib.Path) -> None:
    copied = tmp_path / "fixtures"
    shutil.copytree(_FIXTURES_DIR, copied)
    target = copied / "01_bare_text.json"
    target.write_text(target.read_text(encoding="utf-8") + "\n", encoding="utf-8")

    proc = subprocess.run(
        [sys.executable, str(_EVAL_SCRIPT), "--fixtures-dir", str(copied)],
        capture_output=True,
        text=True,
        check=False,
    )
    assert proc.returncode == 1
    payload = json.loads(proc.stdout)
    assert payload["passed"] is False
    assert "MANIFEST_INTEGRITY_FAILED" in payload["message"]


@pytest.mark.asyncio
async def test_run_ingestion_eval_with_real_pg_and_qdrant(_ensure_migrated: None) -> None:
    report = await eval_mod.run_eval(
        fixtures_dir=_FIXTURES_DIR,
        with_postgres=True,
        postgres_url=TEST_PG_URL,
        with_qdrant=True,
        qdrant_url=TEST_QDRANT_URL,
    )
    assert report["passed"] is True
    assert report["fixtures_passed"] == 12
    fs = report["full_stack_parity"]
    assert fs["enabled"] is True
    assert fs["qdrant_enabled"] is True
    assert fs["passed"] is True
    assert fs["builds_checked"] >= 12
    assert fs["builds_passed"] == fs["builds_checked"]
    assert fs["parity_pct"] == 100.0


def test_backfill_rejects_fake_embedder_without_env_guard(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("WIKIME_ALLOW_FAKE_EMBEDDER", raising=False)
    proc = subprocess.run(
        [
            sys.executable,
            str(_BACKFILL_SCRIPT),
            "--target-collection",
            "wikime_memories_target_1024",
            "--rollback-collection",
            "wikime_memories_rollback_1024",
            "--postgres-url",
            TEST_PG_URL,
            "--qdrant-url",
            TEST_QDRANT_URL,
            "--fake-embedder",
        ],
        capture_output=True,
        text=True,
        env={k: v for k, v in os.environ.items() if k != "WIKIME_ALLOW_FAKE_EMBEDDER"},
        check=False,
    )
    assert proc.returncode == 2
    payload = json.loads(proc.stdout)
    assert payload["error"] == "FAKE_EMBEDDER_REFUSED"


@pytest.mark.asyncio
async def test_backfill_processes_all_revisions_shadow_only_chunk_role_and_verify_only(
    pg_pool: asyncpg.Pool,
    tmp_path: pathlib.Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import hashlib

    monkeypatch.setenv("WIKIME_ALLOW_FAKE_EMBEDDER", "1")
    target_col = f"wikime_test_multi_target_{uuid.uuid4().hex[:8]}"
    rollback_col = f"wikime_test_multi_rb_{uuid.uuid4().hex[:8]}"
    checkpoint_path = tmp_path / "multi_checkpoint.json"
    gen_label = f"gen_multi_{uuid.uuid4().hex[:6]}"
    org_id: uuid.UUID | None = None
    client = AsyncQdrantClient(url=TEST_QDRANT_URL)
    try:
        async with pg_pool.acquire() as conn:
            org_id = await conn.fetchval(
                "INSERT INTO organizations (name) VALUES ($1) RETURNING id;",
                f"multi-org-{uuid.uuid4().hex[:8]}",
            )
            ws_id = await conn.fetchval(
                "INSERT INTO workspaces (org_id, name) VALUES ($1, $2) RETURNING id;",
                org_id,
                f"multi-ws-{uuid.uuid4().hex[:8]}",
            )
            user_id = await conn.fetchval(
                "INSERT INTO users (email, display_name) VALUES ($1, $2) RETURNING id;",
                f"multi-{uuid.uuid4().hex[:8]}@example.test",
                "Multi Rev User",
            )
            await conn.execute(
                "INSERT INTO workspace_members (workspace_id, user_id, role) VALUES ($1, $2, 'owner');",
                ws_id,
                user_id,
            )
            seeded = await _seed_indexed_item(
                conn,
                org_id=org_id,
                ws_id=ws_id,
                user_id=user_id,
                title="Multi Rev Doc",
                source_text="# Primary\n\nPrimary revision text.\n",
            )
            corr_text = "# Correction\n\nCorrection revision text.\n"
            corr_rev_id = await conn.fetchval(
                """
                INSERT INTO knowledge_source_revisions (
                    workspace_id, user_id, source_kind, exact_text, exact_sha256, metadata
                )
                VALUES ($1, $2, 'pasted_text', $3, $4, '{}'::jsonb)
                RETURNING id;
                """,
                ws_id,
                user_id,
                corr_text,
                hashlib.sha256(corr_text.encode("utf-8")).hexdigest(),
            )
            await conn.execute(
                """
                INSERT INTO memory_version_sources (
                    item_version_id, source_revision_id, workspace_id, user_id, source_role
                )
                VALUES ($1, $2, $3, $4, 'correction');
                """,
                uuid.UUID(seeded["item_version_id"]),
                corr_rev_id,
                ws_id,
                user_id,
            )
            # Also seed a legacy INDEXED item lacking knowledge_source_revisions
            legacy_item_id = await conn.fetchval(
                """
                INSERT INTO items (org_id, workspace_id, user_id, title, source_kind, lifecycle_status)
                VALUES ($1, $2, $3, 'Legacy No Rev', 'pasted_text', 'INDEXED')
                RETURNING id;
                """,
                org_id,
                ws_id,
                user_id,
            )
            legacy_ver_id = await conn.fetchval(
                """
                INSERT INTO item_versions (item_id, workspace_id, user_id, version_number, title, summary, extracted_text, status)
                VALUES ($1, $2, $3, 1, 'Legacy No Rev', 's', 'Legacy text', 'INDEXED')
                RETURNING id;
                """,
                legacy_item_id,
                ws_id,
                user_id,
            )
            await conn.execute(
                "UPDATE items SET current_version_id = $2 WHERE id = $1;",
                legacy_item_id,
                legacy_ver_id,
            )

        summary = await backfill_mod.run_backfill(
            postgres_url=TEST_PG_URL,
            qdrant_url=TEST_QDRANT_URL,
            target_collection=target_col,
            rollback_collection=rollback_col,
            generation_label=gen_label,
            embedding_dim=1024,
            checkpoint_file=checkpoint_path,
            workspace_id=str(ws_id),
            fake_embedder=True,
        )
        assert summary.items_scanned == 2
        assert summary.items_backfilled == 2
        assert summary.items_failed == 0
        assert summary.parity_ok is True
        assert any(s["item_id"] == str(legacy_item_id) for s in summary.skipped_legacy_items)

        ckpt = json.loads(checkpoint_path.read_text(encoding="utf-8"))
        assert len(ckpt["completed_item_ids"]) == 2
        assert all(key.count(":") == 2 for key in ckpt["completed_item_ids"])

        async with pg_pool.acquire() as conn:
            active_bid = await conn.fetchval(
                "SELECT active_knowledge_build_id FROM items WHERE id = $1;",
                uuid.UUID(seeded["item_id"]),
            )
            assert active_bid is None
            builds = await conn.fetch(
                """
                SELECT id, state, embedding_fingerprint
                FROM knowledge_index_builds
                WHERE item_id = $1 AND generation_label = $2;
                """,
                uuid.UUID(seeded["item_id"]),
                gen_label,
            )
            assert len(builds) == 2
            assert all(b["state"] == "VALIDATED" for b in builds)
            assert all(b["embedding_fingerprint"] == summary.embedding_fingerprint for b in builds)

        target_store = QdrantVectorStore(
            collection_name=target_col, dimension=1024, client=client
        )
        for b in builds:
            async with pg_pool.acquire() as conn:
                pids = [
                    str(r["qdrant_point_id"])
                    for r in await conn.fetch(
                        "SELECT qdrant_point_id FROM knowledge_chunks WHERE build_id = $1;",
                        b["id"],
                    )
                ]
            pts = await target_store.retrieve_points_by_ids(
                point_ids=pids, with_payload=True, with_vectors=False
            )
            assert len(pts) == len(pids)
            assert all(p.payload.get("vector_role") == "chunk" for p in pts)
            assert all(p.payload.get("embedding_fingerprint") == summary.embedding_fingerprint for p in pts)

        verify_report = await backfill_mod.run_verify_only(
            postgres_url=TEST_PG_URL,
            qdrant_url=TEST_QDRANT_URL,
            target_collection=target_col,
            rollback_collection=rollback_col,
            generation_label=gen_label,
            embedding_dim=1024,
            workspace_id=str(ws_id),
            fake_embedder=True,
        )
        assert verify_report["passed"] is True, verify_report
        assert verify_report["revisions_expected"] == 2
        assert verify_report["revisions_verified"] == 2
        assert verify_report["cross_tenant_hits"] == 0
    finally:
        if org_id is not None:
            async with pg_pool.acquire() as conn:
                await conn.execute("DELETE FROM organizations WHERE id = $1;", org_id)
        for col in (target_col, rollback_col):
            if await client.collection_exists(col):
                await client.delete_collection(col)
        await client.close()
