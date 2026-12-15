"""Stage 8.1 (`P08.S1.GATE`) end-to-end PG 18 + Qdrant hybrid retrieval integration tests."""

from __future__ import annotations

import hashlib
import importlib.util
import math
import os
import sys
import uuid
from collections.abc import AsyncIterator, Mapping, Sequence
from datetime import UTC, datetime
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import asyncpg
import pytest
import pytest_asyncio
from qdrant_client.http import models as qmodels

_TESTS_DIR = Path(__file__).resolve().parent
_SERVICE_ROOT = _TESTS_DIR.parent
_WIKIME_DB_ROOT = _SERVICE_ROOT.parent / "wikime-db"
for _path in (_SERVICE_ROOT, _WIKIME_DB_ROOT, _TESTS_DIR):
    if str(_path) not in sys.path:
        sys.path.insert(0, str(_path))

from app.config import embedding_fingerprint_from_settings, settings
from app.rag.v2_retriever import (
    ROUTE_DENSE_CHUNK,
    ROUTE_EXACT_IDENTIFIER,
    ROUTE_FTS,
    ROUTE_SUMMARY_CHILD_DENSE,
    ROUTE_SUMMARY_CHILD_LEXICAL,
    V2HybridRetriever,
)
from wikime_db import (
    EMBEDDING_DIMENSION,
    QdrantVectorStore,
    VectorPoint,
    close_pool,
    compute_exact_source_sha256,
    create_pool,
    make_v2_build_point_id,
)
from wikime_db.contracts import QueryPlan
from wikime_db.repositories import (
    IngestRepository,
    KnowledgeEvidenceRepository,
)

_DB_MAIN_SPEC = importlib.util.spec_from_file_location(
    "wikime_db_migrate_main",
    _WIKIME_DB_ROOT / "main.py",
)
assert _DB_MAIN_SPEC is not None and _DB_MAIN_SPEC.loader is not None
_DB_MAIN_MODULE = importlib.util.module_from_spec(_DB_MAIN_SPEC)
_DB_MAIN_SPEC.loader.exec_module(_DB_MAIN_MODULE)
DEFAULT_MIGRATIONS_DIR: Path = _DB_MAIN_MODULE.DEFAULT_MIGRATIONS_DIR
run_migrations = _DB_MAIN_MODULE.run_migrations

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


def _basis_vector(
    hot_index: int,
    *,
    weight: float = 1.0,
    dim: int = EMBEDDING_DIMENSION,
) -> list[float]:
    """Return a 2,048-dim orthogonal unit basis vector."""
    vec = [0.0] * dim
    vec[hot_index % dim] = 1.0 if weight >= 0 else -1.0
    return vec


def _weighted_vector(
    weights: Mapping[int, float],
    *,
    dim: int = EMBEDDING_DIMENSION,
) -> list[float]:
    """Return an L2-normalized 2,048-dim vector over deterministic basis indices."""
    vec = [0.0] * dim
    for idx, weight in weights.items():
        vec[idx % dim] = float(weight)
    norm = math.sqrt(sum(v * v for v in vec)) or 1.0
    return [v / norm for v in vec]


def _cosine_similarity(a: Sequence[float], b: Sequence[float]) -> float:
    dot = sum(x * y for x, y in zip(a, b, strict=True))
    norm_a = math.sqrt(sum(x * x for x in a))
    norm_b = math.sqrt(sum(y * y for y in b))
    if norm_a == 0.0 or norm_b == 0.0:
        return 0.0
    return dot / (norm_a * norm_b)


def _matches_condition(payload: dict[str, Any], cond: Any) -> bool:
    key = cond.key
    match = cond.match
    val = payload.get(key)
    if isinstance(match, qmodels.MatchValue):
        return val == match.value
    if isinstance(match, qmodels.MatchAny):
        return val in match.any
    return False


def _matches_filter(payload: dict[str, Any], qfilter: qmodels.Filter | None) -> bool:
    if qfilter is None:
        return True
    for cond in qfilter.must or ():
        if not _matches_condition(payload, cond):
            return False
    for cond in qfilter.must_not or ():
        if _matches_condition(payload, cond):
            return False
    return True


class _InMemoryAsyncQdrantClient:
    """In-memory AsyncQdrantClient double for offline runs when QDRANT_URL is unset."""

    def __init__(self) -> None:
        self.collections: dict[str, dict[str, Any]] = {}
        self.points: dict[str, dict[str, dict[str, Any]]] = {}
        self.payload_indexes: dict[str, list[str]] = {}

    async def collection_exists(self, collection_name: str) -> bool:
        return collection_name in self.collections

    async def create_collection(
        self,
        *,
        collection_name: str,
        vectors_config: Any,
        hnsw_config: Any = None,
    ) -> bool:
        self.collections[collection_name] = {
            "size": vectors_config.size,
            "distance": vectors_config.distance,
        }
        self.points.setdefault(collection_name, {})
        self.payload_indexes.setdefault(collection_name, [])
        return True

    async def get_collection(self, collection_name: str) -> Any:
        cfg = self.collections[collection_name]
        return SimpleNamespace(
            config=SimpleNamespace(
                params=SimpleNamespace(
                    vectors=SimpleNamespace(
                        size=cfg["size"],
                        distance=cfg["distance"],
                    )
                )
            )
        )

    async def create_payload_index(
        self,
        *,
        collection_name: str,
        field_name: str,
        field_schema: Any,
        wait: bool = True,
    ) -> Any:
        indexes = self.payload_indexes.setdefault(collection_name, [])
        if field_name not in indexes:
            indexes.append(field_name)
        return SimpleNamespace(status="completed")

    async def upsert(
        self,
        *,
        collection_name: str,
        points: list[qmodels.PointStruct],
        wait: bool = True,
    ) -> Any:
        store = self.points.setdefault(collection_name, {})
        for pt in points:
            store[str(pt.id)] = {
                "id": str(pt.id),
                "vector": list(pt.vector),
                "payload": dict(pt.payload or {}),
            }
        return SimpleNamespace(status="completed")

    async def set_payload(
        self,
        *,
        collection_name: str,
        payload: dict[str, Any],
        points: Any,
        wait: bool = True,
    ) -> Any:
        store = self.points.get(collection_name, {})
        if isinstance(points, qmodels.FilterSelector):
            for rec in store.values():
                if _matches_filter(rec["payload"], points.filter):
                    rec["payload"].update(payload)
        elif isinstance(points, qmodels.PointIdsList):
            for pid in points.points:
                rec = store.get(str(pid))
                if rec is not None:
                    rec["payload"].update(payload)
        return SimpleNamespace(status="completed")

    async def count(
        self,
        *,
        collection_name: str,
        count_filter: qmodels.Filter | None = None,
        exact: bool = True,
    ) -> Any:
        store = self.points.get(collection_name, {})
        total = sum(
            1 for rec in store.values() if _matches_filter(rec["payload"], count_filter)
        )
        return SimpleNamespace(count=total)

    async def query_points(
        self,
        *,
        collection_name: str,
        query: list[float],
        query_filter: qmodels.Filter | None = None,
        limit: int = 10,
        with_payload: bool = True,
        score_threshold: float | None = None,
    ) -> Any:
        store = self.points.get(collection_name, {})
        scored: list[Any] = []
        for rec in store.values():
            if not _matches_filter(rec["payload"], query_filter):
                continue
            score = _cosine_similarity(query, rec["vector"])
            if score_threshold is not None and score < score_threshold:
                continue
            scored.append(
                SimpleNamespace(
                    id=rec["id"],
                    score=score,
                    payload=dict(rec["payload"]) if with_payload else None,
                )
            )
        scored.sort(key=lambda item: item.score, reverse=True)
        return SimpleNamespace(points=scored[:limit])

    async def delete(
        self,
        *,
        collection_name: str,
        points_selector: Any,
        wait: bool = True,
    ) -> Any:
        store = self.points.get(collection_name, {})
        if isinstance(points_selector, qmodels.FilterSelector):
            to_delete = [
                pid
                for pid, rec in store.items()
                if _matches_filter(rec["payload"], points_selector.filter)
            ]
            for pid in to_delete:
                del store[pid]
        elif isinstance(points_selector, qmodels.PointIdsList):
            for pid in points_selector.points:
                store.pop(str(pid), None)
        return SimpleNamespace(status="completed")

    async def close(self) -> None:
        return None


