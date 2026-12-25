"""Unit tests for V1_053 orphan build fix, migration 0014, generations repo, and generation-scoped reads."""

from __future__ import annotations

import asyncio
import json
import sys
import types
import unittest
import uuid
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

DB_SERVICE_DIR = Path(__file__).resolve().parents[1]
if str(DB_SERVICE_DIR) not in sys.path:
    sys.path.insert(0, str(DB_SERVICE_DIR))

# Allow running pure-Python unit tests in environments without asyncpg/qdrant_client installed.
try:
    import asyncpg  # noqa: F401
except ModuleNotFoundError:
    _stub_asyncpg = types.ModuleType("asyncpg")
    _stub_asyncpg.Connection = object
    _stub_asyncpg.Pool = object
    _stub_asyncpg.Record = dict
    sys.modules["asyncpg"] = _stub_asyncpg

try:
    import qdrant_client  # noqa: F401
except ModuleNotFoundError:
    _stub_qc = types.ModuleType("qdrant_client")
    _stub_qc.AsyncQdrantClient = object
    _stub_qc_http = types.ModuleType("qdrant_client.http")
    _stub_qc_models = types.ModuleType("qdrant_client.http.models")
    _stub_qc_models.Distance = object
    _stub_qc_models.FieldCondition = object
    _stub_qc_models.Filter = object
    _stub_qc_models.MatchAny = object
    _stub_qc_models.MatchValue = object
    _stub_qc_models.PayloadSchemaType = object
    _stub_qc_models.PointIdsList = object
    _stub_qc_models.PointStruct = object
    _stub_qc_models.VectorParams = object
    _stub_qc_http.models = _stub_qc_models
    _stub_qc.http = _stub_qc_http
    sys.modules["qdrant_client"] = _stub_qc
    sys.modules["qdrant_client.http"] = _stub_qc_http
    sys.modules["qdrant_client.http.models"] = _stub_qc_models

from wikime_db.repositories import (
    GenerationRouteSnapshot,
    KnowledgeEvidenceRepository,
    KnowledgeGenerationsRepository,
    KnowledgeSectionsRepository,
    KnowledgeUnitsRepository,
)

MIGRATION_0014 = DB_SERVICE_DIR / "migrations" / "0014_generation_manifest.sql"
SCHEMA_SQL = DB_SERVICE_DIR / "schemas" / "schema.sql"


class _FakeTx:
    async def __aenter__(self) -> _FakeTx:
        return self

    async def __aexit__(self, exc_type: Any, exc: Any, tb: Any) -> bool:
        return False


class _RecordingConn:
    """Minimal asyncpg-like connection that records executed SQL/args and returns scripted results."""

    def __init__(self, handler: Any) -> None:
        self._handler = handler
        self.calls: list[tuple[str, str, tuple[Any, ...]]] = []

    def is_in_transaction(self) -> bool:
        return False

    def transaction(self) -> _FakeTx:
        return _FakeTx()

    async def fetch(self, sql: str, *args: Any) -> list[dict[str, Any]]:
        self.calls.append(("fetch", sql, args))
        return await self._maybe_await(self._handler("fetch", sql, args))

    async def fetchrow(self, sql: str, *args: Any) -> dict[str, Any] | None:
        self.calls.append(("fetchrow", sql, args))
        return await self._maybe_await(self._handler("fetchrow", sql, args))

    async def fetchval(self, sql: str, *args: Any) -> Any:
        self.calls.append(("fetchval", sql, args))
        return await self._maybe_await(self._handler("fetchval", sql, args))

    async def execute(self, sql: str, *args: Any) -> str:
        self.calls.append(("execute", sql, args))
        return await self._maybe_await(self._handler("execute", sql, args))

    @staticmethod
    async def _maybe_await(val: Any) -> Any:
        if asyncio.iscoroutine(val):
            return await val
        return val


