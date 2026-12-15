"""Integration tests for AssertionConflictRepository (P05.S2.T1 & P05.S2.T4)."""

from __future__ import annotations

import hashlib
import os
import sys
import uuid
from datetime import UTC, datetime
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
    compute_exact_source_sha256,
    create_pool,
)
from wikime_db.repositories import (
    SIMILARITY_DISCLAIMER,
    AssertionConflictRepository,
    IngestRepository,
    KnowledgeEvidenceRepository,
    MemoryRepository,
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


def _sha256(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


async def _seed_tenant(
    pool: asyncpg.Pool, *, email: str = "conflicts@wikime.dev"
) -> dict[str, uuid.UUID]:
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
            VALUES ($1, 'Tester', CURRENT_TIMESTAMP)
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


async def _seed_additional_user(
    pool: asyncpg.Pool, *, workspace_id: uuid.UUID, email: str
) -> uuid.UUID:
    async with pool.acquire() as conn, conn.transaction():
        user_id = await conn.fetchval(
            """
            INSERT INTO users (email, display_name, email_verified_at)
            VALUES ($1, 'Other User', CURRENT_TIMESTAMP)
            RETURNING id;
            """,
            email,
        )
        await conn.execute(
            "INSERT INTO workspace_members (workspace_id, user_id, role) VALUES ($1, $2, 'member');",
            workspace_id,
            user_id,
        )
        return user_id


async def _seed_indexed_item_with_evidence(
    pool: asyncpg.Pool,
    *,
    workspace_id: uuid.UUID,
    user_id: uuid.UUID,
    title: str,
    chunks_spec: list[dict[str, Any]],
    assertions_spec: list[dict[str, Any]],
    normalized_content_hash: str | None = None,
    activate_build: bool = True,
) -> dict[str, Any]:
    """Seed an indexed item, active version, source revision, blocks, assertions, evidence, and build."""
    ev_repo = KnowledgeEvidenceRepository(pool)
    mem_repo = MemoryRepository(pool)

    full_text = "\n\n".join(c["text"] for c in chunks_spec)
    exact_sha = compute_exact_source_sha256(full_text)
    norm_hash = normalized_content_hash or _sha256(
        " ".join(full_text.strip().split()).casefold()
    )

    pub = await mem_repo.publish_item_version(
        workspace_id=workspace_id,
        user_id=user_id,
        title=title,
        summary=f"Summary for {title}",
        extracted_text=full_text,
        normalized_content_hash=norm_hash,
        source_kind="pasted_text",
    )
    item_id = pub["item"]["id"]
    version_id = pub["version"]["id"]

    rev = await ev_repo.create_source_revision(
        workspace_id=workspace_id,
        user_id=user_id,
        source_kind="pasted_text",
        exact_text=full_text,
        exact_sha256=exact_sha,
    )
    await ev_repo.record_memory_version_sources(
        item_version_id=version_id,
        workspace_id=workspace_id,
        user_id=user_id,
        sources=[{"source_revision_id": rev["id"], "source_role": "primary"}],
    )

    # Compute deterministic offsets for each chunk block in full_text.
    block_inputs: list[dict[str, Any]] = []
    chunk_offsets: list[tuple[int, int]] = []
    cursor = 0
    for idx, c in enumerate(chunks_spec):
        start = full_text.index(c["text"], cursor)
        end = start + len(c["text"])
        cursor = end
        chunk_offsets.append((start, end))
        block_inputs.append(
            {
                "block_order": idx,
                "block_type": c.get("block_type", "paragraph"),
                "heading_path": c.get("heading_path", ["Notes"]),
                "char_start": start,
                "char_end": end,
            }
        )
    blocks = await ev_repo.insert_blocks(
        source_revision_id=rev["id"],
        workspace_id=workspace_id,
        user_id=user_id,
        blocks=block_inputs,
    )

    created_assertions: list[dict[str, Any]] = []
    mva_entries: list[dict[str, Any]] = []
    for a_spec in assertions_spec:
        assertion = await ev_repo.create_assertion(
            source_revision_id=rev["id"],
            workspace_id=workspace_id,
            user_id=user_id,
            assertion_kind=a_spec.get("assertion_kind", "fact"),
            assertion_text=a_spec["assertion_text"],
            subject=a_spec.get("subject"),
            relation=a_spec.get("relation"),
            value=a_spec.get("value"),
            polarity=a_spec.get("polarity", "affirmative"),
            conditions=a_spec.get("conditions", ()),
            quantities_and_units=a_spec.get("quantities_and_units", ()),
            attribution=a_spec.get("attribution"),
            explicit_time=a_spec.get("explicit_time"),
            verification_status=a_spec.get("verification_status", "SUPPORTED"),
            manifest_fingerprint="sha256:manifest-test",
        )
        b_idx = a_spec.get("block_index", 0)
        quotation = a_spec.get("quotation") or chunks_spec[b_idx]["text"]
        q_start = full_text.index(quotation, chunk_offsets[b_idx][0])
        q_end = q_start + len(quotation)
        await ev_repo.add_assertion_evidence(
            assertion_id=assertion["id"],
            source_revision_id=rev["id"],
            block_id=blocks[b_idx]["id"],
            workspace_id=workspace_id,
            user_id=user_id,
            char_start=q_start,
            char_end=q_end,
            quotation=quotation,
        )
        created_assertions.append(assertion)
        mva_entries.append(
            {
                "assertion_id": assertion["id"],
                "inclusion_status": a_spec.get("inclusion_status", "INCLUDED"),
            }
        )

    await ev_repo.record_memory_version_assertions(
        item_version_id=version_id,
        workspace_id=workspace_id,
        user_id=user_id,
        assertions=mva_entries,
    )

    build = await ev_repo.create_index_build(
        item_id=item_id,
        item_version_id=version_id,
        workspace_id=workspace_id,
        user_id=user_id,
        manifest_fingerprint="sha256:build-test",
    )
    await ev_repo.transition_build_state(
        build_id=build["id"],
        workspace_id=workspace_id,
        user_id=user_id,
        to_state="BUILDING",
    )
    chunk_rows = await ev_repo.insert_build_chunks(
        build_id=build["id"],
        workspace_id=workspace_id,
        user_id=user_id,
        chunks=[
            {
                "source_revision_id": rev["id"],
                "parent_block_id": blocks[idx]["id"],
                "section_heading_path": c.get("heading_path", ["Notes"]),
                "chunk_index": idx,
                "exact_text": c["text"],
                "retrieval_text": c.get("retrieval_text") or c["text"],
            }
            for idx, c in enumerate(chunks_spec)
        ],
    )

    identifier_entries: list[dict[str, Any]] = []
    for idx, c in enumerate(chunks_spec):
        for ident in c.get("identifiers", ()):
            i_start = full_text.index(ident, chunk_offsets[idx][0])
            identifier_entries.append(
                {
                    "chunk_id": chunk_rows[idx]["id"],
                    "source_revision_id": rev["id"],
                    "exact_identifier": ident,
                    "char_start": i_start,
                    "char_end": i_start + len(ident),
                }
            )
    if identifier_entries:
        await ev_repo.insert_chunk_identifiers(
            build_id=build["id"],
            workspace_id=workspace_id,
            user_id=user_id,
            identifiers=identifier_entries,
        )

    await ev_repo.transition_build_state(
        build_id=build["id"],
        workspace_id=workspace_id,
        user_id=user_id,
        to_state="VALIDATED",
    )
    if activate_build:
        build = await ev_repo.activate_build(
            build_id=build["id"],
            workspace_id=workspace_id,
            user_id=user_id,
        )

    return {
        "item_id": item_id,
        "item_version_id": version_id,
        "source_revision": rev,
        "blocks": blocks,
        "assertions": created_assertions,
        "build": build,
        "chunks": chunk_rows,
        "exact_sha256": exact_sha,
        "normalized_content_hash": norm_hash,
    }


@pytest.mark.asyncio
async def test_long_unrelated_note_contradictory_sentence_in_chunk_3_retrieved(
    db_pool: asyncpg.Pool,
) -> None:
    """A single contradictory sentence buried in chunk 3 of a 12-paragraph gardening note is retrieved."""
    tenant = await _seed_tenant(db_pool)
    repo = AssertionConflictRepository(db_pool)

    gardening_paragraphs = [
        f"Gardening paragraph {idx}: tomato seedlings need morning sunlight, well-drained compost, and regular watering."
        for idx in range(12)
    ]
    chunks_spec = [
        {
            "text": "\n".join(gardening_paragraphs[0:4]),
            "heading_path": ["Gardening", "Spring"],
        },
        {
            "text": "\n".join(gardening_paragraphs[4:8]),
            "heading_path": ["Gardening", "Summer"],
        },
        {
            "text": "\n".join(gardening_paragraphs[8:12]),
            "heading_path": ["Gardening", "Autumn"],
        },
        {
            "text": "Operations addendum: PostgreSQL port INV-8842 is 5433 for primary replicas.",
            "heading_path": ["Infrastructure", "PostgreSQL"],
            "identifiers": ["INV-8842"],
        },
    ]
    assertions_spec = [
        {
            "assertion_text": f"Tomatoes require care step {idx} in the garden.",
            "block_index": idx // 4,
            "quotation": gardening_paragraphs[idx],
        }
        for idx in range(12)
    ]
    # Paraphrased assertion in chunk 3 whose literal assertion_text lacks "PostgreSQL" and "INV-8842",
    # ensuring lexical_chunk + identifier retrieval both resolve chunk 3 back to this exact assertion!
    assertions_spec.append(
        {
            "assertion_text": "The primary database replica listener uses port 5433.",
            "subject": "primary database replica",
            "relation": "uses_port",
            "value": "5433",
            "quantities_and_units": [{"quantity": 5433, "unit": "tcp_port"}],
            "block_index": 3,
            "quotation": "PostgreSQL port INV-8842 is 5433",
        }
    )

    seeded = await _seed_indexed_item_with_evidence(
        db_pool,
        workspace_id=tenant["workspace_id"],
        user_id=tenant["user_id"],
        title="Seasonal Gardening Log",
        chunks_spec=chunks_spec,
        assertions_spec=assertions_spec,
    )
    target_assertion_id = seeded["assertions"][-1]["id"]

    # 1. Identifier candidate retrieval (exact case-sensitive match via knowledge_chunk_identifiers).
    id_hits = await repo.find_active_identifier_candidates(
        workspace_id=tenant["workspace_id"],
        user_id=tenant["user_id"],
        identifiers=["INV-8842"],
    )
    assert id_hits
    assert id_hits[0]["assertion_id"] == target_assertion_id
    assert id_hits[0]["matched_route"] == "identifier"
    assert id_hits[0]["item_version_id"] == seeded["item_version_id"]
    assert id_hits[0]["evidence_excerpts"][0]["heading_path"] == [
        "Infrastructure",
        "PostgreSQL",
    ]
    assert (
        id_hits[0]["evidence_excerpts"][0]["quotation"]
        == "PostgreSQL port INV-8842 is 5433"
    )

    # Case-sensitivity check: lowercase "inv-8842" must NOT match "INV-8842".
    lowercase_hits = await repo.find_active_identifier_candidates(
        workspace_id=tenant["workspace_id"],
        user_id=tenant["user_id"],
        identifiers=["inv-8842"],
    )
    assert lowercase_hits == []

    # 2. Lexical chunk candidate retrieval on contradictory claim text ("5432" vs stored "5433").
    lex_hits = await repo.find_active_lexical_candidates(
        workspace_id=tenant["workspace_id"],
        user_id=tenant["user_id"],
        query_text="PostgreSQL port INV-8842 is 5432",
    )
    assert lex_hits
    assert lex_hits[0]["assertion_id"] == target_assertion_id
    assert lex_hits[0]["matched_route"] == "lexical_chunk"
    assert lex_hits[0]["quantities_and_units"] == [{"quantity": 5433, "unit": "tcp_port"}]

    # 3. Direct assertion lexical hit when query targets the assertion text itself.
    direct_lex = await repo.find_active_lexical_candidates(
        workspace_id=tenant["workspace_id"],
        user_id=tenant["user_id"],
        query_text="primary database replica listener port",
    )
    assert direct_lex
    assert direct_lex[0]["assertion_id"] == target_assertion_id
    assert direct_lex[0]["matched_route"] == "lexical_assertion"


@pytest.mark.asyncio
async def test_filters_out_stale_versions_unverified_excluded_inactive_builds_deleted_and_other_tenants(
    db_pool: asyncpg.Pool,
) -> None:
    """Inactive builds, superseded versions, non-SUPPORTED assertions, EXCLUDED/SUPERSEDED rows, deleted items, and other tenants are never returned."""
    tenant_a = await _seed_tenant(db_pool, email="owner_a@wikime.dev")
    tenant_b = await _seed_tenant(db_pool, email="owner_b@wikime.dev")
    same_ws_other = await _seed_additional_user(
        db_pool, workspace_id=tenant_a["workspace_id"], email="other_a@wikime.dev"
    )
    repo = AssertionConflictRepository(db_pool)
    ev_repo = KnowledgeEvidenceRepository(db_pool)
    mem_repo = MemoryRepository(db_pool)

    # Item 1: v1 superseded by v2; v2 contains SUPPORTED+INCLUDED, NOT_SUPPORTED, PENDING, EXCLUDED, SUPERSEDED.
    v1_text = "Legacy gateway token GWT-OLD-111 uses port 7001."
    pub_v1 = await mem_repo.publish_item_version(
        workspace_id=tenant_a["workspace_id"],
        user_id=tenant_a["user_id"],
        title="Gateway Config",
        summary="v1",
        extracted_text=v1_text,
    )
    item1_id = pub_v1["item"]["id"]
    rev_v1 = await ev_repo.create_source_revision(
        workspace_id=tenant_a["workspace_id"],
        user_id=tenant_a["user_id"],
        source_kind="pasted_text",
        exact_text=v1_text,
        exact_sha256=compute_exact_source_sha256(v1_text),
    )
    b_v1 = await ev_repo.insert_blocks(
        source_revision_id=rev_v1["id"],
        workspace_id=tenant_a["workspace_id"],
        user_id=tenant_a["user_id"],
        blocks=[
            {
                "block_order": 0,
                "block_type": "paragraph",
                "heading_path": ["Gateway"],
                "char_start": 0,
                "char_end": len(v1_text),
            }
        ],
    )
    a_v1 = await ev_repo.create_assertion(
        source_revision_id=rev_v1["id"],
        workspace_id=tenant_a["workspace_id"],
        user_id=tenant_a["user_id"],
        assertion_kind="fact",
        assertion_text=v1_text,
        verification_status="SUPPORTED",
        manifest_fingerprint="sha256:v1",
    )
    await ev_repo.add_assertion_evidence(
        assertion_id=a_v1["id"],
        source_revision_id=rev_v1["id"],
        block_id=b_v1[0]["id"],
        workspace_id=tenant_a["workspace_id"],
        user_id=tenant_a["user_id"],
        char_start=0,
        char_end=len(v1_text),
        quotation=v1_text,
    )
    await ev_repo.record_memory_version_assertions(
        item_version_id=pub_v1["version"]["id"],
        workspace_id=tenant_a["workspace_id"],
        user_id=tenant_a["user_id"],
        assertions=[{"assertion_id": a_v1["id"], "inclusion_status": "INCLUDED"}],
    )

    # Publish v2 on item1 so v1 becomes superseded.
    v2_text = (
        "Active gateway token GWT-CUR-222 uses port 7443.\n"
        "Pending claim GWT-CUR-222 needs review.\n"
        "Unsupported claim GWT-CUR-222 hallucination.\n"
        "Excluded claim GWT-CUR-222 disabled.\n"
        "Superseded claim GWT-CUR-222 replaced."
    )
    pub_v2 = await mem_repo.publish_item_version(
        workspace_id=tenant_a["workspace_id"],
        user_id=tenant_a["user_id"],
        target_item_id=item1_id,
        title="Gateway Config v2",
        summary="v2",
        extracted_text=v2_text,
        normalized_content_hash=_sha256("gateway-v2"),
    )
    v2_id = pub_v2["version"]["id"]
    rev_v2 = await ev_repo.create_source_revision(
        workspace_id=tenant_a["workspace_id"],
        user_id=tenant_a["user_id"],
        source_kind="pasted_text",
        exact_text=v2_text,
        exact_sha256=compute_exact_source_sha256(v2_text),
    )
    b_v2 = await ev_repo.insert_blocks(
        source_revision_id=rev_v2["id"],
        workspace_id=tenant_a["workspace_id"],
        user_id=tenant_a["user_id"],
        blocks=[
            {
                "block_order": 0,
                "block_type": "paragraph",
                "heading_path": ["Gateway", "v2"],
                "char_start": 0,
                "char_end": len(v2_text),
            }
        ],
    )
    a_v2_specs = [
        ("Active gateway token GWT-CUR-222 uses port 7443.", "SUPPORTED", "INCLUDED"),
        ("Pending claim GWT-CUR-222 needs review.", "PENDING", "INCLUDED"),
        ("Unsupported claim GWT-CUR-222 hallucination.", "NOT_SUPPORTED", "INCLUDED"),
        ("Excluded claim GWT-CUR-222 disabled.", "SUPPORTED", "EXCLUDED"),
        ("Superseded claim GWT-CUR-222 replaced.", "SUPPORTED", "SUPERSEDED"),
    ]
    a_v2_ids: dict[str, uuid.UUID] = {}
    mva_v2: list[dict[str, Any]] = []
    for text_line, ver_status, inc_status in a_v2_specs:
        a = await ev_repo.create_assertion(
            source_revision_id=rev_v2["id"],
            workspace_id=tenant_a["workspace_id"],
            user_id=tenant_a["user_id"],
            assertion_kind="fact",
            assertion_text=text_line,
            verification_status=ver_status,
            manifest_fingerprint="sha256:v2",
        )
        start = v2_text.index(text_line)
        await ev_repo.add_assertion_evidence(
            assertion_id=a["id"],
            source_revision_id=rev_v2["id"],
            block_id=b_v2[0]["id"],
            workspace_id=tenant_a["workspace_id"],
            user_id=tenant_a["user_id"],
            char_start=start,
            char_end=start + len(text_line),
            quotation=text_line,
        )
        a_v2_ids[f"{ver_status}:{inc_status}"] = a["id"]
        mva_v2.append({"assertion_id": a["id"], "inclusion_status": inc_status})

    await ev_repo.record_memory_version_assertions(
        item_version_id=v2_id,
        workspace_id=tenant_a["workspace_id"],
        user_id=tenant_a["user_id"],
        assertions=mva_v2,
    )

    # Active build for v2.
    build_active = await ev_repo.create_index_build(
        item_id=item1_id,
        item_version_id=v2_id,
        workspace_id=tenant_a["workspace_id"],
        user_id=tenant_a["user_id"],
        manifest_fingerprint="sha256:b-active",
    )
    await ev_repo.transition_build_state(
        build_id=build_active["id"],
        workspace_id=tenant_a["workspace_id"],
        user_id=tenant_a["user_id"],
        to_state="BUILDING",
    )
    ch_active = await ev_repo.insert_build_chunks(
        build_id=build_active["id"],
        workspace_id=tenant_a["workspace_id"],
        user_id=tenant_a["user_id"],
        chunks=[
            {
                "source_revision_id": rev_v2["id"],
                "parent_block_id": b_v2[0]["id"],
                "chunk_index": 0,
                "exact_text": v2_text,
                "retrieval_text": v2_text,
            }
        ],
    )
    ident_pos = v2_text.index("GWT-CUR-222")
    await ev_repo.insert_chunk_identifiers(
        build_id=build_active["id"],
        workspace_id=tenant_a["workspace_id"],
        user_id=tenant_a["user_id"],
        identifiers=[
            {
                "chunk_id": ch_active[0]["id"],
                "source_revision_id": rev_v2["id"],
                "exact_identifier": "GWT-CUR-222",
                "char_start": ident_pos,
                "char_end": ident_pos + len("GWT-CUR-222"),
            }
        ],
    )
    await ev_repo.transition_build_state(
        build_id=build_active["id"],
        workspace_id=tenant_a["workspace_id"],
        user_id=tenant_a["user_id"],
        to_state="VALIDATED",
    )
    await ev_repo.activate_build(
        build_id=build_active["id"],
        workspace_id=tenant_a["workspace_id"],
        user_id=tenant_a["user_id"],
    )

    # Inactive BUILDING build on item1 with a phantom identifier "GWT-STALE-BUILD" (must never match!).
    build_stale = await ev_repo.create_index_build(
        item_id=item1_id,
        item_version_id=v2_id,
        workspace_id=tenant_a["workspace_id"],
        user_id=tenant_a["user_id"],
        manifest_fingerprint="sha256:b-stale",
    )
    await ev_repo.transition_build_state(
        build_id=build_stale["id"],
        workspace_id=tenant_a["workspace_id"],
        user_id=tenant_a["user_id"],
        to_state="BUILDING",
    )
    ch_stale = await ev_repo.insert_build_chunks(
        build_id=build_stale["id"],
        workspace_id=tenant_a["workspace_id"],
        user_id=tenant_a["user_id"],
        chunks=[
            {
                "source_revision_id": rev_v2["id"],
                "chunk_index": 0,
                "exact_text": "GWT-STALE-BUILD phantom chunk",
                "retrieval_text": "GWT-STALE-BUILD phantom chunk",
            }
        ],
    )
    await ev_repo.insert_chunk_identifiers(
        build_id=build_stale["id"],
        workspace_id=tenant_a["workspace_id"],
        user_id=tenant_a["user_id"],
        identifiers=[
            {
                "chunk_id": ch_stale[0]["id"],
                "source_revision_id": rev_v2["id"],
                "exact_identifier": "GWT-STALE-BUILD",
                "char_start": 0,
                "char_end": 15,
            }
        ],
    )

    # Deleted item must never return.
    deleted_item = await _seed_indexed_item_with_evidence(
        db_pool,
        workspace_id=tenant_a["workspace_id"],
        user_id=tenant_a["user_id"],
        title="Deleted Item",
        chunks_spec=[
            {
                "text": "Deleted item contains GWT-CUR-222 and GWT-DELETED-999.",
                "identifiers": ["GWT-CUR-222", "GWT-DELETED-999"],
            }
        ],
        assertions_spec=[
            {"assertion_text": "Deleted item assertion GWT-CUR-222 GWT-DELETED-999."}
        ],
    )
    async with db_pool.acquire() as conn:
        await conn.execute(
            "UPDATE items SET deleted_at = CURRENT_TIMESTAMP WHERE id = $1;",
            deleted_item["item_id"],
        )

    # Verify only the single SUPPORTED+INCLUDED assertion from active v2 is returned.
    expected_id = a_v2_ids["SUPPORTED:INCLUDED"]
    for candidates in (
        await repo.find_active_identifier_candidates(
            workspace_id=tenant_a["workspace_id"],
            user_id=tenant_a["user_id"],
            identifiers=["GWT-CUR-222"],
        ),
        await repo.find_active_lexical_candidates(
            workspace_id=tenant_a["workspace_id"],
            user_id=tenant_a["user_id"],
            query_text="GWT-CUR-222",
        ),
        await repo.get_active_assertions_for_items(
            workspace_id=tenant_a["workspace_id"],
            user_id=tenant_a["user_id"],
            item_ids=[item1_id, deleted_item["item_id"]],
        ),
    ):
        assert [c["assertion_id"] for c in candidates] == [expected_id]

    # Superseded v1, inactive build phantom, and deleted item assertions must never appear.
    assert (
        await repo.find_active_identifier_candidates(
            workspace_id=tenant_a["workspace_id"],
            user_id=tenant_a["user_id"],
            identifiers=["GWT-OLD-111", "GWT-STALE-BUILD", "GWT-DELETED-999"],
        )
        == []
    )
    assert (
        await repo.find_active_lexical_candidates(
            workspace_id=tenant_a["workspace_id"],
            user_id=tenant_a["user_id"],
            query_text="GWT-STALE-BUILD",
        )
        == []
    )

    # exclude_item_ids excludes item1.
    assert (
        await repo.find_active_identifier_candidates(
            workspace_id=tenant_a["workspace_id"],
            user_id=tenant_a["user_id"],
            identifiers=["GWT-CUR-222"],
            exclude_item_ids=[item1_id],
        )
        == []
    )

    # Cross-tenant and same-workspace other-user isolation.
    for foreign_ws, foreign_uid in (
        (tenant_b["workspace_id"], tenant_b["user_id"]),
        (tenant_a["workspace_id"], same_ws_other),
    ):
        assert (
            await repo.find_active_identifier_candidates(
                workspace_id=foreign_ws,
                user_id=foreign_uid,
                identifiers=["GWT-CUR-222"],
            )
            == []
        )
        assert (
            await repo.find_active_lexical_candidates(
                workspace_id=foreign_ws,
                user_id=foreign_uid,
                query_text="GWT-CUR-222",
            )
            == []
        )
        assert (
            await repo.get_active_assertions_for_items(
                workspace_id=foreign_ws,
                user_id=foreign_uid,
                item_ids=[item1_id],
            )
            == []
        )


@pytest.mark.asyncio
async def test_exact_hash_and_union_candidate_deduplication(
    db_pool: asyncpg.Pool,
) -> None:
    """Exact SHA-256 / content hash matches retrieve active assertions and union merges routes."""
    tenant = await _seed_tenant(db_pool)
    repo = AssertionConflictRepository(db_pool)

    seeded = await _seed_indexed_item_with_evidence(
        db_pool,
        workspace_id=tenant["workspace_id"],
        user_id=tenant["user_id"],
        title="Redis Cluster Policy",
        chunks_spec=[
            {
                "text": "Redis cluster endpoint REDIS-PROD-01 requires TLS on port 6380.",
                "heading_path": ["Infra", "Redis"],
                "identifiers": ["REDIS-PROD-01"],
            }
        ],
        assertions_spec=[
            {
                "assertion_text": "Redis cluster REDIS-PROD-01 requires TLS on port 6380.",
                "subject": "REDIS-PROD-01",
                "relation": "requires_port",
                "value": "6380",
                "quotation": "Redis cluster endpoint REDIS-PROD-01 requires TLS on port 6380.",
            }
        ],
    )
    aid = seeded["assertions"][0]["id"]

    sha_hits = await repo.find_active_exact_hash_candidates(
        workspace_id=tenant["workspace_id"],
        user_id=tenant["user_id"],
        exact_sha256s=[seeded["exact_sha256"]],
    )
    assert len(sha_hits) == 1
    assert sha_hits[0]["assertion_id"] == aid
    assert sha_hits[0]["matched_route"] == "exact_hash"
    assert sha_hits[0]["exact_sha256"] == seeded["exact_sha256"]
    assert sha_hits[0]["evidence_excerpts"][0]["heading_path"] == ["Infra", "Redis"]

    norm_hits = await repo.find_active_exact_hash_candidates(
        workspace_id=tenant["workspace_id"],
        user_id=tenant["user_id"],
        normalized_content_hash=seeded["normalized_content_hash"],
    )
    assert [h["assertion_id"] for h in norm_hits] == [aid]

    unioned = await repo.find_all_candidate_assertions(
        workspace_id=tenant["workspace_id"],
        user_id=tenant["user_id"],
        exact_sha256s=[seeded["exact_sha256"]],
        identifiers=["REDIS-PROD-01"],
        query_text="Redis cluster REDIS-PROD-01 TLS",
        extra_item_ids=[seeded["item_id"]],
    )
    assert len(unioned) == 1
    assert unioned[0]["assertion_id"] == aid
    assert unioned[0]["matched_route"] == "exact_hash"
    assert unioned[0]["matched_routes"] == [
        "exact_hash",
        "identifier",
        "lexical_assertion",
        "dense_item",
    ]


@pytest.mark.asyncio
async def test_persist_relationship_outcome_idempotency_and_mandatory_conflicts(
    db_pool: asyncpg.Pool,
) -> None:
    """Mandatory CONTRADICTORY/DUPLICATE persist to both tables idempotently; non-mandatory skips conflicts."""
    tenant = await _seed_tenant(db_pool)
    other_tenant = await _seed_tenant(db_pool, email="other_rel@wikime.dev")
    repo = AssertionConflictRepository(db_pool)
    ev_repo = KnowledgeEvidenceRepository(db_pool)
    ingest_repo = IngestRepository(db_pool)

    existing = await _seed_indexed_item_with_evidence(
        db_pool,
        workspace_id=tenant["workspace_id"],
        user_id=tenant["user_id"],
        title="Postgres Port",
        chunks_spec=[{"text": "PostgreSQL port INV-8842 is 5433."}],
        assertions_spec=[
            {"assertion_text": "PostgreSQL port INV-8842 is 5433."},
        ],
    )
    existing_aid = existing["assertions"][0]["id"]

    draft = await ingest_repo.create_draft(
        workspace_id=tenant["workspace_id"],
        user_id=tenant["user_id"],
        raw_text_input="PostgreSQL port INV-8842 is 5432.",
    )
    inc_rev = await ev_repo.create_source_revision(
        workspace_id=tenant["workspace_id"],
        user_id=tenant["user_id"],
        ingest_id=draft["id"],
        source_kind="pasted_text",
        exact_text="PostgreSQL port INV-8842 is 5432.\nBackup runs at 02:00 UTC.",
        exact_sha256=compute_exact_source_sha256(
            "PostgreSQL port INV-8842 is 5432.\nBackup runs at 02:00 UTC."
        ),
    )
    inc_contra = await ev_repo.create_assertion(
        source_revision_id=inc_rev["id"],
        workspace_id=tenant["workspace_id"],
        user_id=tenant["user_id"],
        assertion_kind="fact",
        assertion_text="PostgreSQL port INV-8842 is 5432.",
        manifest_fingerprint="sha256:inc1",
    )
    inc_comp = await ev_repo.create_assertion(
        source_revision_id=inc_rev["id"],
        workspace_id=tenant["workspace_id"],
        user_id=tenant["user_id"],
        assertion_kind="fact",
        assertion_text="Backup runs at 02:00 UTC.",
        manifest_fingerprint="sha256:inc2",
    )

    with pytest.raises(ValueError, match="Unsupported relationship_type"):
        await repo.persist_relationship_outcome(
            workspace_id=tenant["workspace_id"],
            user_id=tenant["user_id"],
            incoming_assertion_id=inc_contra["id"],
            existing_assertion_id=existing_aid,
            relationship_type="INVALID_REL",
            evidence_assertion_ids=[existing_aid],
            explanation="Invalid",
            requires_resolution=True,
        )

    with pytest.raises(ValueError, match="must differ"):
        await repo.persist_relationship_outcome(
            workspace_id=tenant["workspace_id"],
            user_id=tenant["user_id"],
            incoming_assertion_id=existing_aid,
            existing_assertion_id=existing_aid,
            relationship_type="DUPLICATE",
            evidence_assertion_ids=[existing_aid],
            explanation="Self",
            requires_resolution=True,
        )

    # 1. Persist mandatory CONTRADICTORY relationship + conflict, then retry.
    now1 = datetime(2026, 12, 14, 10, 0, 0, tzinfo=UTC)
    rel_1 = await repo.persist_relationship_outcome(
        workspace_id=tenant["workspace_id"],
        user_id=tenant["user_id"],
        incoming_assertion_id=inc_contra["id"],
        existing_assertion_id=existing_aid,
        relationship_type="CONTRADICTORY",
        evidence_assertion_ids=[inc_contra["id"], existing_aid],
        explanation="Port 5432 conflicts with stored port 5433 for INV-8842.",
        requires_resolution=True,
        similarity_score=0.94,
        ingest_id=draft["id"],
        existing_item_id=existing["item_id"],
        existing_version_id=existing["item_version_id"],
        review_revision=1,
        now=now1,
    )
    assert rel_1["relationship_type"] == "CONTRADICTORY"
    assert rel_1["requires_resolution"] is True
    assert rel_1["conflict_id"] is not None
    assert rel_1["conflict"]["match_kind"] == "ASSERTION_CONTRADICTION"
    assert rel_1["conflict"]["claim_comparison"]["relationship_id"] == str(rel_1["id"])
    assert rel_1["conflict"]["claim_comparison"]["relationship_type"] == "CONTRADICTORY"
    assert rel_1["conflict"]["claim_comparison"]["similarity_score"] == pytest.approx(0.94)
    assert (
        rel_1["conflict"]["claim_comparison"]["similarity_disclaimer"]
        == SIMILARITY_DISCLAIMER
    )

    # Retry with updated explanation must reuse the same relationship & conflict rows.
    rel_1_retry = await repo.persist_relationship_outcome(
        workspace_id=tenant["workspace_id"],
        user_id=tenant["user_id"],
        incoming_assertion_id=inc_contra["id"],
        existing_assertion_id=existing_aid,
        relationship_type="CONTRADICTORY",
        evidence_assertion_ids=[inc_contra["id"], existing_aid],
        explanation="Updated retry explanation: 5432 vs 5433.",
        requires_resolution=True,
        similarity_score=0.95,
        ingest_id=draft["id"],
        existing_item_id=existing["item_id"],
        existing_version_id=existing["item_version_id"],
        review_revision=1,
    )
    assert rel_1_retry["id"] == rel_1["id"]
    assert rel_1_retry["conflict_id"] == rel_1["conflict_id"]
    assert rel_1_retry["explanation"] == "Updated retry explanation: 5432 vs 5433."

    # 2. Persist COMPLEMENTARY with requires_resolution=False -> no conflict row created.
    rel_2 = await repo.persist_relationship_outcome(
        workspace_id=tenant["workspace_id"],
        user_id=tenant["user_id"],
        incoming_assertion_id=inc_comp["id"],
        existing_assertion_id=existing_aid,
        relationship_type="COMPLEMENTARY",
        evidence_assertion_ids=[existing_aid],
        explanation="Backup schedule complements database port configuration.",
        requires_resolution=False,
        similarity_score=0.42,
        ingest_id=draft["id"],
        existing_item_id=existing["item_id"],
        existing_version_id=existing["item_version_id"],
    )
    assert rel_2["relationship_type"] == "COMPLEMENTARY"
    assert rel_2["requires_resolution"] is False
    assert rel_2["conflict_id"] is None
    assert rel_2["conflict"] is None

    # 3. Persist mandatory DUPLICATE -> creates conflict row without duplicates on retry.
    rel_3 = await repo.persist_relationship_outcome(
        workspace_id=tenant["workspace_id"],
        user_id=tenant["user_id"],
        incoming_assertion_id=inc_comp["id"],
        existing_assertion_id=existing_aid,
        relationship_type="DUPLICATE",
        evidence_assertion_ids=[existing_aid],
        explanation="Exact duplicate assertion.",
        requires_resolution=True,
        similarity_score=1.0,
        ingest_id=draft["id"],
        existing_item_id=existing["item_id"],
        existing_version_id=existing["item_version_id"],
    )
    assert rel_3["conflict"] is not None
    assert rel_3["conflict"]["match_kind"] == "ASSERTION_DUPLICATE"

    async with db_pool.acquire() as conn:
        rel_count = await conn.fetchval(
            "SELECT COUNT(*) FROM assertion_relationships WHERE workspace_id = $1;",
            tenant["workspace_id"],
        )
        conflict_count = await conn.fetchval(
            "SELECT COUNT(*) FROM conflicts WHERE workspace_id = $1;",
            tenant["workspace_id"],
        )
    assert rel_count == 3
    assert conflict_count == 2

    # 4. list_relationships_for_assertions returns scoped relationships in order.
    listed = await repo.list_relationships_for_assertions(
        workspace_id=tenant["workspace_id"],
        user_id=tenant["user_id"],
        incoming_assertion_ids=[inc_contra["id"], inc_comp["id"]],
    )
    assert [r["id"] for r in listed] == [rel_1["id"], rel_2["id"], rel_3["id"]]
    assert (
        await repo.list_relationships_for_assertions(
            workspace_id=other_tenant["workspace_id"],
            user_id=other_tenant["user_id"],
            incoming_assertion_ids=[inc_contra["id"], inc_comp["id"]],
        )
        == []
    )