class _DeterministicBasisEmbedder:
    """EmbeddingModel double mapping query strings to deterministic 2,048-dim vectors."""

    def __init__(self, *, vector_map: Mapping[str, list[float]]) -> None:
        self._vector_map = dict(vector_map)
        self.calls: list[dict[str, Any]] = []

    async def embed_texts(
        self,
        texts: Sequence[str],
        *,
        input_type: str,
        model: str | None = None,
    ) -> list[list[float]]:
        self.calls.append(
            {"texts": list(texts), "input_type": input_type, "model": model}
        )
        return [
            self._vector_map.get(text, _basis_vector(2000 + idx))
            for idx, text in enumerate(texts)
        ]


def _get_test_postgres_url() -> str:
    url = os.getenv("POSTGRES_URL", "").strip()
    if not url:
        if os.getenv("CI"):
            pytest.fail("POSTGRES_URL must be set in CI for Stage 8.1 integration tests.")
        pytest.skip(
            "POSTGRES_URL is not set; skipping Stage 8.1 PG+Qdrant integration tests."
        )
    return url


async def _drop_all_managed_tables(conn: asyncpg.Connection) -> None:
    for table in ALL_MANAGED_TABLES:
        await conn.execute(f"DROP TABLE IF EXISTS {table} CASCADE;")


@pytest_asyncio.fixture
async def clean_pg_url() -> AsyncIterator[str]:
    """Provide a reachable PostgreSQL 18 URL with clean schema before/after each test."""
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
async def db_pool(clean_pg_url: str) -> AsyncIterator[asyncpg.Pool]:
    """Provide a migrated asyncpg pool on a clean PG 18 schema."""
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


@pytest_asyncio.fixture
async def qdrant_store() -> AsyncIterator[QdrantVectorStore]:
    """Provide QdrantVectorStore backed by real Qdrant when QDRANT_URL is set, else in-memory double."""
    qdrant_url = os.getenv("QDRANT_URL", "").strip()
    collection_name = f"wikime_test_p8_hybrid_{uuid.uuid4().hex[:12]}"
    if qdrant_url:
        store = QdrantVectorStore(
            url=qdrant_url,
            collection_name=collection_name,
            dimension=EMBEDDING_DIMENSION,
        )
        await store.ensure_collection()
        try:
            yield store
        finally:
            try:
                await store._client.delete_collection(collection_name=collection_name)
            finally:
                await store.close()
    else:
        fake_client = _InMemoryAsyncQdrantClient()
        store = QdrantVectorStore(
            client=fake_client,
            collection_name=collection_name,
            dimension=EMBEDDING_DIMENSION,
        )
        await store.ensure_collection()
        try:
            yield store
        finally:
            await store.close()