class TestMigration0014SchemaSync(unittest.TestCase):
    def test_0014_sql_is_idempotent_and_synced_with_schema(self) -> None:
        ddl = MIGRATION_0014.read_text(encoding="utf-8")
        schema = SCHEMA_SQL.read_text(encoding="utf-8")

        for snippet in (
            "CREATE TABLE IF NOT EXISTS knowledge_generations",
            "generation_label TEXT UNIQUE NOT NULL",
            "embedding_dimension INTEGER NOT NULL",
            "CHECK (embedding_dimension > 0)",
            "CHECK (status IN ('BUILDING', 'VALIDATED', 'ACTIVE', 'ROLLBACK', 'RETIRED'))",
            "CHECK (parity_status IN ('PENDING', 'PASSED', 'FAILED'))",
            "parity_report JSONB NOT NULL DEFAULT '{}'::jsonb",
            "CREATE TABLE IF NOT EXISTS knowledge_generation_builds",
            "PRIMARY KEY (generation_id, item_id, source_revision_id)",
            "REFERENCES knowledge_index_builds(id, workspace_id, user_id)",
            "CREATE INDEX IF NOT EXISTS idx_kgb_gen_ws_active",
            "CREATE TABLE IF NOT EXISTS workspace_generation_routes",
            "route_version BIGINT NOT NULL DEFAULT 1",
            "CHECK (route_version >= 1)",
        ):
            self.assertIn(snippet, ddl)

        self.assertIn(ddl.strip(), schema)


class TestOrphanedOrSupersededBuildsFix(unittest.IsolatedAsyncioTestCase):
    async def test_sql_and_preserved_fields(self) -> None:
        ws_id = uuid.uuid4()
        uid = uuid.uuid4()
        cur_ver = uuid.uuid4()
        staged_ver = uuid.uuid4()
        active_bid = uuid.uuid4()
        orphan_bid = uuid.uuid4()
        sup_bid = uuid.uuid4()

        def handler(op: str, sql: str, args: tuple[Any, ...]) -> Any:
            if "iv.status <> 'INDEXING'" in sql:
                return [
                    {
                        "id": sup_bid,
                        "manifest_json": "{}",
                        "item_lifecycle_status": "INDEXED",
                        "item_deleted_at": None,
                        "item_current_version_id": cur_ver,
                        "item_active_knowledge_build_id": active_bid,
                        "item_version_status": "SUPERSEDED",
                    }
                ]
            if "OR iv.status = 'INDEXING'" in sql:
                return [
                    {
                        "id": orphan_bid,
                        "manifest_json": json.dumps({"v": 1}),
                        "item_lifecycle_status": "INDEXED",
                        "item_current_version_id": cur_ver,
                        "item_active_knowledge_build_id": active_bid,
                        "item_version_status": "INDEXING",
                        "item_version_id": staged_ver,
                    }
                ]
            return []

        conn = _RecordingConn(handler)
        repo = KnowledgeEvidenceRepository()
        result = await repo.list_orphaned_or_superseded_builds(
            workspace_id=ws_id,
            user_id=uid,
            conn=conn,
        )

        sup_sql = conn.calls[0][1]
        orph_sql = conn.calls[1][1]
        self.assertIn("iv.status <> 'INDEXING'", sup_sql)
        self.assertIn("b.state IN ('PENDING', 'BUILDING', 'VALIDATED', 'FAILED')", orph_sql)
        self.assertIn("OR iv.status = 'INDEXING'", orph_sql)

        orph = result["orphaned_inactive"][0]
        self.assertEqual(orph["item_lifecycle_status"], "INDEXED")
        self.assertEqual(orph["item_current_version_id"], cur_ver)
        self.assertEqual(orph["item_active_knowledge_build_id"], active_bid)
        self.assertEqual(orph["item_version_status"], "INDEXING")
        self.assertEqual(orph["manifest_json"], {"v": 1})

        sup = result["superseded_builds"][0]
        self.assertEqual(sup["item_lifecycle_status"], "INDEXED")
        self.assertEqual(sup["item_current_version_id"], cur_ver)
        self.assertEqual(sup["item_active_knowledge_build_id"], active_bid)
        self.assertEqual(sup["item_version_status"], "SUPERSEDED")