async def _seed_tenant(
    pool: asyncpg.Pool,
    *,
    email: str = "stage8@wikime.dev",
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
            VALUES ($1, 'Stage 8 Tester', CURRENT_TIMESTAMP)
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


async def _create_source_with_assertions(
    repo: KnowledgeEvidenceRepository,
    *,
    tenant: dict[str, uuid.UUID],
    text: str,
    assertion_specs: list[dict[str, Any]],
    metadata: dict[str, Any] | None = None,
    ingested_at: datetime | None = None,
) -> dict[str, Any]:
    ws_id = tenant["workspace_id"]
    uid = tenant["user_id"]
    rev = await repo.create_source_revision(
        workspace_id=ws_id,
        user_id=uid,
        ingest_id=None,
        source_kind="pasted_text",
        exact_text=text,
        exact_sha256=compute_exact_source_sha256(text),
        metadata=metadata or {},
        ingested_at=ingested_at,
    )
    blocks = await repo.insert_blocks(
        source_revision_id=rev["id"],
        workspace_id=ws_id,
        user_id=uid,
        blocks=[
            {
                "block_type": "paragraph",
                "char_start": 0,
                "char_end": len(text),
                "block_text": text,
            }
        ],
    )
    assertions: list[dict[str, Any]] = []
    for idx, spec in enumerate(assertion_specs):
        assertion = await repo.create_assertion(
            source_revision_id=rev["id"],
            workspace_id=ws_id,
            user_id=uid,
            assertion_kind=spec.get("assertion_kind", "fact"),
            assertion_text=spec["assertion_text"],
            subject=spec.get("subject"),
            relation=spec.get("relation"),
            value=spec.get("value"),
            verification_status=spec.get("verification_status", "SUPPORTED"),
            manifest_fingerprint=f"fp:{rev['id']}:{idx}",
        )
        await repo.add_assertion_evidence(
            assertion_id=assertion["id"],
            source_revision_id=rev["id"],
            block_id=blocks[0]["id"],
            workspace_id=ws_id,
            user_id=uid,
            char_start=0,
            char_end=min(len(text), 20),
            quotation=text[: min(len(text), 20)],
        )
        assertions.append(assertion)
    return {"source_revision": rev, "block": blocks[0], "assertions": assertions}


async def _publish_memory_with_chunks(
    pool: asyncpg.Pool,
    repo: KnowledgeEvidenceRepository,
    ingest_repo: IngestRepository,
    *,
    tenant: dict[str, uuid.UUID],
    title: str,
    source: dict[str, Any],
    chunk_specs: list[dict[str, Any]],
    identifier_specs_by_chunk_index: dict[int, list[dict[str, Any]]] | None = None,
    existing_item_id: uuid.UUID | None = None,
    version_number: int = 1,
    expected_prior_version_id: uuid.UUID | None = None,
    expected_prior_build_id: uuid.UUID | None = None,
    canonical_url: str | None = None,
    activate: bool = True,
    now: datetime | None = None,
) -> dict[str, Any]:
    ws_id = tenant["workspace_id"]
    uid = tenant["user_id"]
    oid = tenant["org_id"]
    rev = source["source_revision"]

    draft = await ingest_repo.create_draft(
        workspace_id=ws_id,
        user_id=uid,
        raw_text_input=rev["exact_text"],
        source_revision_id=rev["id"],
    )

    async with pool.acquire() as conn, conn.transaction():
        await conn.execute(
            """
            UPDATE ingest_drafts
            SET status = 'AWAITING_REVIEW',
                proposed_title = $2,
                analyzed_source_revision_id = $3
            WHERE id = $1;
            """,
            draft["id"],
            title,
            rev["id"],
        )
        if existing_item_id is None:
            item_id = await conn.fetchval(
                """
                INSERT INTO items (
                    user_id, org_id, workspace_id, canonical_url, title, summary,
                    status, source_kind, lifecycle_status
                )
                VALUES ($1, $2, $3, $4, $5, 'Summary', 'pending', 'pasted_text', 'INDEXING')
                RETURNING id;
                """,
                uid,
                oid,
                ws_id,
                canonical_url,
                title,
            )
        else:
            item_id = existing_item_id

        version_id = await conn.fetchval(
            """
            INSERT INTO item_versions (
                item_id, workspace_id, user_id, version_number,
                title, summary, extracted_text, status
            )
            VALUES ($1, $2, $3, $4, $5, 'Summary', $6, 'INDEXING')
            RETURNING id;
            """,
            item_id,
            ws_id,
            uid,
            version_number,
            title,
            rev["exact_text"],
        )

    await repo.record_memory_version_sources(
        item_version_id=version_id,
        workspace_id=ws_id,
        user_id=uid,
        sources=[{"source_revision_id": rev["id"], "source_role": "primary"}],
    )

    fp = embedding_fingerprint_from_settings(settings)
    build = await repo.create_index_build(
        item_id=item_id,
        item_version_id=version_id,
        workspace_id=ws_id,
        user_id=uid,
        manifest_fingerprint=hashlib.sha256(
            f"{item_id}:{version_id}:{uuid.uuid4()}".encode()
        ).hexdigest(),
        manifest_json={"embedding": fp.to_manifest_dict()},
        expected_chunk_count=len(chunk_specs),
        embedding_fingerprint=fp.generation_fingerprint,
        generation_label=fp.generation_label,
    )

    chunks_payload = [
        {
            "source_revision_id": spec.get("source_revision_id", rev["id"]),
            "chunk_index": spec.get("chunk_index", idx),
            "section_heading_path": spec.get("section_heading_path", []),
            "exact_text": spec["exact_text"],
            "contextual_prefix": spec.get("contextual_prefix", ""),
            "retrieval_text": spec.get("retrieval_text", spec["exact_text"]),
        }
        for idx, spec in enumerate(chunk_specs)
    ]
    inserted_chunks = await repo.insert_build_chunks(
        build_id=build["id"],
        workspace_id=ws_id,
        user_id=uid,
        chunks=chunks_payload,
    )

    inserted_identifiers: list[dict[str, Any]] = []
    if identifier_specs_by_chunk_index:
        chunk_by_idx = {c["chunk_index"]: c for c in inserted_chunks}
        id_entries: list[dict[str, Any]] = []
        for c_idx, entries in identifier_specs_by_chunk_index.items():
            target_chunk = chunk_by_idx[c_idx]
            for entry in entries:
                id_entries.append(
                    {
                        "chunk_id": target_chunk["id"],
                        "source_revision_id": target_chunk["source_revision_id"],
                        "exact_identifier": entry["exact_identifier"],
                        "folded_identifier": entry.get("folded_identifier")
                        or entry["exact_identifier"].casefold(),
                        "char_start": entry.get("char_start", 0),
                        "char_end": entry.get("char_end", len(entry["exact_identifier"])),
                    }
                )
        if id_entries:
            inserted_identifiers = await repo.insert_chunk_identifiers(
                build_id=build["id"],
                workspace_id=ws_id,
                user_id=uid,
                identifiers=id_entries,
            )

    await repo.transition_build_state(
        build_id=build["id"],
        workspace_id=ws_id,
        user_id=uid,
        to_state="BUILDING",
    )
    build = await repo.transition_build_state(
        build_id=build["id"],
        workspace_id=ws_id,
        user_id=uid,
        to_state="VALIDATED",
    )

    decisions = [
        {"assertion_id": a["id"], "inclusion_status": "INCLUDED"}
        for a in source["assertions"]
    ]
    if not activate:
        if decisions:
            await repo.record_memory_version_assertions(
                item_version_id=version_id,
                workspace_id=ws_id,
                user_id=uid,
                assertions=decisions,
            )
        return {
            "item_id": item_id,
            "version_id": version_id,
            "build": build,
            "draft": draft,
            "chunks": inserted_chunks,
            "identifiers": inserted_identifiers,
            "assertions": source["assertions"],
        }

    ws_rev = await repo.get_workspace_knowledge_revision(workspace_id=ws_id)
    activated = await repo.atomic_activate_version_and_build(
        ingest_id=draft["id"],
        build_id=build["id"],
        item_id=item_id,
        item_version_id=version_id,
        workspace_id=ws_id,
        user_id=uid,
        source_revision_id=rev["id"],
        expected_review_revision=1,
        expected_knowledge_revision=ws_rev,
        expected_prior_version_id=expected_prior_version_id,
        expected_prior_build_id=expected_prior_build_id,
        assertion_decisions=decisions,
        title=title,
        now=now,
    )
    return {
        "item_id": item_id,
        "version_id": version_id,
        "build": activated["build"],
        "draft": draft,
        "chunks": inserted_chunks,
        "identifiers": inserted_identifiers,
        "assertions": source["assertions"],
        "activation": activated,
    }


def _build_chunk_point(
    *,
    tenant: dict[str, uuid.UUID],
    pub: dict[str, Any],
    chunk: dict[str, Any],
    vector: Sequence[float],
    status: str = "INDEXED",
    extra_payload: dict[str, Any] | None = None,
) -> VectorPoint:
    payload = dict(extra_payload or {})
    payload.setdefault("chunk_id", str(chunk["id"]))
    return VectorPoint(
        point_id=make_v2_build_point_id(
            pub["build"]["id"],
            "chunk",
            chunk["source_revision_id"],
            int(chunk["chunk_index"]),
        ),
        item_id=pub["item_id"],
        item_version_id=pub["version_id"],
        workspace_id=tenant["workspace_id"],
        user_id=tenant["user_id"],
        vector_role="chunk",
        chunk_index=int(chunk["chunk_index"]),
        build_id=pub["build"]["id"],
        source_revision_id=chunk["source_revision_id"],
        status=status,
        vector=list(vector),
        payload=payload,
    )


@pytest.mark.asyncio
async def test_v2_hybrid_summary_to_child_final_section_routing(
    db_pool: asyncpg.Pool,
    qdrant_store: QdrantVectorStore,
) -> None:
    """P08.S1.T3 & T4: Summary nominates doc and routes to final section chunk_index=12."""
    repo = KnowledgeEvidenceRepository(db_pool)
    ingest_repo = IngestRepository(db_pool)
    tenant = await _seed_tenant(db_pool, email="summary_route@wikime.dev", org_name="SumOrg")

    # Multi-chunk document (chunks 0..12); target fact lives strictly in chunk_index=12.
    chunk_specs = [
        {
            "chunk_index": idx,
            "exact_text": f"Section {idx}: baseline cluster telemetry and health metrics.",
            "section_heading_path": [f"Section {idx}"],
        }
        for idx in range(12)
    ]
    chunk_specs.append(
        {
            "chunk_index": 12,
            "exact_text": "Maintenance fallback token is ZEBRA_GATE_99.",
            "section_heading_path": ["Appendix", "Maintenance Fallback"],
        }
    )

    src_doc = await _create_source_with_assertions(
        repo,
        tenant=tenant,
        text="\n".join(c["exact_text"] for c in chunk_specs),
        assertion_specs=[{"assertion_text": "Maintenance fallback token is ZEBRA_GATE_99."}],
    )
    pub_doc = await _publish_memory_with_chunks(
        db_pool,
        repo,
        ingest_repo,
        tenant=tenant,
        title="Operations Runbook",
        source=src_doc,
        chunk_specs=chunk_specs,
    )

    # 4 distractor chunks in another active document with higher global dense similarity than chunk 12.
    distractor_specs = [
        {
            "chunk_index": idx,
            "exact_text": f"Distractor note {idx}: unrelated cache warmup schedule.",
        }
        for idx in range(4)
    ]
    src_dist = await _create_source_with_assertions(
        repo,
        tenant=tenant,
        text="\n".join(c["exact_text"] for c in distractor_specs),
        assertion_specs=[{"assertion_text": "Cache warmup runs hourly."}],
    )
    pub_dist = await _publish_memory_with_chunks(
        db_pool,
        repo,
        ingest_repo,
        tenant=tenant,
        title="Cache Notes",
        source=src_dist,
        chunk_specs=distractor_specs,
    )

    # Query vector aligns strongly with basis 0 (summary) and weakly with basis 50 (chunk 12),
    # while distractors align moderately with basis 0 so they crowd out chunk 12 globally.
    query_text = "What is the maintenance fallback procedure?"
    query_vec = _weighted_vector({0: 0.98, 50: 0.12})
    summary_sentinel = "SUMMARY_ONLY_SENTINEL_DO_NOT_EXPOSE"

    points: list[VectorPoint] = [
        VectorPoint(
            point_id=make_v2_build_point_id(
                pub_doc["build"]["id"],
                "summary",
                src_doc["source_revision"]["id"],
                0,
            ),
            item_id=pub_doc["item_id"],
            item_version_id=pub_doc["version_id"],
            workspace_id=tenant["workspace_id"],
            user_id=tenant["user_id"],
            vector_role="summary",
            chunk_index=None,
            build_id=pub_doc["build"]["id"],
            source_revision_id=src_doc["source_revision"]["id"],
            status="INDEXED",
            vector=_basis_vector(0),
            payload={"summary_text": summary_sentinel},
        )
    ]
    for chunk in pub_doc["chunks"]:
        c_idx = int(chunk["chunk_index"])
        vec = (
            _weighted_vector({0: 0.10, 50: 0.99})
            if c_idx == 12
            else _basis_vector(10 + c_idx)
        )
        points.append(_build_chunk_point(tenant=tenant, pub=pub_doc, chunk=chunk, vector=vec))

    for idx, chunk in enumerate(pub_dist["chunks"]):
        points.append(
            _build_chunk_point(
                tenant=tenant,
                pub=pub_dist,
                chunk=chunk,
                vector=_weighted_vector({0: 0.45, 100 + idx: 0.89}),
            )
        )

    await qdrant_store.upsert_version_points(points=points)

    retriever = V2HybridRetriever(
        embedding_model=_DeterministicBasisEmbedder(vector_map={query_text: query_vec}),
        vector_index=qdrant_store,
        evidence_store=repo,
        dense_limit=3,
        child_limit_per_summary=8,
    )
    plan = QueryPlan(
        original_query=query_text,
        standalone_query=query_text,
        intent="lookup",
        retrieval_variants=[query_text],
    )

    result = await retriever.retrieve(
        workspace_id=tenant["workspace_id"],
        user_id=tenant["user_id"],
        plan=plan,
    )

    assert result.candidates, "Expected candidates from summary-to-child routing."
    top = result.candidates[0]
    assert top.chunk_index == 12
    assert "ZEBRA_GATE_99" in top.exact_text
    assert ROUTE_SUMMARY_CHILD_DENSE in top.matched_routes
    assert ROUTE_SUMMARY_CHILD_LEXICAL in top.matched_routes
    assert ROUTE_DENSE_CHUNK not in top.matched_routes
    assert str(pub_doc["version_id"]) in result.diagnostics.summary_routing_doc_ids
    assert result.diagnostics.summary_hits >= 1
    assert result.diagnostics.summary_child_dense_hits >= 1
    for cand in result.candidates:
        assert summary_sentinel not in cand.exact_text
        assert summary_sentinel not in cand.retrieval_text

    # Confirm summary-to-child dense routing alone finds chunk 12 and never maps summary to chunk 0.
    dense_summary_only = V2HybridRetriever(
        embedding_model=_DeterministicBasisEmbedder(vector_map={query_text: query_vec}),
        vector_index=qdrant_store,
        evidence_store=repo,
        dense_limit=3,
        child_limit_per_summary=1,
    )
    res_dense_only = await dense_summary_only.retrieve(
        workspace_id=tenant["workspace_id"],
        user_id=tenant["user_id"],
        plan=plan,
        enable_lexical=False,
        enable_identifier=False,
        enable_summary_routing=True,
    )
    doc_candidates = [
        c for c in res_dense_only.candidates if c.item_version_id == str(pub_doc["version_id"])
    ]
    assert len(doc_candidates) == 1
    assert doc_candidates[0].chunk_index == 12
    assert doc_candidates[0].matched_routes == [
        ROUTE_SUMMARY_CHILD_DENSE,
        ROUTE_SUMMARY_CHILD_LEXICAL,
    ]
    assert ROUTE_DENSE_CHUNK not in doc_candidates[0].matched_routes
    assert str(pub_doc["version_id"]) in res_dense_only.diagnostics.summary_routing_doc_ids


@pytest.mark.asyncio
async def test_v2_hybrid_exact_identifier_hinglish_fts_and_filler_tolerance(
    db_pool: asyncpg.Pool,
    qdrant_store: QdrantVectorStore,
) -> None:
    """P08.S1.T1 & T2: Exact case-sensitive identifier preference + Hinglish FTS with filler tolerance."""
    repo = KnowledgeEvidenceRepository(db_pool)
    ingest_repo = IngestRepository(db_pool)
    tenant = await _seed_tenant(db_pool, email="hinglish@wikime.dev", org_name="HinglishOrg")

    exact_text = (
        "Kal raat worker crash hua kyunki port 6333 band tha; "
        "ERR_ATLAS_LEASE_409 with ATLAS_RETRY_BACKOFF_MS=750."
    )
    src_exact = await _create_source_with_assertions(
        repo,
        tenant=tenant,
        text=exact_text,
        assertion_specs=[{"assertion_text": exact_text}],
    )
    pub_exact = await _publish_memory_with_chunks(
        db_pool,
        repo,
        ingest_repo,
        tenant=tenant,
        title="Worker Incident Log",
        source=src_exact,
        chunk_specs=[{"chunk_index": 0, "exact_text": exact_text}],
        identifier_specs_by_chunk_index={
            0: [
                {"exact_identifier": "ERR_ATLAS_LEASE_409"},
                {"exact_identifier": "ATLAS_RETRY_BACKOFF_MS"},
            ]
        },
    )

    lower_text = "Archive note mentioning err_atlas_lease_409 in legacy configuration."
    src_lower = await _create_source_with_assertions(
        repo,
        tenant=tenant,
        text=lower_text,
        assertion_specs=[{"assertion_text": lower_text}],
    )
    pub_lower = await _publish_memory_with_chunks(
        db_pool,
        repo,
        ingest_repo,
        tenant=tenant,
        title="Legacy Lowercase Note",
        source=src_lower,
        chunk_specs=[{"chunk_index": 0, "exact_text": lower_text}],
        identifier_specs_by_chunk_index={
            0: [
                {
                    "exact_identifier": "err_atlas_lease_409",
                    "folded_identifier": "err_atlas_lease_409",
                }
            ]
        },
    )

    query_text = "please tell me why kal raat worker crash ERR_ATLAS_LEASE_409"
    # Keep dense vectors orthogonal to the query so FTS + exact identifier drive ranking cleanly.
    await qdrant_store.upsert_version_points(
        points=[
            _build_chunk_point(
                tenant=tenant,
                pub=pub_exact,
                chunk=pub_exact["chunks"][0],
                vector=_basis_vector(20),
            ),
            _build_chunk_point(
                tenant=tenant,
                pub=pub_lower,
                chunk=pub_lower["chunks"][0],
                vector=_basis_vector(21),
            ),
        ]
    )

    retriever = V2HybridRetriever(
        embedding_model=_DeterministicBasisEmbedder(
            vector_map={query_text: _basis_vector(22)}
        ),
        vector_index=qdrant_store,
        evidence_store=repo,
    )
    plan = QueryPlan(
        original_query=query_text,
        standalone_query=query_text,
        intent="incident_lookup",
        retrieval_variants=[query_text],
    )

    result = await retriever.retrieve(
        workspace_id=tenant["workspace_id"],
        user_id=tenant["user_id"],
        plan=plan,
    )

    assert result.candidates
    top = result.candidates[0]
    assert top.chunk_id == str(pub_exact["chunks"][0]["id"])
    assert "ERR_ATLAS_LEASE_409" in top.exact_text
    assert "ATLAS_RETRY_BACKOFF_MS=750" in top.exact_text
    assert "Kal raat worker crash hua kyunki port 6333 band tha" in top.exact_text
    assert ROUTE_EXACT_IDENTIFIER in top.matched_routes
    assert ROUTE_FTS in top.matched_routes
    assert top.route_ranks[ROUTE_EXACT_IDENTIFIER] == 1
    assert top.route_ranks[ROUTE_FTS] == 1
    assert "ERR_ATLAS_LEASE_409" in result.diagnostics.exact_terms_used

    lower_cands = [
        c for c in result.candidates if c.chunk_id == str(pub_lower["chunks"][0]["id"])
    ]
    if lower_cands:
        assert top.rrf_score > lower_cands[0].rrf_score

    # Verify secondary identifier lookup also resolves the exact active chunk.
    backoff_res = await retriever.retrieve(
        workspace_id=tenant["workspace_id"],
        user_id=tenant["user_id"],
        query="ATLAS_RETRY_BACKOFF_MS",
    )
    assert backoff_res.candidates
    assert backoff_res.candidates[0].chunk_id == str(pub_exact["chunks"][0]["id"])
    assert ROUTE_EXACT_IDENTIFIER in backoff_res.candidates[0].matched_routes


@pytest.mark.asyncio
async def test_v2_hybrid_rejects_stale_deleted_cross_user_and_recovers_via_overfetch(
    db_pool: asyncpg.Pool,
    qdrant_store: QdrantVectorStore,
) -> None:
    """P08.S1.T5: Drop stale/unactivated/deleted/cross-user Qdrant vectors and recover active chunks via overfetch."""
    repo = KnowledgeEvidenceRepository(db_pool)
    ingest_repo = IngestRepository(db_pool)
    tenant_a = await _seed_tenant(db_pool, email="verify_a@wikime.dev", org_name="VerifyOrgA")
    tenant_b = await _seed_tenant(db_pool, email="verify_b@wikime.dev", org_name="VerifyOrgB")

    # 1. Superseded v1 -> active v2
    src_v1 = await _create_source_with_assertions(
        repo,
        tenant=tenant_a,
        text="Superseded v1 build text.",
        assertion_specs=[{"assertion_text": "Superseded v1 claim."}],
    )
    pub_v1 = await _publish_memory_with_chunks(
        db_pool,
        repo,
        ingest_repo,
        tenant=tenant_a,
        title="Item Primary",
        source=src_v1,
        chunk_specs=[{"chunk_index": 0, "exact_text": "Superseded v1 build text."}],
    )
    src_v2 = await _create_source_with_assertions(
        repo,
        tenant=tenant_a,
        text="Authoritative active v2 alpha evidence.",
        assertion_specs=[{"assertion_text": "Authoritative active v2 alpha claim."}],
    )
    pub_v2 = await _publish_memory_with_chunks(
        db_pool,
        repo,
        ingest_repo,
        tenant=tenant_a,
        title="Item Primary",
        source=src_v2,
        chunk_specs=[{"chunk_index": 0, "exact_text": "Authoritative active v2 alpha evidence."}],
        existing_item_id=pub_v1["item_id"],
        version_number=2,
        expected_prior_version_id=pub_v1["version_id"],
        expected_prior_build_id=pub_v1["build"]["id"],
    )

    # 2. Unactivated VALIDATED build
    src_unactivated = await _create_source_with_assertions(
        repo,
        tenant=tenant_a,
        text="Unactivated build text.",
        assertion_specs=[{"assertion_text": "Unactivated claim."}],
    )
    pub_unactivated = await _publish_memory_with_chunks(
        db_pool,
        repo,
        ingest_repo,
        tenant=tenant_a,
        title="Item Unactivated",
        source=src_unactivated,
        chunk_specs=[{"chunk_index": 0, "exact_text": "Unactivated build text."}],
        activate=False,
    )

    # 3. Soft-deleted source revision
    src_deleted = await _create_source_with_assertions(
        repo,
        tenant=tenant_a,
        text="Soft-deleted source revision text.",
        assertion_specs=[{"assertion_text": "Soft-deleted source claim."}],
    )
    pub_deleted = await _publish_memory_with_chunks(
        db_pool,
        repo,
        ingest_repo,
        tenant=tenant_a,
        title="Item Deleted Source",
        source=src_deleted,
        chunk_specs=[{"chunk_index": 0, "exact_text": "Soft-deleted source revision text."}],
    )
    await repo.mark_source_revision_deleted(
        source_revision_id=src_deleted["source_revision"]["id"],
        workspace_id=tenant_a["workspace_id"],
        user_id=tenant_a["user_id"],
    )

    # 4. Another user's active item
    src_foreign = await _create_source_with_assertions(
        repo,
        tenant=tenant_b,
        text="Foreign user private evidence.",
        assertion_specs=[{"assertion_text": "Foreign user claim."}],
    )
    pub_foreign = await _publish_memory_with_chunks(
        db_pool,
        repo,
        ingest_repo,
        tenant=tenant_b,
        title="Foreign Item",
        source=src_foreign,
        chunk_specs=[{"chunk_index": 0, "exact_text": "Foreign user private evidence."}],
    )

    # 5. Additional active verified chunks for tenant_a recovered via overfetch
    src_extra_1 = await _create_source_with_assertions(
        repo,
        tenant=tenant_a,
        text="Authoritative active beta evidence.",
        assertion_specs=[{"assertion_text": "Authoritative active beta claim."}],
    )
    pub_extra_1 = await _publish_memory_with_chunks(
        db_pool,
        repo,
        ingest_repo,
        tenant=tenant_a,
        title="Item Beta",
        source=src_extra_1,
        chunk_specs=[{"chunk_index": 0, "exact_text": "Authoritative active beta evidence."}],
    )
    src_extra_2 = await _create_source_with_assertions(
        repo,
        tenant=tenant_a,
        text="Authoritative active gamma evidence.",
        assertion_specs=[{"assertion_text": "Authoritative active gamma claim."}],
    )
    pub_extra_2 = await _publish_memory_with_chunks(
        db_pool,
        repo,
        ingest_repo,
        tenant=tenant_a,
        title="Item Gamma",
        source=src_extra_2,
        chunk_specs=[{"chunk_index": 0, "exact_text": "Authoritative active gamma evidence."}],
    )

    poisoned_text = "POISONED_LEAK_TEXT"
    poisoned_payload = {
        "text": poisoned_text,
        "exact_text": poisoned_text,
        "retrieval_text": poisoned_text,
    }
    query_text = "zz_overfetch_probe_query"
    query_vec = _basis_vector(30)

    # All stale/deleted/foreign vectors have status="INDEXED" in Qdrant and higher cosine similarity
    # than the active chunks so initial dense_limit=4 is completely crowded out.
    forged_foreign_point = VectorPoint(
        point_id=uuid.uuid4(),
        item_id=pub_foreign["item_id"],
        item_version_id=pub_foreign["version_id"],
        workspace_id=tenant_a["workspace_id"],
        user_id=tenant_a["user_id"],
        vector_role="chunk",
        chunk_index=0,
        build_id=pub_foreign["build"]["id"],
        source_revision_id=pub_foreign["chunks"][0]["source_revision_id"],
        status="INDEXED",
        vector=_weighted_vector({30: 0.96, 34: 0.28}),
        payload={"chunk_id": str(pub_foreign["chunks"][0]["id"]), **poisoned_payload},
    )

    await qdrant_store.upsert_version_points(
        points=[
            _build_chunk_point(
                tenant=tenant_b,
                pub=pub_foreign,
                chunk=pub_foreign["chunks"][0],
                vector=_weighted_vector({30: 0.995, 31: 0.10}),
                extra_payload=poisoned_payload,
            ),
            _build_chunk_point(
                tenant=tenant_a,
                pub=pub_v1,
                chunk=pub_v1["chunks"][0],
                vector=_weighted_vector({30: 0.99, 32: 0.14}),
                extra_payload=poisoned_payload,
            ),
            _build_chunk_point(
                tenant=tenant_a,
                pub=pub_unactivated,
                chunk=pub_unactivated["chunks"][0],
                vector=_weighted_vector({30: 0.98, 33: 0.20}),
                extra_payload=poisoned_payload,
            ),
            _build_chunk_point(
                tenant=tenant_a,
                pub=pub_deleted,
                chunk=pub_deleted["chunks"][0],
                vector=_weighted_vector({30: 0.97, 35: 0.24}),
                extra_payload=poisoned_payload,
            ),
            forged_foreign_point,
            # Active verified chunks sit at ranks 5..7 behind the 4 stale tenant_a vectors.
            _build_chunk_point(
                tenant=tenant_a,
                pub=pub_v2,
                chunk=pub_v2["chunks"][0],
                vector=_weighted_vector({30: 0.65, 36: 0.76}),
                extra_payload=poisoned_payload,
            ),
            _build_chunk_point(
                tenant=tenant_a,
                pub=pub_extra_1,
                chunk=pub_extra_1["chunks"][0],
                vector=_weighted_vector({30: 0.60, 37: 0.80}),
            ),
            _build_chunk_point(
                tenant=tenant_a,
                pub=pub_extra_2,
                chunk=pub_extra_2["chunks"][0],
                vector=_weighted_vector({30: 0.55, 38: 0.83}),
            ),
        ]
    )

    retriever = V2HybridRetriever(
        embedding_model=_DeterministicBasisEmbedder(vector_map={query_text: query_vec}),
        vector_index=qdrant_store,
        evidence_store=repo,
        dense_limit=4,
        min_verified_target=3,
        overfetch_on_stale=True,
    )

    result = await retriever.retrieve(
        workspace_id=tenant_a["workspace_id"],
        user_id=tenant_a["user_id"],
        query=query_text,
        enable_lexical=False,
        enable_identifier=False,
        enable_summary_routing=False,
    )

    assert result.diagnostics.stale_rejected_count >= 4
    assert result.diagnostics.overfetch_attempted is True
    assert result.diagnostics.overfetch_recovered_count >= 3

    returned_ids = {c.chunk_id for c in result.candidates}
    expected_active_ids = {
        str(pub_v2["chunks"][0]["id"]),
        str(pub_extra_1["chunks"][0]["id"]),
        str(pub_extra_2["chunks"][0]["id"]),
    }
    assert returned_ids == expected_active_ids

    rejected_ids = {
        str(pub_v1["chunks"][0]["id"]),
        str(pub_unactivated["chunks"][0]["id"]),
        str(pub_deleted["chunks"][0]["id"]),
        str(pub_foreign["chunks"][0]["id"]),
    }
    assert returned_ids.isdisjoint(rejected_ids)

    for cand in result.candidates:
        assert poisoned_text not in cand.exact_text
        assert poisoned_text not in cand.retrieval_text
        assert poisoned_text not in cand.chunk_text
        assert poisoned_text not in cand.contextual_prefix
        assert poisoned_text not in cand.title


@pytest.mark.asyncio
async def test_v2_hybrid_historical_time_scope_vs_current_excludes_deleted_sources(
    db_pool: asyncpg.Pool,
    qdrant_store: QdrantVectorStore,
) -> None:
    """P08.S1.T5: time_scope='historical (2025)' returns retained SUPERSEDED assertions while excluding deleted sources."""
    repo = KnowledgeEvidenceRepository(db_pool)
    ingest_repo = IngestRepository(db_pool)
    tenant = await _seed_tenant(db_pool, email="historical@wikime.dev", org_name="HistOrg")

    t1 = datetime(2025, 6, 1, 10, 0, 0, tzinfo=UTC)
    t2 = datetime(2026, 1, 15, 12, 0, 0, tzinfo=UTC)

    src_v1 = await _create_source_with_assertions(
        repo,
        tenant=tenant,
        text="Gateway ERR_404 legacy port was 8080.",
        assertion_specs=[
            {
                "assertion_text": "Gateway ERR_404 legacy port was 8080.",
                "subject": "Gateway ERR_404",
                "relation": "port",
                "value": "8080",
            }
        ],
        metadata={"original_filename": "gateway-v1.md"},
        ingested_at=t1,
    )
    pub_v1 = await _publish_memory_with_chunks(
        db_pool,
        repo,
        ingest_repo,
        tenant=tenant,
        title="Gateway Config",
        source=src_v1,
        chunk_specs=[{"chunk_index": 0, "exact_text": "Gateway ERR_404 legacy port was 8080."}],
        now=t1,
    )
    old_assertion = src_v1["assertions"][0]

    src_v2 = await _create_source_with_assertions(
        repo,
        tenant=tenant,
        text="Gateway ERR_404 current port is 9443.",
        assertion_specs=[
            {
                "assertion_text": "Gateway ERR_404 current port is 9443.",
                "subject": "Gateway ERR_404",
                "relation": "port",
                "value": "9443",
            }
        ],
        metadata={"original_filename": "gateway-v2.md"},
        ingested_at=t2,
    )
    ws_id = tenant["workspace_id"]
    uid = tenant["user_id"]
    draft_v2 = await ingest_repo.create_draft(
        workspace_id=ws_id,
        user_id=uid,
        raw_text_input=src_v2["source_revision"]["exact_text"],
        source_revision_id=src_v2["source_revision"]["id"],
    )
    async with db_pool.acquire() as conn, conn.transaction():
        await conn.execute(
            """
            UPDATE ingest_drafts
            SET status = 'AWAITING_REVIEW',
                proposed_title = 'Gateway Config',
                analyzed_source_revision_id = $2
            WHERE id = $1;
            """,
            draft_v2["id"],
            src_v2["source_revision"]["id"],
        )
        v2_id = await conn.fetchval(
            """
            INSERT INTO item_versions (
                item_id, workspace_id, user_id, version_number,
                title, summary, extracted_text, status
            )
            VALUES ($1, $2, $3, 2, 'Gateway Config', 'Summary', $4, 'INDEXING')
            RETURNING id;
            """,
            pub_v1["item_id"],
            ws_id,
            uid,
            src_v2["source_revision"]["exact_text"],
        )
    await repo.record_memory_version_sources(
        item_version_id=v2_id,
        workspace_id=ws_id,
        user_id=uid,
        sources=[
            {"source_revision_id": src_v1["source_revision"]["id"], "source_role": "primary"},
            {"source_revision_id": src_v2["source_revision"]["id"], "source_role": "correction"},
        ],
    )
    new_assertion = src_v2["assertions"][0]
    await repo.replace_single_assertion(
        previous_item_version_id=pub_v1["version_id"],
        new_item_version_id=v2_id,
        replaced_assertion_id=old_assertion["id"],
        replacement_assertion_id=new_assertion["id"],
        workspace_id=ws_id,
        user_id=uid,
        decision_at=t2,
        now=t2,
    )
    fp_v2 = embedding_fingerprint_from_settings(settings)
    build_v2 = await repo.create_index_build(
        item_id=pub_v1["item_id"],
        item_version_id=v2_id,
        workspace_id=ws_id,
        user_id=uid,
        manifest_fingerprint=hashlib.sha256(b"gateway-v2").hexdigest(),
        manifest_json={"embedding": fp_v2.to_manifest_dict()},
        expected_chunk_count=1,
        embedding_fingerprint=fp_v2.generation_fingerprint,
        generation_label=fp_v2.generation_label,
    )
    v2_chunks = await repo.insert_build_chunks(
        build_id=build_v2["id"],
        workspace_id=ws_id,
        user_id=uid,
        chunks=[
            {
                "source_revision_id": src_v2["source_revision"]["id"],
                "chunk_index": 0,
                "exact_text": src_v2["source_revision"]["exact_text"],
            }
        ],
    )
    await repo.transition_build_state(
        build_id=build_v2["id"], workspace_id=ws_id, user_id=uid, to_state="BUILDING"
    )
    await repo.transition_build_state(
        build_id=build_v2["id"], workspace_id=ws_id, user_id=uid, to_state="VALIDATED"
    )
    ws_rev = await repo.get_workspace_knowledge_revision(workspace_id=ws_id)
    activated_v2 = await repo.atomic_activate_version_and_build(
        ingest_id=draft_v2["id"],
        build_id=build_v2["id"],
        item_id=pub_v1["item_id"],
        item_version_id=v2_id,
        workspace_id=ws_id,
        user_id=uid,
        source_revision_id=src_v2["source_revision"]["id"],
        expected_review_revision=1,
        expected_knowledge_revision=ws_rev,
        expected_prior_version_id=pub_v1["version_id"],
        expected_prior_build_id=pub_v1["build"]["id"],
        assertion_decisions=[
            {
                "assertion_id": old_assertion["id"],
                "inclusion_status": "SUPERSEDED",
                "superseded_by_assertion_id": new_assertion["id"],
                "decision_at": t2,
            },
            {
                "assertion_id": new_assertion["id"],
                "inclusion_status": "INCLUDED",
                "decision_at": t2,
            },
        ],
        title="Gateway Config",
        now=t2,
    )

    # Deleted source revision assertion — MUST remain excluded even under historical scope.
    src_deleted_rev = await _create_source_with_assertions(
        repo,
        tenant=tenant,
        text="Deleted source Gateway ERR_404 port 7777.",
        assertion_specs=[{"assertion_text": "Deleted source Gateway ERR_404 port 7777."}],
    )
    await repo.mark_source_revision_deleted(
        source_revision_id=src_deleted_rev["source_revision"]["id"],
        workspace_id=ws_id,
        user_id=uid,
    )

    pub_v2_ref = {
        "item_id": pub_v1["item_id"],
        "version_id": v2_id,
        "build": activated_v2["build"],
    }
    await qdrant_store.upsert_version_points(
        points=[
            _build_chunk_point(
                tenant=tenant,
                pub=pub_v2_ref,
                chunk=v2_chunks[0],
                vector=_basis_vector(40),
            )
        ]
    )

    current_query = "what is the Gateway ERR_404 port?"
    hist_query = "what was the Gateway ERR_404 port in 2025?"
    retriever = V2HybridRetriever(
        embedding_model=_DeterministicBasisEmbedder(
            vector_map={
                current_query: _basis_vector(40),
                hist_query: _basis_vector(40),
            }
        ),
        vector_index=qdrant_store,
        evidence_store=repo,
    )

    current_plan = QueryPlan(
        original_query=current_query,
        standalone_query="Gateway ERR_404 port",
        intent="lookup",
        exact_terms=["ERR_404"],
        time_scope="current",
        retrieval_variants=[current_query],
    )
    res_current = await retriever.retrieve(
        workspace_id=ws_id,
        user_id=uid,
        plan=current_plan,
    )
    assert res_current.historical_assertions == []
    assert res_current.diagnostics.historical_route_executed is False
    assert res_current.diagnostics.historical_assertions_count == 0
    assert res_current.candidates
    assert "9443" in res_current.candidates[0].exact_text

    hist_plan = QueryPlan(
        original_query=hist_query,
        standalone_query="Gateway ERR_404 port 2025",
        intent="historical_lookup",
        exact_terms=["ERR_404"],
        time_scope="historical (2025)",
        retrieval_variants=[hist_query],
    )
    res_hist = await retriever.retrieve(
        workspace_id=ws_id,
        user_id=uid,
        plan=hist_plan,
    )
    assert res_hist.diagnostics.historical_route_executed is True
    assert res_hist.diagnostics.time_scope == "historical (2025)"
    assert res_hist.diagnostics.historical_assertions_count == len(
        res_hist.historical_assertions
    )

    returned_assertion_ids = {a.assertion_id for a in res_hist.historical_assertions}
    assert str(old_assertion["id"]) in returned_assertion_ids
    assert str(src_deleted_rev["assertions"][0]["id"]) not in returned_assertion_ids

    by_id = {a.assertion_id: a for a in res_hist.historical_assertions}
    sup = by_id[str(old_assertion["id"])]
    assert sup.is_historical is True
    assert sup.assertion_status == "SUPERSEDED"
    assert sup.effective_from is not None
    assert sup.effective_to == t2
    assert sup.created_at is not None
    assert sup.updated_at == t2
    assert sup.superseded_by_assertion_id == str(new_assertion["id"])
    assert sup.source_title == "Gateway Config"