class TestKnowledgeGenerationsRepository(unittest.IsolatedAsyncioTestCase):
    async def test_create_or_get_mismatch_raises(self) -> None:
        gen_id = uuid.uuid4()

        def handler(op: str, sql: str, args: tuple[Any, ...]) -> Any:
            if "ON CONFLICT (generation_label) DO NOTHING" in sql:
                return None
            return {
                "id": gen_id,
                "generation_label": "gen-v2",
                "collection_name": "wikime_gen_v2",
                "embedding_provider": "openai",
                "embedding_model": "text-embedding-3-large",
                "embedding_fingerprint": "fp-abc",
                "embedding_dimension": 2048,
                "status": "BUILDING",
                "parity_status": "PENDING",
                "parity_report": "{}",
            }

        repo = KnowledgeGenerationsRepository()
        conn = _RecordingConn(handler)

        same = await repo.create_or_get_generation(
            generation_label="gen-v2",
            collection_name="wikime_gen_v2",
            embedding_provider="openai",
            embedding_model="text-embedding-3-large",
            embedding_fingerprint="fp-abc",
            embedding_dimension=2048,
            conn=conn,
        )
        self.assertEqual(same["id"], gen_id)
        self.assertEqual(same["parity_report"], {})

        for bad_kwargs in (
            {"collection_name": "other_col"},
            {"embedding_dimension": 1024},
            {"embedding_fingerprint": "fp-other"},
            {"embedding_model": "other-model"},
        ):
            kwargs = {
                "generation_label": "gen-v2",
                "collection_name": "wikime_gen_v2",
                "embedding_provider": "openai",
                "embedding_model": "text-embedding-3-large",
                "embedding_fingerprint": "fp-abc",
                "embedding_dimension": 2048,
                **bad_kwargs,
            }
            with self.assertRaises(ValueError):
                await repo.create_or_get_generation(**kwargs, conn=conn)

    async def test_mark_validated_and_cas_switch_and_rollback(self) -> None:
        ws_id = uuid.uuid4()
        gen1 = uuid.uuid4()
        gen2 = uuid.uuid4()
        now = datetime(2026, 12, 25, 16, 0, tzinfo=UTC)

        generations: dict[uuid.UUID, dict[str, Any]] = {
            gen1: {
                "id": gen1,
                "generation_label": "gen-1",
                "collection_name": "col_1",
                "embedding_provider": "p",
                "embedding_model": "m1",
                "embedding_fingerprint": "fp1",
                "embedding_dimension": 2048,
                "status": "ACTIVE",
                "parity_status": "PASSED",
                "parity_report": json.dumps({"ok": True}),
            },
            gen2: {
                "id": gen2,
                "generation_label": "gen-2",
                "collection_name": "col_2",
                "embedding_provider": "p",
                "embedding_model": "m2",
                "embedding_fingerprint": "fp2",
                "embedding_dimension": 2048,
                "status": "BUILDING",
                "parity_status": "PENDING",
                "parity_report": "{}",
            },
        }
        route: dict[str, Any] = {
            "workspace_id": ws_id,
            "active_generation_id": gen1,
            "previous_generation_id": None,
            "dual_index_generation_id": None,
            "route_version": 1,
        }

        def make_snapshot_row() -> dict[str, Any]:
            active = generations[route["active_generation_id"]]
            return {
                "workspace_id": route["workspace_id"],
                "generation_id": active["id"],
                "generation_label": active["generation_label"],
                "collection_name": active["collection_name"],
                "embedding_provider": active["embedding_provider"],
                "embedding_model": active["embedding_model"],
                "embedding_fingerprint": active["embedding_fingerprint"],
                "embedding_dimension": active["embedding_dimension"],
                "route_version": route["route_version"],
                "previous_generation_id": route["previous_generation_id"],
                "dual_index_generation_id": route["dual_index_generation_id"],
            }

        def handler(op: str, sql: str, args: tuple[Any, ...]) -> Any:
            if "FROM knowledge_generations WHERE id = $1 FOR UPDATE" in sql:
                return dict(generations[args[0]]) if args[0] in generations else None
            if "SET parity_status = 'PASSED'" in sql:
                g = generations[args[0]]
                g["parity_status"] = "PASSED"
                g["parity_report"] = args[1]
                if g["status"] == "BUILDING":
                    g["status"] = "VALIDATED"
                g["validated_at"] = args[2]
                g["updated_at"] = args[2]
                return dict(g)
            if "FROM workspace_generation_routes" in sql and "FOR UPDATE" in sql:
                return dict(route)
            if "SET previous_generation_id = active_generation_id" in sql:
                _, expected_ver, target_id, dual_id, _, _ = args
                if route["route_version"] != expected_ver:
                    return None
                route["previous_generation_id"] = route["active_generation_id"]
                route["active_generation_id"] = target_id
                route["dual_index_generation_id"] = dual_id
                route["route_version"] += 1
                return dict(route)
            if "SET active_generation_id = previous_generation_id" in sql:
                _, expected_ver, _, _ = args
                if route["route_version"] != expected_ver or route["previous_generation_id"] is None:
                    return None
                route["active_generation_id"], route["previous_generation_id"] = (
                    route["previous_generation_id"],
                    route["active_generation_id"],
                )
                route["route_version"] += 1
                return dict(route)
            if "SET status = 'ACTIVE'" in sql:
                generations[args[0]]["status"] = "ACTIVE"
                return "UPDATE 1"
            if "SET status = 'ROLLBACK'" in sql:
                if route["active_generation_id"] != args[0]:
                    generations[args[0]]["status"] = "ROLLBACK"
                return "UPDATE 1"
            if "JOIN knowledge_generations kg" in sql:
                return make_snapshot_row()
            return "OK"

        repo = KnowledgeGenerationsRepository()
        conn = _RecordingConn(handler)

        # Cannot switch to unvalidated generation
        with self.assertRaises(ValueError):
            await repo.switch_workspace_route(
                workspace_id=ws_id,
                expected_route_version=1,
                target_generation_id=gen2,
                now=now,
                conn=conn,
            )

        # Cannot rollback when previous_generation_id is None
        with self.assertRaises(ValueError):
            await repo.rollback_workspace_route(
                workspace_id=ws_id,
                expected_route_version=1,
                now=now,
                conn=conn,
            )

        # Mark gen2 validated
        validated = await repo.mark_generation_validated(
            generation_id=gen2,
            parity_report={"counts_match": True},
            now=now,
            conn=conn,
        )
        self.assertEqual(validated["status"], "VALIDATED")
        self.assertEqual(validated["parity_status"], "PASSED")
        self.assertEqual(validated["parity_report"], {"counts_match": True})

        # Wrong expected_route_version fails CAS
        with self.assertRaises(RuntimeError):
            await repo.switch_workspace_route(
                workspace_id=ws_id,
                expected_route_version=99,
                target_generation_id=gen2,
                now=now,
                conn=conn,
            )

        # Valid CAS switch promotes gen2 and bumps route_version
        snap = await repo.switch_workspace_route(
            workspace_id=ws_id,
            expected_route_version=1,
            target_generation_id=gen2,
            updated_by="ops",
            now=now,
            conn=conn,
        )
        self.assertIsInstance(snap, GenerationRouteSnapshot)
        self.assertEqual(snap.generation_id, gen2)
        self.assertEqual(snap.previous_generation_id, gen1)
        self.assertEqual(snap.route_version, 2)
        self.assertEqual(generations[gen2]["status"], "ACTIVE")
        self.assertEqual(generations[gen1]["status"], "ROLLBACK")

        # Stale rollback version fails CAS
        with self.assertRaises(RuntimeError):
            await repo.rollback_workspace_route(
                workspace_id=ws_id,
                expected_route_version=1,
                now=now,
                conn=conn,
            )

        # Valid rollback swaps back to gen1 and bumps route_version
        rolled = await repo.rollback_workspace_route(
            workspace_id=ws_id,
            expected_route_version=2,
            updated_by="ops",
            now=now,
            conn=conn,
        )
        self.assertEqual(rolled.generation_id, gen1)
        self.assertEqual(rolled.previous_generation_id, gen2)
        self.assertEqual(rolled.route_version, 3)

    async def test_record_list_and_reference_check(self) -> None:
        ws_id, uid, gen_id, iid, ivid, srid, bid = (uuid.uuid4() for _ in range(7))

        def handler(op: str, sql: str, args: tuple[Any, ...]) -> Any:
            if "INSERT INTO knowledge_generation_builds" in sql:
                return {"generation_id": args[0], "build_id": args[6], "is_active": args[7]}
            if "SELECT *" in sql and "FROM knowledge_generation_builds" in sql:
                return [{"generation_id": gen_id, "build_id": bid, "is_active": True}]
            if "SELECT EXISTS" in sql and "workspace_generation_routes wgr" in sql:
                return True
            return None

        repo = KnowledgeGenerationsRepository()
        conn = _RecordingConn(handler)

        rec = await repo.record_generation_build(
            generation_id=gen_id,
            workspace_id=ws_id,
            user_id=uid,
            item_id=iid,
            item_version_id=ivid,
            source_revision_id=srid,
            build_id=bid,
            conn=conn,
        )
        self.assertEqual(rec["build_id"], bid)
        self.assertIn("ON CONFLICT (generation_id, item_id, source_revision_id) DO UPDATE", conn.calls[0][1])

        listed = await repo.list_generation_builds(
            generation_id=gen_id,
            workspace_id=ws_id,
            user_id=uid,
            conn=conn,
        )
        self.assertEqual(len(listed), 1)

        referenced = await repo.is_build_referenced_by_route(
            build_id=bid,
            workspace_id=ws_id,
            user_id=uid,
            conn=conn,
        )
        self.assertTrue(referenced)
        ref_sql = conn.calls[2][1]
        self.assertIn("wgr.active_generation_id", ref_sql)
        self.assertIn("wgr.previous_generation_id", ref_sql)
        self.assertIn("wgr.dual_index_generation_id", ref_sql)


class TestGenerationScopedReadsAndFetchChunks(unittest.IsolatedAsyncioTestCase):
    async def test_sections_units_and_summaries_generation_gates(self) -> None:
        ws_id, uid, gen_id, sec_id, item_id = (uuid.uuid4() for _ in range(5))

        def handler(op: str, sql: str, args: tuple[Any, ...]) -> Any:
            if "FROM knowledge_section_summaries" in sql:
                return [
                    {
                        "section_id": sec_id,
                        "item_id": item_id,
                        "summary_text": "Brief retrieval hint",
                        "source_spans": json.dumps([{"char_start": 0, "char_end": 10}]),
                        "fts_score": 1.25,
                    }
                ]
            return []

        conn = _RecordingConn(handler)
        sec_repo = KnowledgeSectionsRepository()
        unit_repo = KnowledgeUnitsRepository()

        # Legacy mode retains active_knowledge_build_id
        await sec_repo.search_active_sections_by_heading_fts(ws_id, uid, "roadmap", conn=conn)
        self.assertIn("i.active_knowledge_build_id = b.id", conn.calls[-1][1])
        self.assertNotIn("knowledge_generation_builds", conn.calls[-1][1])

        # Generation mode checks knowledge_generation_builds and retains deletion/tenant checks
        await sec_repo.search_active_sections_by_heading_fts(
            ws_id, uid, "roadmap", generation_id=gen_id, conn=conn
        )
        sql = conn.calls[-1][1]
        self.assertIn("knowledge_generation_builds kgb", sql)
        self.assertIn("b.state IN ('VALIDATED', 'ACTIVE')", sql)
        self.assertIn("i.deleted_at IS NULL", sql)
        self.assertIn("ksr.deleted_at IS NULL", sql)
        self.assertIn("workspace_members wm", sql)
        self.assertNotIn("i.active_knowledge_build_id = b.id", sql)

        await sec_repo.fetch_active_sections_by_ids(
            ws_id, uid, [sec_id], generation_id=gen_id, conn=conn
        )
        self.assertIn("kgb.generation_id = $4", conn.calls[-1][1])

        summaries = await sec_repo.search_section_summaries_fts(
            ws_id, uid, "hint", generation_id=gen_id, conn=conn
        )
        sum_sql = conn.calls[-1][1]
        self.assertIn("kss.is_retrieval_aid = TRUE", sum_sql)
        self.assertIn("kgb.generation_id = $6", sum_sql)
        self.assertEqual(
            summaries,
            [
                {
                    "section_id": sec_id,
                    "item_id": item_id,
                    "summary_text": "Brief retrieval hint",
                    "source_spans": [{"char_start": 0, "char_end": 10}],
                    "fts_score": 1.25,
                }
            ],
        )

        await unit_repo.search_active_units_fts(
            ws_id, uid, "plan", generation_id=gen_id, conn=conn
        )
        self.assertIn("kgb.generation_id = $7", conn.calls[-1][1])

    async def test_evidence_generation_gates_and_fetch_chunks_by_ids(self) -> None:
        ws_id, uid, gen_id, chunk_id, item_id, ver_id, srid, sec_id, bid = (
            uuid.uuid4() for _ in range(9)
        )

        def handler(op: str, sql: str, args: tuple[Any, ...]) -> Any:
            if "kc.section_heading_path" in sql and "kc.id = ANY($3::uuid[])" in sql:
                return [
                    {
                        "id": chunk_id,
                        "item_id": item_id,
                        "item_version_id": ver_id,
                        "source_revision_id": srid,
                        "section_id": sec_id,
                        "chunk_index": 0,
                        "section_heading_path": '["Intro"]',
                        "exact_text": "Exact",
                        "retrieval_text": "Intro\nExact",
                        "source_spans": "[]",
                        "qdrant_point_id": None,
                        "item_title": "Doc",
                        "source_kind": "note",
                    }
                ]
            if "SELECT knowledge_revision FROM workspaces" in sql:
                return 3
            if "FROM knowledge_source_revisions" in sql:
                return [{"id": srid}]
            if "FROM items i" in sql:
                return [
                    {
                        "id": item_id,
                        "deleted_at": None,
                        "lifecycle_status": "INDEXED",
                        "current_version_id": uuid.uuid4(),
                        "active_knowledge_build_id": uuid.uuid4(),
                        "active_build_state": "ACTIVE",
                    }
                ]
            if "FROM knowledge_chunks kc" in sql:
                return [
                    {
                        "id": chunk_id,
                        "build_id": bid,
                        "item_id": item_id,
                        "item_version_id": ver_id,
                        "source_revision_id": srid,
                        "build_state": "VALIDATED",
                        "item_deleted_at": None,
                        "item_lifecycle_status": "INDEXED",
                        "item_current_version_id": uuid.uuid4(),
                        "item_active_build_id": uuid.uuid4(),
                        "source_deleted_at": None,
                    }
                ]
            if "FROM knowledge_generation_builds kgb" in sql:
                return [
                    {
                        "build_id": bid,
                        "item_id": item_id,
                        "item_version_id": ver_id,
                        "source_revision_id": srid,
                        "build_state": "VALIDATED",
                    }
                ]
            return []

        conn = _RecordingConn(handler)
        repo = KnowledgeEvidenceRepository()

        # Empty chunk_ids short-circuits with zero DB calls
        self.assertEqual(
            await repo.fetch_chunks_by_ids(
                workspace_id=ws_id, user_id=uid, chunk_ids=[], conn=conn
            ),
            [],
        )
        self.assertEqual(len(conn.calls), 0)

        rows = await repo.fetch_chunks_by_ids(
            workspace_id=ws_id,
            user_id=uid,
            chunk_ids=[chunk_id, chunk_id],
            generation_id=gen_id,
            conn=conn,
        )
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["section_heading_path"], ["Intro"])
        self.assertIn("kgb.generation_id = $4", conn.calls[-1][1])

        await repo.search_active_chunks_fts(
            workspace_id=ws_id, user_id=uid, query_text="alpha", generation_id=gen_id, conn=conn
        )
        self.assertIn("kgb.generation_id = $7", conn.calls[-1][1])

        await repo.search_exact_identifiers(
            workspace_id=ws_id, user_id=uid, terms=["SKU-42"], generation_id=gen_id, conn=conn
        )
        self.assertIn("kgb.generation_id = $7", conn.calls[-1][1])

        # Recheck in generation mode succeeds for VALIDATED build present in manifest
        recheck_ok = await repo.recheck_evidence_revisions(
            workspace_id=ws_id,
            user_id=uid,
            evidence_refs=[
                {
                    "source_revision_id": srid,
                    "item_id": item_id,
                    "item_version_id": ver_id,
                    "build_id": bid,
                    "chunk_id": chunk_id,
                }
            ],
            generation_id=gen_id,
            conn=conn,
        )
        self.assertTrue(recheck_ok["valid"], recheck_ok)

        # Recheck in generation mode rejects build/chunk missing from generation manifest
        other_bid = uuid.uuid4()
        recheck_bad = await repo.recheck_evidence_revisions(
            workspace_id=ws_id,
            user_id=uid,
            evidence_refs=[
                {
                    "source_revision_id": srid,
                    "item_id": item_id,
                    "item_version_id": ver_id,
                    "build_id": other_bid,
                    "chunk_id": chunk_id,
                }
            ],
            generation_id=gen_id,
            conn=conn,
        )
        self.assertFalse(recheck_bad["valid"], recheck_bad)
        reasons = {r["reason"] for r in recheck_bad["stale_reasons"]}
        self.assertIn("BUILD_CHANGED", reasons)
        self.assertIn("CHUNK_UNAVAILABLE", reasons)


if __name__ == "__main__":
    unittest.main()
