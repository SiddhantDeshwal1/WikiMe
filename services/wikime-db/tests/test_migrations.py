"""Integration tests for wikime-db migrations and idempotent owner seeding."""

from __future__ import annotations

import asyncio
import hashlib
import os
import sys
import uuid
from pathlib import Path

import asyncpg
import pytest
import pytest_asyncio

DB_SERVICE_DIR = Path(__file__).resolve().parents[1]
if str(DB_SERVICE_DIR) not in sys.path:
    sys.path.insert(0, str(DB_SERVICE_DIR))

from main import (
    DEFAULT_MIGRATIONS_DIR,
    run_migrations,
    run_seed_owner,
)

SAMPLE_ARGON2ID_HASH_A = (
    "$argon2id$v=19$m=65536,t=3,p=4$c29tZXNhbHQxMjM0NTY$AAAAAAAAAAAAAAAAAAAAAA"
)
SAMPLE_ARGON2ID_HASH_B = (
    "$argon2id$v=19$m=65536,t=3,p=4$b3RoZXJzYWx0Nzg5MA$BBBBBBBBBBBBBBBBBBBBBB"
)

ALL_MANAGED_TABLES = (
    "schema_migrations",
    "workspace_generation_routes",
    "knowledge_generation_builds",
    "knowledge_generations",
    "knowledge_section_summaries",
    "knowledge_units",
    "knowledge_sections",
    "ingest_batches",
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
            pytest.fail(
                "POSTGRES_URL must be set in CI to run database migration tests."
            )
        pytest.skip("POSTGRES_URL is not set; skipping PostgreSQL migration tests.")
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
        cleanup_conn = await asyncpg.connect(postgres_url, timeout=5.0)
        try:
            await _drop_all_managed_tables(cleanup_conn)
        finally:
            await cleanup_conn.close()


@pytest.mark.asyncio
async def test_run_migrations_applies_initial_schema_and_records_version(
    clean_pg_url: str,
) -> None:
    """Running migrations on an empty database applies 0001..0003 and records checksums."""
    applied = await run_migrations(
        clean_pg_url,
        migrations_dir=DEFAULT_MIGRATIONS_DIR,
        max_retries=2,
        retry_delay_seconds=0.1,
    )

    assert applied == [
        "0001_initial_auth_schema.sql",
        "0002_signup_oauth_and_outbox.sql",
        "0003_outbox_worker_lease_and_delivery.sql",
        "0004_knowledge_ingestion_and_recall.sql",
        "0005_user_preferences_and_token_usage.sql",
        "0006_token_usage_windows.sql",
        "0007_v2_source_evidence_and_builds.sql",
        "0008_v2_tag_sync_and_access.sql",
        "0009_v2_embedding_generations.sql",
        "0010_neon_sleep_webhook_inbox_and_email_reconcile.sql",
        "0011_v1_049_chat_ingest_preferences.sql",
        "0012_knowledge_sections_and_parity.sql",
        "0013_ingestion_three_layer_model.sql",
        "0014_generation_manifest.sql",
    ]

    conn = await asyncpg.connect(clean_pg_url)
    try:
        for filename in (
            "0001_initial_auth_schema.sql",
            "0002_signup_oauth_and_outbox.sql",
            "0003_outbox_worker_lease_and_delivery.sql",
            "0004_knowledge_ingestion_and_recall.sql",
            "0005_user_preferences_and_token_usage.sql",
            "0006_token_usage_windows.sql",
            "0007_v2_source_evidence_and_builds.sql",
            "0008_v2_tag_sync_and_access.sql",
            "0009_v2_embedding_generations.sql",
            "0010_neon_sleep_webhook_inbox_and_email_reconcile.sql",
            "0011_v1_049_chat_ingest_preferences.sql",
            "0012_knowledge_sections_and_parity.sql",
            "0013_ingestion_three_layer_model.sql",
            "0014_generation_manifest.sql",
        "0012_knowledge_sections_and_parity.sql",
        "0013_ingestion_three_layer_model.sql",
        ):
            migration_sql = (DEFAULT_MIGRATIONS_DIR / filename).read_text(
                encoding="utf-8"
            )
            expected_checksum = hashlib.sha256(
                migration_sql.encode("utf-8")
            ).hexdigest()
            recorded = await conn.fetchrow(
                "SELECT version, checksum FROM schema_migrations WHERE version = $1;",
                filename,
            )
            assert recorded is not None
            assert recorded["checksum"] == expected_checksum

        tables = await conn.fetch(
            """
            SELECT tablename
            FROM pg_tables
            WHERE schemaname = 'public';
            """
        )
        table_names = {row["tablename"] for row in tables}
        assert {
            "schema_migrations",
            "organizations",
            "workspaces",
            "users",
            "user_credentials",
            "workspace_members",
            "refresh_sessions",
            "items",
            "audit_logs",
            "signup_challenges",
            "oauth_identities",
            "oauth_states",
            "auth_exchange_codes",
            "email_outbox",
            "email_webhook_inbox",
            "item_versions",
            "ingest_drafts",
            "upload_sources",
            "memory_chunks",
            "knowledge_jobs",
            "conflicts",
            "conversations",
            "conversation_messages",
            "api_idempotency_keys",
            "daily_ai_token_usage",
            "ai_token_usage_events",
            "knowledge_source_revisions",
            "memory_version_sources",
            "knowledge_blocks",
            "knowledge_assertions",
            "assertion_evidence",
            "assertion_relationships",
            "memory_version_assertions",
            "knowledge_index_builds",
            "knowledge_chunks",
            "knowledge_chunk_identifiers",
            "knowledge_item_tags",
            "knowledge_vector_sync_jobs",
            "ingest_batches",
            "knowledge_sections",
            "knowledge_units",
            "knowledge_section_summaries",
            "knowledge_generations",
            "knowledge_generation_builds",
            "workspace_generation_routes",
        }.issubset(table_names)
    finally:
        await conn.close()


@pytest.mark.asyncio
async def test_run_migrations_is_idempotent(clean_pg_url: str) -> None:
    """A second migration run performs no new migrations and preserves existing rows."""
    first_applied = await run_migrations(
        clean_pg_url,
        migrations_dir=DEFAULT_MIGRATIONS_DIR,
        max_retries=2,
        retry_delay_seconds=0.1,
    )
    assert first_applied == [
        "0001_initial_auth_schema.sql",
        "0002_signup_oauth_and_outbox.sql",
        "0003_outbox_worker_lease_and_delivery.sql",
        "0004_knowledge_ingestion_and_recall.sql",
        "0005_user_preferences_and_token_usage.sql",
        "0006_token_usage_windows.sql",
        "0007_v2_source_evidence_and_builds.sql",
        "0008_v2_tag_sync_and_access.sql",
        "0009_v2_embedding_generations.sql",
        "0010_neon_sleep_webhook_inbox_and_email_reconcile.sql",
        "0011_v1_049_chat_ingest_preferences.sql",
        "0012_knowledge_sections_and_parity.sql",
        "0013_ingestion_three_layer_model.sql",
        "0014_generation_manifest.sql",
    ]

    conn = await asyncpg.connect(clean_pg_url)
    try:
        await conn.execute(
            "INSERT INTO organizations (name) VALUES ($1);",
            "SentinelOrg",
        )
    finally:
        await conn.close()

    second_applied = await run_migrations(
        clean_pg_url,
        migrations_dir=DEFAULT_MIGRATIONS_DIR,
        max_retries=2,
        retry_delay_seconds=0.1,
    )
    assert second_applied == []

    conn = await asyncpg.connect(clean_pg_url)
    try:
        org_count = await conn.fetchval(
            "SELECT COUNT(*) FROM organizations WHERE name = $1;",
            "SentinelOrg",
        )
        assert org_count == 1
    finally:
        await conn.close()


@pytest.mark.asyncio
async def test_run_migrations_detects_checksum_mismatch(
    clean_pg_url: str, tmp_path: Path
) -> None:
    """Modifying an already-applied migration file raises a checksum mismatch error."""
    migration_file = tmp_path / "0001_initial_auth_schema.sql"
    migration_file.write_text(
        (DEFAULT_MIGRATIONS_DIR / "0001_initial_auth_schema.sql").read_text(
            encoding="utf-8"
        ),
        encoding="utf-8",
    )

    await run_migrations(
        clean_pg_url,
        migrations_dir=tmp_path,
        max_retries=2,
        retry_delay_seconds=0.1,
    )

    migration_file.write_text(
        migration_file.read_text(encoding="utf-8") + "\n-- tampered\n",
        encoding="utf-8",
    )

    with pytest.raises(RuntimeError, match="Checksum mismatch"):
        await run_migrations(
            clean_pg_url,
            migrations_dir=tmp_path,
            max_retries=2,
            retry_delay_seconds=0.1,
        )


@pytest.mark.asyncio
async def test_seed_owner_creates_and_does_not_overwrite_password_hash(
    clean_pg_url: str,
) -> None:
    """seed-owner sets email_verified_at, backfills if NULL, and never overwrites credentials."""
    await run_migrations(
        clean_pg_url,
        migrations_dir=DEFAULT_MIGRATIONS_DIR,
        max_retries=2,
        retry_delay_seconds=0.1,
    )

    created_first = await run_seed_owner(
        clean_pg_url,
        owner_email="  Owner@WikiMe.Dev ",
        owner_password_hash=SAMPLE_ARGON2ID_HASH_A,
        owner_display_name="Owner One",
        default_org_name="WikiMe",
        default_workspace_name="Personal",
        max_retries=2,
        retry_delay_seconds=0.1,
    )
    assert created_first is True

    created_second = await run_seed_owner(
        clean_pg_url,
        owner_email="owner@wikime.dev",
        owner_password_hash=SAMPLE_ARGON2ID_HASH_B,
        owner_display_name="Different Name",
        default_org_name="WikiMe",
        default_workspace_name="Personal",
        max_retries=2,
        retry_delay_seconds=0.1,
    )
    assert created_second is False

    conn = await asyncpg.connect(clean_pg_url)
    try:
        user_rows = await conn.fetch(
            "SELECT id, email, display_name, is_active, email_verified_at FROM users WHERE email = $1;",
            "owner@wikime.dev",
        )
        assert len(user_rows) == 1
        user_row = user_rows[0]
        assert user_row["display_name"] == "Owner One"
        assert user_row["is_active"] is True
        assert user_row["email_verified_at"] is not None

        # Simulate an unverified existing owner and verify seed-owner backfills email_verified_at
        # without overwriting display_name or password_hash.
        await conn.execute(
            "UPDATE users SET email_verified_at = NULL WHERE id = $1;",
            user_row["id"],
        )
    finally:
        await conn.close()

    created_third = await run_seed_owner(
        clean_pg_url,
        owner_email="owner@wikime.dev",
        owner_password_hash=SAMPLE_ARGON2ID_HASH_B,
        owner_display_name="Overwritten Name",
        default_org_name="WikiMe",
        default_workspace_name="Personal",
        max_retries=2,
        retry_delay_seconds=0.1,
    )
    assert created_third is False

    conn = await asyncpg.connect(clean_pg_url)
    try:
        refreshed_user = await conn.fetchrow(
            "SELECT id, display_name, email_verified_at FROM users WHERE email = $1;",
            "owner@wikime.dev",
        )
        assert refreshed_user is not None
        assert refreshed_user["display_name"] == "Owner One"
        assert refreshed_user["email_verified_at"] is not None

        cred_row = await conn.fetchrow(
            "SELECT password_hash, failed_attempts, locked_until FROM user_credentials WHERE user_id = $1;",
            refreshed_user["id"],
        )
        assert cred_row is not None
        assert cred_row["password_hash"] == SAMPLE_ARGON2ID_HASH_A
        assert cred_row["password_hash"] != SAMPLE_ARGON2ID_HASH_B
        assert cred_row["failed_attempts"] == 0
        assert cred_row["locked_until"] is None

        membership_row = await conn.fetchrow(
            """
            SELECT wm.role, w.name AS workspace_name, o.name AS org_name
            FROM workspace_members wm
            JOIN workspaces w ON w.id = wm.workspace_id
            JOIN organizations o ON o.id = w.org_id
            WHERE wm.user_id = $1;
            """,
            refreshed_user["id"],
        )
        assert membership_row is not None
        assert membership_row["role"] == "owner"
        assert membership_row["workspace_name"] == "Personal"
        assert membership_row["org_name"] == "WikiMe"
    finally:
        await conn.close()


@pytest.mark.asyncio
async def test_seed_owner_rejects_plaintext_or_invalid_inputs(
    clean_pg_url: str,
) -> None:
    """seed-owner rejects plaintext passwords and malformed email addresses before DB writes."""
    with pytest.raises(ValueError, match=r"(?i)argon2id"):
        await run_seed_owner(
            clean_pg_url,
            owner_email="owner@wikime.dev",
            owner_password_hash="plaintext-password",
            max_retries=1,
            retry_delay_seconds=0.1,
        )

    with pytest.raises(ValueError, match="OWNER_EMAIL"):
        await run_seed_owner(
            clean_pg_url,
            owner_email="not-an-email",
            owner_password_hash=SAMPLE_ARGON2ID_HASH_A,
            max_retries=1,
            retry_delay_seconds=0.1,
        )


@pytest.mark.asyncio
async def test_backend_auth_queries_succeed_after_migration(clean_pg_url: str) -> None:
    """Backend auth SELECT and refresh_sessions INSERT/UPDATE queries succeed post-migration."""
    await run_migrations(
        clean_pg_url,
        migrations_dir=DEFAULT_MIGRATIONS_DIR,
        max_retries=2,
        retry_delay_seconds=0.1,
    )
    await run_seed_owner(
        clean_pg_url,
        owner_email="authcheck@wikime.dev",
        owner_password_hash=SAMPLE_ARGON2ID_HASH_A,
        owner_display_name="Auth Check",
        max_retries=2,
        retry_delay_seconds=0.1,
    )

    conn = await asyncpg.connect(clean_pg_url)
    try:
        auth_row = await conn.fetchrow(
            """
            SELECT
                u.id AS user_id,
                u.email,
                u.display_name,
                u.is_active,
                u.email_verified_at,
                uc.password_hash,
                uc.failed_attempts,
                uc.locked_until,
                wm.workspace_id,
                wm.role,
                w.org_id,
                w.name AS workspace_name
            FROM users u
            JOIN user_credentials uc ON uc.user_id = u.id
            JOIN workspace_members wm ON wm.user_id = u.id
            JOIN workspaces w ON w.id = wm.workspace_id
            WHERE u.email = $1
            LIMIT 1;
            """,
            "authcheck@wikime.dev",
        )
        assert auth_row is not None
        assert auth_row["email"] == "authcheck@wikime.dev"
        assert auth_row["email_verified_at"] is not None

        family_id = uuid.uuid4()
        token_hash = hashlib.sha256(b"test-refresh-token").hexdigest()
        session_id = await conn.fetchval(
            """
            INSERT INTO refresh_sessions (
                user_id, family_id, token_hash, expires_at, user_agent, ip_address
            )
            VALUES ($1, $2, $3, CURRENT_TIMESTAMP + INTERVAL '14 days', $4, $5)
            RETURNING id;
            """,
            auth_row["user_id"],
            family_id,
            token_hash,
            "pytest",
            "127.0.0.1",
        )
        assert session_id is not None

        fetched_session = await conn.fetchrow(
            """
            SELECT id, user_id, family_id, revoked_at, replaced_by_id
            FROM refresh_sessions
            WHERE token_hash = $1;
            """,
            token_hash,
        )
        assert fetched_session is not None
        assert fetched_session["family_id"] == family_id
        assert fetched_session["revoked_at"] is None
    finally:
        await conn.close()


@pytest.mark.asyncio
async def test_migration_0002_preserves_pre_existing_users_and_sessions_and_backfills_verified(
    clean_pg_url: str, tmp_path: Path
) -> None:
    """Applying 0002 after 0001 preserves pre-0002 users/sessions and backfills email_verified_at."""
    only_0001_dir = tmp_path / "migrations_0001"
    only_0001_dir.mkdir()
    (only_0001_dir / "0001_initial_auth_schema.sql").write_text(
        (DEFAULT_MIGRATIONS_DIR / "0001_initial_auth_schema.sql").read_text(
            encoding="utf-8"
        ),
        encoding="utf-8",
    )

    applied_0001 = await run_migrations(
        clean_pg_url,
        migrations_dir=only_0001_dir,
        max_retries=2,
        retry_delay_seconds=0.1,
    )
    assert applied_0001 == ["0001_initial_auth_schema.sql"]

    family_id = uuid.uuid4()
    token_hash = hashlib.sha256(b"pre-0002-session-token").hexdigest()

    conn = await asyncpg.connect(clean_pg_url)
    try:
        org_id = await conn.fetchval(
            "INSERT INTO organizations (name) VALUES ($1) RETURNING id;",
            "Pre0002Org",
        )
        workspace_id = await conn.fetchval(
            "INSERT INTO workspaces (org_id, name) VALUES ($1, $2) RETURNING id;",
            org_id,
            "Personal",
        )
        pre_user = await conn.fetchrow(
            """
            INSERT INTO users (email, display_name)
            VALUES ($1, $2)
            RETURNING id, created_at;
            """,
            "legacy@wikime.dev",
            "Legacy Owner",
        )
        assert pre_user is not None
        await conn.execute(
            "INSERT INTO user_credentials (user_id, password_hash) VALUES ($1, $2);",
            pre_user["id"],
            SAMPLE_ARGON2ID_HASH_A,
        )
        await conn.execute(
            "INSERT INTO workspace_members (workspace_id, user_id, role) VALUES ($1, $2, 'owner');",
            workspace_id,
            pre_user["id"],
        )
        session_id = await conn.fetchval(
            """
            INSERT INTO refresh_sessions (
                user_id, family_id, token_hash, expires_at, user_agent, ip_address
            )
            VALUES ($1, $2, $3, CURRENT_TIMESTAMP + INTERVAL '14 days', $4, $5)
            RETURNING id;
            """,
            pre_user["id"],
            family_id,
            token_hash,
            "legacy-agent",
            "10.0.0.1",
        )
    finally:
        await conn.close()

    applied_0002 = await run_migrations(
        clean_pg_url,
        migrations_dir=DEFAULT_MIGRATIONS_DIR,
        max_retries=2,
        retry_delay_seconds=0.1,
    )
    assert applied_0002 == [
        "0002_signup_oauth_and_outbox.sql",
        "0003_outbox_worker_lease_and_delivery.sql",
        "0004_knowledge_ingestion_and_recall.sql",
        "0005_user_preferences_and_token_usage.sql",
        "0006_token_usage_windows.sql",
        "0007_v2_source_evidence_and_builds.sql",
        "0008_v2_tag_sync_and_access.sql",
        "0009_v2_embedding_generations.sql",
        "0010_neon_sleep_webhook_inbox_and_email_reconcile.sql",
        "0011_v1_049_chat_ingest_preferences.sql",
        "0012_knowledge_sections_and_parity.sql",
        "0013_ingestion_three_layer_model.sql",
        "0014_generation_manifest.sql",
    ]

    conn = await asyncpg.connect(clean_pg_url)
    try:
        migrated_user = await conn.fetchrow(
            "SELECT id, email, display_name, created_at, email_verified_at FROM users WHERE id = $1;",
            pre_user["id"],
        )
        assert migrated_user is not None
        assert migrated_user["email"] == "legacy@wikime.dev"
        assert migrated_user["display_name"] == "Legacy Owner"
        assert migrated_user["email_verified_at"] is not None
        assert migrated_user["email_verified_at"] == pre_user["created_at"]

        preserved_cred = await conn.fetchval(
            "SELECT password_hash FROM user_credentials WHERE user_id = $1;",
            pre_user["id"],
        )
        assert preserved_cred == SAMPLE_ARGON2ID_HASH_A

        preserved_session = await conn.fetchrow(
            "SELECT id, user_id, family_id, revoked_at FROM refresh_sessions WHERE id = $1;",
            session_id,
        )
        assert preserved_session is not None
        assert preserved_session["user_id"] == pre_user["id"]
        assert preserved_session["family_id"] == family_id
        assert preserved_session["revoked_at"] is None
    finally:
        await conn.close()


@pytest.mark.asyncio
async def test_oauth_user_without_password_credential_and_state_constraints(
    clean_pg_url: str,
) -> None:
    """OAuth-only users require no user_credentials row, and oauth_states enforces link rules."""
    await run_migrations(
        clean_pg_url,
        migrations_dir=DEFAULT_MIGRATIONS_DIR,
        max_retries=2,
        retry_delay_seconds=0.1,
    )

    conn = await asyncpg.connect(clean_pg_url)
    try:
        oauth_user_id = await conn.fetchval(
            """
            INSERT INTO users (email, display_name, email_verified_at)
            VALUES ($1, $2, CURRENT_TIMESTAMP)
            RETURNING id;
            """,
            "oauth-only@wikime.dev",
            "OAuth Only User",
        )
        identity_id = await conn.fetchval(
            """
            INSERT INTO oauth_identities (user_id, provider, provider_subject, provider_email)
            VALUES ($1, 'google', 'google-sub-12345', $2)
            RETURNING id;
            """,
            oauth_user_id,
            "oauth-only@wikime.dev",
        )
        assert identity_id is not None

        cred_count = await conn.fetchval(
            "SELECT COUNT(*) FROM user_credentials WHERE user_id = $1;",
            oauth_user_id,
        )
        assert cred_count == 0

        joined_row = await conn.fetchrow(
            """
            SELECT u.email, oi.provider, oi.provider_subject, uc.password_hash
            FROM users u
            JOIN oauth_identities oi ON oi.user_id = u.id
            LEFT JOIN user_credentials uc ON uc.user_id = u.id
            WHERE u.id = $1;
            """,
            oauth_user_id,
        )
        assert joined_row is not None
        assert joined_row["provider"] == "google"
        assert joined_row["provider_subject"] == "google-sub-12345"
        assert joined_row["password_hash"] is None

        # Valid authenticate state (user_id IS NULL) and link state (user_id IS NOT NULL)
        await conn.execute(
            """
            INSERT INTO oauth_states (
                state_hash, provider, intent, user_id, browser_binding_hash, nonce,
                code_verifier, expires_at
            )
            VALUES ($1, 'google', 'authenticate', NULL, 'bind-1', 'nonce-1', 'pkce-1',
                    CURRENT_TIMESTAMP + INTERVAL '10 minutes');
            """,
            hashlib.sha256(b"state-auth-1").hexdigest(),
        )
        await conn.execute(
            """
            INSERT INTO oauth_states (
                state_hash, provider, intent, user_id, browser_binding_hash, nonce,
                code_verifier, expires_at
            )
            VALUES ($1, 'github', 'link', $2, 'bind-2', NULL, 'pkce-2',
                    CURRENT_TIMESTAMP + INTERVAL '10 minutes');
            """,
            hashlib.sha256(b"state-link-1").hexdigest(),
            oauth_user_id,
        )

        # Invalid oauth_states combinations must violate chk_oauth_states_link_user
        with pytest.raises(asyncpg.CheckViolationError):
            await conn.execute(
                """
                INSERT INTO oauth_states (
                    state_hash, provider, intent, user_id, browser_binding_hash,
                    code_verifier, expires_at
                )
                VALUES ($1, 'google', 'link', NULL, 'bind-bad', 'pkce-bad',
                        CURRENT_TIMESTAMP + INTERVAL '10 minutes');
                """,
                hashlib.sha256(b"state-bad-link").hexdigest(),
            )

        with pytest.raises(asyncpg.CheckViolationError):
            await conn.execute(
                """
                INSERT INTO oauth_states (
                    state_hash, provider, intent, user_id, browser_binding_hash,
                    code_verifier, expires_at
                )
                VALUES ($1, 'google', 'authenticate', $2, 'bind-bad2', 'pkce-bad2',
                        CURRENT_TIMESTAMP + INTERVAL '10 minutes');
                """,
                hashlib.sha256(b"state-bad-auth").hexdigest(),
                oauth_user_id,
            )

        # Auth exchange code insert succeeds
        exchange_id = await conn.fetchval(
            """
            INSERT INTO auth_exchange_codes (code_hash, user_id, provider, intent, expires_at)
            VALUES ($1, $2, 'google', 'authenticate', CURRENT_TIMESTAMP + INTERVAL '60 seconds')
            RETURNING id;
            """,
            hashlib.sha256(b"exchange-code-1").hexdigest(),
            oauth_user_id,
        )
        assert exchange_id is not None
    finally:
        await conn.close()


@pytest.mark.asyncio
async def test_signup_oauth_and_outbox_uniqueness_constraints(
    clean_pg_url: str,
) -> None:
    """Enforces unique constraints across users, oauth_identities, email_outbox, and challenges."""
    await run_migrations(
        clean_pg_url,
        migrations_dir=DEFAULT_MIGRATIONS_DIR,
        max_retries=2,
        retry_delay_seconds=0.1,
    )

    conn = await asyncpg.connect(clean_pg_url)
    try:
        # 1. Case-insensitive email uniqueness on users
        user_a = await conn.fetchval(
            """
            INSERT INTO users (email, display_name, email_verified_at)
            VALUES ($1, $2, CURRENT_TIMESTAMP)
            RETURNING id;
            """,
            "CaseCheck@WikiMe.Dev",
            "User A",
        )
        with pytest.raises(asyncpg.UniqueViolationError):
            await conn.execute(
                """
                INSERT INTO users (email, display_name, email_verified_at)
                VALUES ($1, $2, CURRENT_TIMESTAMP);
                """,
                "casecheck@wikime.dev",
                "Duplicate Case User",
            )

        user_b = await conn.fetchval(
            """
            INSERT INTO users (email, display_name, email_verified_at)
            VALUES ($1, $2, CURRENT_TIMESTAMP)
            RETURNING id;
            """,
            "second@wikime.dev",
            "User B",
        )

        # 2. oauth_identities: (provider, provider_subject) and (user_id, provider)
        await conn.execute(
            """
            INSERT INTO oauth_identities (user_id, provider, provider_subject, provider_email)
            VALUES ($1, 'google', 'shared-google-sub', 'casecheck@wikime.dev');
            """,
            user_a,
        )
        with pytest.raises(asyncpg.UniqueViolationError):
            await conn.execute(
                """
                INSERT INTO oauth_identities (user_id, provider, provider_subject, provider_email)
                VALUES ($1, 'google', 'shared-google-sub', 'second@wikime.dev');
                """,
                user_b,
            )
        with pytest.raises(asyncpg.UniqueViolationError):
            await conn.execute(
                """
                INSERT INTO oauth_identities (user_id, provider, provider_subject, provider_email)
                VALUES ($1, 'google', 'second-google-sub', 'casecheck@wikime.dev');
                """,
                user_a,
            )
        # Linking a different provider for the same user succeeds
        await conn.execute(
            """
            INSERT INTO oauth_identities (user_id, provider, provider_subject, provider_email)
            VALUES ($1, 'github', 'github-sub-1', 'casecheck@wikime.dev');
            """,
            user_a,
        )

        # 3. email_outbox.event_key uniqueness
        event_key = f"welcome:{user_a}"
        await conn.execute(
            """
            INSERT INTO email_outbox (
                user_id, event_key, template_type, recipient_email, recipient_name
            )
            VALUES ($1, $2, 'welcome', 'casecheck@wikime.dev', 'User A');
            """,
            user_a,
            event_key,
        )
        with pytest.raises(asyncpg.UniqueViolationError):
            await conn.execute(
                """
                INSERT INTO email_outbox (
                    user_id, event_key, template_type, recipient_email, recipient_name
                )
                VALUES ($1, $2, 'welcome', 'casecheck@wikime.dev', 'User A');
                """,
                user_a,
                event_key,
            )

        # 4. signup_challenges partial unique index on active unconsumed challenges
        challenge_1 = await conn.fetchval(
            """
            INSERT INTO signup_challenges (
                email, display_name, password_hash, otp_hash, expires_at, resend_available_at
            )
            VALUES (
                'pending@wikime.dev', 'Pending', $1, 'otp-hash-1',
                CURRENT_TIMESTAMP + INTERVAL '10 minutes',
                CURRENT_TIMESTAMP + INTERVAL '60 seconds'
            )
            RETURNING id;
            """,
            SAMPLE_ARGON2ID_HASH_A,
        )
        with pytest.raises(asyncpg.UniqueViolationError):
            await conn.execute(
                """
                INSERT INTO signup_challenges (
                    email, display_name, password_hash, otp_hash, expires_at, resend_available_at
                )
                VALUES (
                    'pending@wikime.dev', 'Pending Dup', $1, 'otp-hash-2',
                    CURRENT_TIMESTAMP + INTERVAL '10 minutes',
                    CURRENT_TIMESTAMP + INTERVAL '60 seconds'
                );
                """,
                SAMPLE_ARGON2ID_HASH_A,
            )

        # Invalidating challenge_1 allows inserting a new active challenge
        await conn.execute(
            "UPDATE signup_challenges SET invalidated_at = CURRENT_TIMESTAMP WHERE id = $1;",
            challenge_1,
        )
        challenge_2 = await conn.fetchval(
            """
            INSERT INTO signup_challenges (
                email, display_name, password_hash, otp_hash, expires_at, resend_available_at
            )
            VALUES (
                'pending@wikime.dev', 'Pending Retry', $1, 'otp-hash-3',
                CURRENT_TIMESTAMP + INTERVAL '10 minutes',
                CURRENT_TIMESTAMP + INTERVAL '60 seconds'
            )
            RETURNING id;
            """,
            SAMPLE_ARGON2ID_HASH_A,
        )

        # Consuming challenge_2 also allows historical retention alongside another challenge
        await conn.execute(
            "UPDATE signup_challenges SET consumed_at = CURRENT_TIMESTAMP WHERE id = $1;",
            challenge_2,
        )
        challenge_3 = await conn.fetchval(
            """
            INSERT INTO signup_challenges (
                email, display_name, password_hash, otp_hash, expires_at, resend_available_at
            )
            VALUES (
                'pending@wikime.dev', 'Pending Third', $1, 'otp-hash-4',
                CURRENT_TIMESTAMP + INTERVAL '10 minutes',
                CURRENT_TIMESTAMP + INTERVAL '60 seconds'
            )
            RETURNING id;
            """,
            SAMPLE_ARGON2ID_HASH_A,
        )
        assert challenge_3 is not None

        total_challenges = await conn.fetchval(
            "SELECT COUNT(*) FROM signup_challenges WHERE email = 'pending@wikime.dev';"
        )
        assert total_challenges == 3
    finally:
        await conn.close()


@pytest.mark.asyncio
async def test_concurrent_signup_verification_race_creates_single_account_workspace_and_outbox(
    clean_pg_url: str,
) -> None:
    """Concurrent SELECT ... FOR UPDATE signup verification provisions strictly one account."""
    await run_migrations(
        clean_pg_url,
        migrations_dir=DEFAULT_MIGRATIONS_DIR,
        max_retries=2,
        retry_delay_seconds=0.1,
    )

    setup_conn = await asyncpg.connect(clean_pg_url)
    try:
        await setup_conn.execute(
            """
            INSERT INTO signup_challenges (
                email, display_name, password_hash, otp_hash, expires_at, resend_available_at
            )
            VALUES (
                'race@wikime.dev', 'Race Winner', $1, 'valid-otp-hash',
                CURRENT_TIMESTAMP + INTERVAL '10 minutes',
                CURRENT_TIMESTAMP + INTERVAL '60 seconds'
            );
            """,
            SAMPLE_ARGON2ID_HASH_A,
        )
    finally:
        await setup_conn.close()

    conn_one = await asyncpg.connect(clean_pg_url)
    conn_two = await asyncpg.connect(clean_pg_url)

    async def _verify_and_provision(conn: asyncpg.Connection) -> uuid.UUID:
        async with conn.transaction():
            challenge = await conn.fetchrow(
                """
                SELECT id, email, display_name, password_hash
                FROM signup_challenges
                WHERE email = $1
                  AND consumed_at IS NULL
                  AND invalidated_at IS NULL
                FOR UPDATE;
                """,
                "race@wikime.dev",
            )
            if challenge is None:
                raise RuntimeError("Challenge already consumed or invalidated.")

            # Hold the row lock briefly so the competing transaction blocks on FOR UPDATE
            await asyncio.sleep(0.05)

            await conn.execute(
                """
                UPDATE signup_challenges
                SET consumed_at = CURRENT_TIMESTAMP,
                    updated_at = CURRENT_TIMESTAMP
                WHERE id = $1;
                """,
                challenge["id"],
            )
            org_id = await conn.fetchval(
                "INSERT INTO organizations (name) VALUES ($1) RETURNING id;",
                f"{challenge['display_name']}'s Org",
            )
            workspace_id = await conn.fetchval(
                "INSERT INTO workspaces (org_id, name) VALUES ($1, $2) RETURNING id;",
                org_id,
                "Personal",
            )
            user_id = await conn.fetchval(
                """
                INSERT INTO users (email, display_name, email_verified_at)
                VALUES ($1, $2, CURRENT_TIMESTAMP)
                RETURNING id;
                """,
                challenge["email"],
                challenge["display_name"],
            )
            await conn.execute(
                "INSERT INTO user_credentials (user_id, password_hash) VALUES ($1, $2);",
                user_id,
                challenge["password_hash"],
            )
            await conn.execute(
                "INSERT INTO workspace_members (workspace_id, user_id, role) VALUES ($1, $2, 'owner');",
                workspace_id,
                user_id,
            )
            await conn.execute(
                """
                INSERT INTO email_outbox (
                    user_id, event_key, template_type, recipient_email, recipient_name
                )
                VALUES ($1, $2, 'welcome', $3, $4);
                """,
                user_id,
                f"welcome:{user_id}",
                challenge["email"],
                challenge["display_name"],
            )
            return user_id

    try:
        results = await asyncio.gather(
            _verify_and_provision(conn_one),
            _verify_and_provision(conn_two),
            return_exceptions=True,
        )
    finally:
        await conn_one.close()
        await conn_two.close()

    successes = [res for res in results if isinstance(res, uuid.UUID)]
    failures = [res for res in results if isinstance(res, Exception)]
    assert len(successes) == 1
    assert len(failures) == 1
    assert isinstance(failures[0], RuntimeError)

    verify_conn = await asyncpg.connect(clean_pg_url)
    try:
        assert (
            await verify_conn.fetchval(
                "SELECT COUNT(*) FROM users WHERE LOWER(email) = 'race@wikime.dev';"
            )
            == 1
        )
        assert await verify_conn.fetchval("SELECT COUNT(*) FROM organizations;") == 1
        assert await verify_conn.fetchval("SELECT COUNT(*) FROM workspaces;") == 1
        assert (
            await verify_conn.fetchval("SELECT COUNT(*) FROM workspace_members;") == 1
        )
        assert await verify_conn.fetchval("SELECT COUNT(*) FROM user_credentials;") == 1
        assert (
            await verify_conn.fetchval(
                "SELECT COUNT(*) FROM email_outbox WHERE recipient_email = 'race@wikime.dev';"
            )
            == 1
        )
        consumed_at = await verify_conn.fetchval(
            "SELECT consumed_at FROM signup_challenges WHERE email = 'race@wikime.dev';"
        )
        assert consumed_at is not None
    finally:
        await verify_conn.close()


@pytest.mark.asyncio
async def test_canonical_schema_sql_executes_idempotently(clean_pg_url: str) -> None:
    """Canonical schemas/schema.sql executes cleanly twice on an empty database."""
    schema_sql = (DB_SERVICE_DIR / "schemas" / "schema.sql").read_text(encoding="utf-8")
    conn = await asyncpg.connect(clean_pg_url)
    try:
        await conn.execute(schema_sql)
        await conn.execute(schema_sql)
        tables = await conn.fetch(
            "SELECT tablename FROM pg_tables WHERE schemaname = 'public';"
        )
        table_names = {row["tablename"] for row in tables}
        assert {
            "organizations",
            "workspaces",
            "users",
            "user_credentials",
            "workspace_members",
            "refresh_sessions",
            "items",
            "audit_logs",
            "signup_challenges",
            "oauth_identities",
            "oauth_states",
            "auth_exchange_codes",
            "email_outbox",
            "email_webhook_inbox",
            "item_versions",
            "ingest_drafts",
            "upload_sources",
            "memory_chunks",
            "knowledge_jobs",
            "conflicts",
            "conversations",
            "conversation_messages",
            "api_idempotency_keys",
            "daily_ai_token_usage",
            "ai_token_usage_events",
            "knowledge_source_revisions",
            "memory_version_sources",
            "knowledge_blocks",
            "knowledge_assertions",
            "assertion_evidence",
            "assertion_relationships",
            "memory_version_assertions",
            "knowledge_index_builds",
            "knowledge_chunks",
            "knowledge_chunk_identifiers",
            "knowledge_item_tags",
            "knowledge_vector_sync_jobs",
            "ingest_batches",
            "knowledge_sections",
            "knowledge_units",
            "knowledge_section_summaries",
            "knowledge_generations",
            "knowledge_generation_builds",
            "workspace_generation_routes",
        }.issubset(table_names)

        user_columns = {
            row["column_name"]
            for row in await conn.fetch(
                """
                SELECT column_name
                FROM information_schema.columns
                WHERE table_schema = 'public' AND table_name = 'users';
                """
            )
        }
        assert {"share_testing_data", "privacy_notice_acknowledged_at"}.issubset(
            user_columns
        )

        outbox_columns = {
            row["column_name"]
            for row in await conn.fetch(
                """
                SELECT column_name
                FROM information_schema.columns
                WHERE table_schema = 'public' AND table_name = 'email_outbox';
                """
            )
        }
        assert {
            "claim_owner",
            "claimed_at",
            "lease_expires_at",
            "accepted_at",
            "delivered_at",
            "provider_delivery_status",
            "last_event_type",
            "idempotency_window_expires_at",
        }.issubset(outbox_columns)

        worker_due_index = await conn.fetchval(
            """
            SELECT indexdef
            FROM pg_indexes
            WHERE schemaname = 'public'
              AND tablename = 'email_outbox'
              AND indexname = 'idx_email_outbox_worker_due';
            """
        )
        assert worker_due_index is not None
        assert "next_attempt_at" in worker_due_index
        assert "lease_expires_at" in worker_due_index

        build_columns = {
            row["column_name"]
            for row in await conn.fetch(
                """
                SELECT column_name
                FROM information_schema.columns
                WHERE table_schema = 'public' AND table_name = 'knowledge_index_builds';
                """
            )
        }
        assert {"embedding_fingerprint", "generation_label"}.issubset(build_columns)

        v2_addon_indexes = {
            row["indexname"]
            for row in await conn.fetch(
                """
                SELECT indexname
                FROM pg_indexes
                WHERE schemaname = 'public'
                  AND indexname IN (
                      'uq_items_tenant_id',
                      'idx_kit_tags_gin',
                      'idx_kit_workspace_user',
                      'idx_kvsj_claimable',
                      'idx_kib_embedding_fingerprint'
                  );
                """
            )
        }
        assert v2_addon_indexes == {
            "uq_items_tenant_id",
            "idx_kit_tags_gin",
            "idx_kit_workspace_user",
            "idx_kvsj_claimable",
            "idx_kib_embedding_fingerprint",
        }
    finally:
        await conn.close()


@pytest.mark.asyncio
async def test_migration_0003_preserves_existing_outbox_and_owner_rows_and_backfills_sent(
    clean_pg_url: str, tmp_path: Path
) -> None:
    """Applying 0003 after 0001+0002 preserves owner/outbox rows, backfills sent rows, and is idempotent."""
    pre_0003_dir = tmp_path / "migrations_0001_0002"
    pre_0003_dir.mkdir()
    for filename in (
        "0001_initial_auth_schema.sql",
        "0002_signup_oauth_and_outbox.sql",
    ):
        (pre_0003_dir / filename).write_text(
            (DEFAULT_MIGRATIONS_DIR / filename).read_text(encoding="utf-8"),
            encoding="utf-8",
        )

    applied_pre = await run_migrations(
        clean_pg_url,
        migrations_dir=pre_0003_dir,
        max_retries=2,
        retry_delay_seconds=0.1,
    )
    assert applied_pre == [
        "0001_initial_auth_schema.sql",
        "0002_signup_oauth_and_outbox.sql",
    ]

    created_owner = await run_seed_owner(
        clean_pg_url,
        owner_email="outbox-owner@wikime.dev",
        owner_password_hash=SAMPLE_ARGON2ID_HASH_A,
        owner_display_name="Outbox Owner",
        default_org_name="WikiMe",
        default_workspace_name="Personal",
        max_retries=2,
        retry_delay_seconds=0.1,
    )
    assert created_owner is True

    conn = await asyncpg.connect(clean_pg_url)
    try:
        owner_id = await conn.fetchval(
            "SELECT id FROM users WHERE email = $1;",
            "outbox-owner@wikime.dev",
        )
        assert owner_id is not None

        sent_with_id = await conn.fetchrow(
            """
            INSERT INTO email_outbox (
                user_id, event_key, template_type, recipient_email, recipient_name,
                delivery_status, attempt_count, resend_message_id, sent_at
            )
            VALUES (
                $1, 'welcome:sent-with-id', 'welcome', 'outbox-owner@wikime.dev', 'Outbox Owner',
                'sent', 1, 're_msg_123', CURRENT_TIMESTAMP - INTERVAL '1 hour'
            )
            RETURNING id, sent_at;
            """,
            owner_id,
        )
        sent_without_id = await conn.fetchrow(
            """
            INSERT INTO email_outbox (
                user_id, event_key, template_type, recipient_email, recipient_name,
                delivery_status, attempt_count, resend_message_id, sent_at
            )
            VALUES (
                $1, 'welcome:sent-no-id', 'welcome', 'outbox-owner@wikime.dev', 'Outbox Owner',
                'sent', 1, NULL, CURRENT_TIMESTAMP - INTERVAL '30 minutes'
            )
            RETURNING id, sent_at;
            """,
            owner_id,
        )
        pending_id = await conn.fetchval(
            """
            INSERT INTO email_outbox (
                user_id, event_key, template_type, recipient_email, recipient_name,
                delivery_status, attempt_count
            )
            VALUES (
                $1, 'welcome:pending', 'welcome', 'outbox-owner@wikime.dev', 'Outbox Owner',
                'pending', 0
            )
            RETURNING id;
            """,
            owner_id,
        )
        failed_id = await conn.fetchval(
            """
            INSERT INTO email_outbox (
                user_id, event_key, template_type, recipient_email, recipient_name,
                delivery_status, attempt_count, last_error
            )
            VALUES (
                $1, 'welcome:failed', 'welcome', 'outbox-owner@wikime.dev', 'Outbox Owner',
                'failed', 2, 'temporary 503'
            )
            RETURNING id;
            """,
            owner_id,
        )
    finally:
        await conn.close()

    applied_0003 = await run_migrations(
        clean_pg_url,
        migrations_dir=DEFAULT_MIGRATIONS_DIR,
        max_retries=2,
        retry_delay_seconds=0.1,
    )
    assert applied_0003 == [
        "0003_outbox_worker_lease_and_delivery.sql",
        "0004_knowledge_ingestion_and_recall.sql",
        "0005_user_preferences_and_token_usage.sql",
        "0006_token_usage_windows.sql",
        "0007_v2_source_evidence_and_builds.sql",
        "0008_v2_tag_sync_and_access.sql",
        "0009_v2_embedding_generations.sql",
        "0010_neon_sleep_webhook_inbox_and_email_reconcile.sql",
        "0011_v1_049_chat_ingest_preferences.sql",
        "0012_knowledge_sections_and_parity.sql",
        "0013_ingestion_three_layer_model.sql",
        "0014_generation_manifest.sql",
    ]

    reapplied = await run_migrations(
        clean_pg_url,
        migrations_dir=DEFAULT_MIGRATIONS_DIR,
        max_retries=2,
        retry_delay_seconds=0.1,
    )
    assert reapplied == []

    migration_0003_sql = (
        DEFAULT_MIGRATIONS_DIR / "0003_outbox_worker_lease_and_delivery.sql"
    ).read_text(encoding="utf-8")

    conn = await asyncpg.connect(clean_pg_url)
    try:
        # Owner continuity preserved
        owner_row = await conn.fetchrow(
            """
            SELECT u.email, u.email_verified_at, uc.password_hash, wm.role
            FROM users u
            JOIN user_credentials uc ON uc.user_id = u.id
            JOIN workspace_members wm ON wm.user_id = u.id
            WHERE u.id = $1;
            """,
            owner_id,
        )
        assert owner_row is not None
        assert owner_row["email"] == "outbox-owner@wikime.dev"
        assert owner_row["email_verified_at"] is not None
        assert owner_row["password_hash"] == SAMPLE_ARGON2ID_HASH_A
        assert owner_row["role"] == "owner"

        row_sent_with_id = await conn.fetchrow(
            "SELECT * FROM email_outbox WHERE id = $1;",
            sent_with_id["id"],
        )
        assert row_sent_with_id is not None
        assert row_sent_with_id["delivery_status"] == "sent"
        assert row_sent_with_id["accepted_at"] == sent_with_id["sent_at"]
        assert row_sent_with_id["provider_delivery_status"] == "accepted"

        row_sent_without_id = await conn.fetchrow(
            "SELECT * FROM email_outbox WHERE id = $1;",
            sent_without_id["id"],
        )
        assert row_sent_without_id is not None
        assert row_sent_without_id["delivery_status"] == "sent"
        assert row_sent_without_id["accepted_at"] == sent_without_id["sent_at"]
        assert row_sent_without_id["provider_delivery_status"] == "queued"

        row_pending = await conn.fetchrow(
            "SELECT * FROM email_outbox WHERE id = $1;",
            pending_id,
        )
        assert row_pending is not None
        assert row_pending["delivery_status"] == "pending"
        assert row_pending["provider_delivery_status"] == "queued"
        assert row_pending["accepted_at"] is None
        assert row_pending["claim_owner"] is None
        assert row_pending["lease_expires_at"] is None

        row_failed = await conn.fetchrow(
            "SELECT * FROM email_outbox WHERE id = $1;",
            failed_id,
        )
        assert row_failed is not None
        assert row_failed["delivery_status"] == "failed"
        assert row_failed["last_error"] == "temporary 503"
        assert row_failed["provider_delivery_status"] == "queued"
        assert row_failed["accepted_at"] is None

        # Simulate webhook advancing provider_delivery_status to 'delivered' and verify
        # re-executing 0003 DDL/backfill SQL directly is idempotent and preserves it.
        await conn.execute(
            """
            UPDATE email_outbox
            SET provider_delivery_status = 'delivered',
                delivered_at = CURRENT_TIMESTAMP,
                last_event_type = 'email.delivered'
            WHERE id = $1;
            """,
            sent_with_id["id"],
        )
        await conn.execute(migration_0003_sql)

        after_rerun = await conn.fetchrow(
            "SELECT provider_delivery_status, delivered_at, last_event_type FROM email_outbox WHERE id = $1;",
            sent_with_id["id"],
        )
        assert after_rerun is not None
        assert after_rerun["provider_delivery_status"] == "delivered"
        assert after_rerun["delivered_at"] is not None
        assert after_rerun["last_event_type"] == "email.delivered"
    finally:
        await conn.close()


@pytest.mark.asyncio
async def test_email_outbox_0003_columns_constraints_index_and_event_key(
    clean_pg_url: str,
) -> None:
    """Migration 0003 enforces delivery/provider checks, worker index, and event_key uniqueness."""
    await run_migrations(
        clean_pg_url,
        migrations_dir=DEFAULT_MIGRATIONS_DIR,
        max_retries=2,
        retry_delay_seconds=0.1,
    )

    conn = await asyncpg.connect(clean_pg_url)
    try:
        user_id = await conn.fetchval(
            """
            INSERT INTO users (email, display_name, email_verified_at)
            VALUES ('outbox-checks@wikime.dev', 'Outbox Checks', CURRENT_TIMESTAMP)
            RETURNING id;
            """
        )

        # Verify columns on email_outbox
        columns = {
            row["column_name"]
            for row in await conn.fetch(
                """
                SELECT column_name
                FROM information_schema.columns
                WHERE table_schema = 'public' AND table_name = 'email_outbox';
                """
            )
        }
        assert {
            "claim_owner",
            "claimed_at",
            "lease_expires_at",
            "accepted_at",
            "delivered_at",
            "provider_delivery_status",
            "last_event_type",
            "idempotency_window_expires_at",
        }.issubset(columns)

        # Verify named CHECK constraints and removal of legacy auto-named check
        constraint_names = {
            row["conname"]
            for row in await conn.fetch(
                """
                SELECT conname
                FROM pg_constraint
                WHERE conrelid = 'email_outbox'::regclass
                  AND contype = 'c';
                """
            )
        }
        assert "chk_email_outbox_delivery_status" in constraint_names
        assert "chk_email_outbox_provider_delivery_status" in constraint_names
        assert "email_outbox_delivery_status_check" not in constraint_names

        # Verify idx_email_outbox_worker_due partial index exists
        worker_due_index = await conn.fetchval(
            """
            SELECT indexdef
            FROM pg_indexes
            WHERE schemaname = 'public'
              AND tablename = 'email_outbox'
              AND indexname = 'idx_email_outbox_worker_due';
            """
        )
        assert worker_due_index is not None
        assert "next_attempt_at" in worker_due_index
        assert "lease_expires_at" in worker_due_index
        for expected_status in ("pending", "failed", "sending", "needs_reconciliation"):
            assert expected_status in worker_due_index

        # Verify all allowed delivery_status values succeed
        allowed_delivery_statuses = (
            "pending",
            "sending",
            "accepted",
            "sent",
            "delivered",
            "failed",
            "needs_reconciliation",
            "dead_letter",
        )
        for status in allowed_delivery_statuses:
            await conn.execute(
                """
                INSERT INTO email_outbox (
                    user_id, event_key, template_type, recipient_email, recipient_name,
                    delivery_status, claim_owner, claimed_at, lease_expires_at,
                    idempotency_window_expires_at
                )
                VALUES (
                    $1, $2, 'welcome', 'outbox-checks@wikime.dev', 'Outbox Checks',
                    $3, 'worker-1', CURRENT_TIMESTAMP,
                    CURRENT_TIMESTAMP + INTERVAL '2 minutes',
                    CURRENT_TIMESTAMP + INTERVAL '24 hours'
                );
                """,
                user_id,
                f"delivery:{status}:{user_id}",
                status,
            )

        with pytest.raises(asyncpg.CheckViolationError):
            await conn.execute(
                """
                INSERT INTO email_outbox (
                    user_id, event_key, template_type, recipient_email, recipient_name,
                    delivery_status
                )
                VALUES (
                    $1, 'delivery:invalid', 'welcome', 'outbox-checks@wikime.dev', 'Outbox Checks',
                    'invalid_delivery_status'
                );
                """,
                user_id,
            )

        # Verify all allowed provider_delivery_status values succeed
        allowed_provider_statuses = (
            "queued",
            "accepted",
            "delivered",
            "bounced",
            "complained",
            "delivery_delayed",
            "failed",
            "ambiguous",
        )
        for provider_status in allowed_provider_statuses:
            await conn.execute(
                """
                INSERT INTO email_outbox (
                    user_id, event_key, template_type, recipient_email, recipient_name,
                    provider_delivery_status, last_event_type
                )
                VALUES (
                    $1, $2, 'welcome', 'outbox-checks@wikime.dev', 'Outbox Checks',
                    $3, $4
                );
                """,
                user_id,
                f"provider:{provider_status}:{user_id}",
                provider_status,
                f"email.{provider_status}",
            )

        with pytest.raises(asyncpg.CheckViolationError):
            await conn.execute(
                """
                INSERT INTO email_outbox (
                    user_id, event_key, template_type, recipient_email, recipient_name,
                    provider_delivery_status
                )
                VALUES (
                    $1, 'provider:invalid', 'welcome', 'outbox-checks@wikime.dev', 'Outbox Checks',
                    'invalid_provider_status'
                );
                """,
                user_id,
            )

        # Verify event_key uniqueness remains enforced
        with pytest.raises(asyncpg.UniqueViolationError):
            await conn.execute(
                """
                INSERT INTO email_outbox (
                    user_id, event_key, template_type, recipient_email, recipient_name
                )
                VALUES (
                    $1, $2, 'welcome', 'outbox-checks@wikime.dev', 'Outbox Checks'
                );
                """,
                user_id,
                f"delivery:pending:{user_id}",
            )
    finally:
        await conn.close()


@pytest.mark.asyncio
async def test_migration_0004_preserves_pre_existing_users_items_and_audit_logs(
    clean_pg_url: str, tmp_path: Path
) -> None:
    """Applying 0004 after 0001..0003 preserves existing users, items, and audit_logs and adds RAG structures."""
    pre_0004_dir = tmp_path / "migrations_0001_0003"
    pre_0004_dir.mkdir()
    for filename in (
        "0001_initial_auth_schema.sql",
        "0002_signup_oauth_and_outbox.sql",
        "0003_outbox_worker_lease_and_delivery.sql",
    ):
        (pre_0004_dir / filename).write_text(
            (DEFAULT_MIGRATIONS_DIR / filename).read_text(encoding="utf-8"),
            encoding="utf-8",
        )

    applied_pre = await run_migrations(
        clean_pg_url,
        migrations_dir=pre_0004_dir,
        max_retries=2,
        retry_delay_seconds=0.1,
    )
    assert applied_pre == [
        "0001_initial_auth_schema.sql",
        "0002_signup_oauth_and_outbox.sql",
        "0003_outbox_worker_lease_and_delivery.sql",
    ]

    conn = await asyncpg.connect(clean_pg_url)
    try:
        user_ids = []
        for idx in range(3):
            uid = await conn.fetchval(
                """
                INSERT INTO users (email, display_name, email_verified_at)
                VALUES ($1, $2, CURRENT_TIMESTAMP)
                RETURNING id;
                """,
                f"user{idx}@wikime.dev",
                f"User {idx}",
            )
            user_ids.append(uid)

        legacy_item_id = await conn.fetchval(
            """
            INSERT INTO items (user_id, canonical_url, title, status, summary)
            VALUES ($1, 'https://example.com/note', 'Legacy Item', 'pending', 'Legacy summary')
            RETURNING id;
            """,
            user_ids[0],
        )
        legacy_audit_id = await conn.fetchval(
            """
            INSERT INTO audit_logs (user_id, action, sha256_hash)
            VALUES ($1, 'LEGACY_LOGIN', 'deadbeef')
            RETURNING id;
            """,
            user_ids[0],
        )
    finally:
        await conn.close()

    applied_0004 = await run_migrations(
        clean_pg_url,
        migrations_dir=DEFAULT_MIGRATIONS_DIR,
        max_retries=2,
        retry_delay_seconds=0.1,
    )
    assert applied_0004 == [
        "0004_knowledge_ingestion_and_recall.sql",
        "0005_user_preferences_and_token_usage.sql",
        "0006_token_usage_windows.sql",
        "0007_v2_source_evidence_and_builds.sql",
        "0008_v2_tag_sync_and_access.sql",
        "0009_v2_embedding_generations.sql",
        "0010_neon_sleep_webhook_inbox_and_email_reconcile.sql",
        "0011_v1_049_chat_ingest_preferences.sql",
        "0012_knowledge_sections_and_parity.sql",
        "0013_ingestion_three_layer_model.sql",
        "0014_generation_manifest.sql",
    ]

    conn = await asyncpg.connect(clean_pg_url)
    try:
        assert await conn.fetchval("SELECT COUNT(*) FROM users;") == 3

        item_row = await conn.fetchrow("SELECT * FROM items WHERE id = $1;", legacy_item_id)
        assert item_row is not None
        assert isinstance(item_row["id"], uuid.UUID)
        assert item_row["title"] == "Legacy Item"
        assert item_row["lifecycle_status"] == "DRAFT"
        assert item_row["deleted_at"] is None

        audit_row = await conn.fetchrow("SELECT * FROM audit_logs WHERE id = $1;", legacy_audit_id)
        assert audit_row is not None
        assert isinstance(audit_row["id"], uuid.UUID)
        assert audit_row["action"] == "LEGACY_LOGIN"
        assert audit_row["sha256_hash"] == "deadbeef"
        assert audit_row["sequence_num"] is not None

        tsv_gin_def = await conn.fetchval(
            """
            SELECT indexdef FROM pg_indexes
            WHERE schemaname = 'public'
              AND tablename = 'memory_chunks'
              AND indexname = 'idx_memory_chunks_tsv_gin';
            """
        )
        assert tsv_gin_def is not None
        assert "gin (tsv)" in tsv_gin_def.lower()

        jobs_due_def = await conn.fetchval(
            """
            SELECT indexdef FROM pg_indexes
            WHERE schemaname = 'public'
              AND tablename = 'knowledge_jobs'
              AND indexname = 'idx_knowledge_jobs_due';
            """
        )
        assert jobs_due_def is not None
        assert "next_attempt_at" in jobs_due_def

        conv_req_idx = await conn.fetchval(
            """
            SELECT indexdef FROM pg_indexes
            WHERE schemaname = 'public'
              AND tablename = 'conversation_messages'
              AND indexname = 'uq_conversation_messages_client_req';
            """
        )
        assert conv_req_idx is not None
        assert "client_request_id IS NOT NULL" in conv_req_idx
    finally:
        await conn.close()


@pytest.mark.asyncio
async def test_migration_0005_user_preferences_and_token_usage_constraints(
    clean_pg_url: str, tmp_path: Path
) -> None:
    """Migration 0005 backfills pre-existing users, defaults new users NULL, and enforces usage constraints."""
    pre_0005_dir = tmp_path / "migrations_0001_0004"
    pre_0005_dir.mkdir()
    for filename in (
        "0001_initial_auth_schema.sql",
        "0002_signup_oauth_and_outbox.sql",
        "0003_outbox_worker_lease_and_delivery.sql",
        "0004_knowledge_ingestion_and_recall.sql",
    ):
        (pre_0005_dir / filename).write_text(
            (DEFAULT_MIGRATIONS_DIR / filename).read_text(encoding="utf-8"),
            encoding="utf-8",
        )

    await run_migrations(
        clean_pg_url,
        migrations_dir=pre_0005_dir,
        max_retries=2,
        retry_delay_seconds=0.1,
    )

    conn = await asyncpg.connect(clean_pg_url)
    try:
        existing_user = await conn.fetchrow(
            """
            INSERT INTO users (email, display_name, email_verified_at)
            VALUES ('existing@wikime.dev', 'Existing User', CURRENT_TIMESTAMP)
            RETURNING id, created_at;
            """
        )
        assert existing_user is not None
    finally:
        await conn.close()

    applied_0005 = await run_migrations(
        clean_pg_url,
        migrations_dir=DEFAULT_MIGRATIONS_DIR,
        max_retries=2,
        retry_delay_seconds=0.1,
    )
    assert applied_0005 == [
        "0005_user_preferences_and_token_usage.sql",
        "0006_token_usage_windows.sql",
        "0007_v2_source_evidence_and_builds.sql",
        "0008_v2_tag_sync_and_access.sql",
        "0009_v2_embedding_generations.sql",
        "0010_neon_sleep_webhook_inbox_and_email_reconcile.sql",
        "0011_v1_049_chat_ingest_preferences.sql",
        "0012_knowledge_sections_and_parity.sql",
        "0013_ingestion_three_layer_model.sql",
        "0014_generation_manifest.sql",
    ]

    conn = await asyncpg.connect(clean_pg_url)
    try:
        migrated_existing = await conn.fetchrow(
            """
            SELECT share_testing_data, privacy_notice_acknowledged_at, created_at
            FROM users
            WHERE id = $1;
            """,
            existing_user["id"],
        )
        assert migrated_existing is not None
        assert migrated_existing["share_testing_data"] is False
        assert migrated_existing["privacy_notice_acknowledged_at"] == existing_user["created_at"]

        new_user = await conn.fetchrow(
            """
            INSERT INTO users (email, display_name, email_verified_at)
            VALUES ('brandnew@wikime.dev', 'New User', CURRENT_TIMESTAMP)
            RETURNING id, share_testing_data, privacy_notice_acknowledged_at;
            """
        )
        assert new_user is not None
        assert new_user["share_testing_data"] is False
        assert new_user["privacy_notice_acknowledged_at"] is None

        # Non-negative CHECK constraint on daily_ai_token_usage
        with pytest.raises(asyncpg.CheckViolationError):
            await conn.execute(
                """
                INSERT INTO daily_ai_token_usage (
                    user_id, usage_date, prompt_tokens, completion_tokens, total_tokens, request_count
                )
                VALUES ($1, CURRENT_DATE, -1, 0, 0, 1);
                """,
                new_user["id"],
            )

        usage_idx = await conn.fetchval(
            """
            SELECT indexdef FROM pg_indexes
            WHERE schemaname = 'public'
              AND tablename = 'daily_ai_token_usage'
              AND indexname = 'idx_daily_ai_token_usage_user_date';
            """
        )
        assert usage_idx is not None
    finally:
        await conn.close()


@pytest.mark.asyncio
async def test_migration_0006_token_usage_windows_schema_and_constraints(
    clean_pg_url: str,
) -> None:
    """Migration 0006 creates ai_token_usage_events with checks, cascade FK, and composite index."""
    await run_migrations(
        clean_pg_url,
        migrations_dir=DEFAULT_MIGRATIONS_DIR,
        max_retries=2,
        retry_delay_seconds=0.1,
    )

    conn = await asyncpg.connect(clean_pg_url)
    try:
        user_id = await conn.fetchval(
            """
            INSERT INTO users (email, display_name, email_verified_at)
            VALUES ('events-check@wikime.dev', 'Events Check', CURRENT_TIMESTAMP)
            RETURNING id;
            """
        )

        event_id = await conn.fetchval(
            """
            INSERT INTO ai_token_usage_events (
                user_id, prompt_tokens, completion_tokens, total_tokens
            )
            VALUES ($1, 10, 20, 30)
            RETURNING id;
            """,
            user_id,
        )
        assert event_id is not None

        for bad_col in ("prompt_tokens", "completion_tokens", "total_tokens"):
            vals = {"prompt_tokens": 0, "completion_tokens": 0, "total_tokens": 0}
            vals[bad_col] = -1
            with pytest.raises(asyncpg.CheckViolationError):
                await conn.execute(
                    """
                    INSERT INTO ai_token_usage_events (
                        user_id, prompt_tokens, completion_tokens, total_tokens
                    )
                    VALUES ($1, $2, $3, $4);
                    """,
                    user_id,
                    vals["prompt_tokens"],
                    vals["completion_tokens"],
                    vals["total_tokens"],
                )

        events_idx = await conn.fetchval(
            """
            SELECT indexdef FROM pg_indexes
            WHERE schemaname = 'public'
              AND tablename = 'ai_token_usage_events'
              AND indexname = 'idx_ai_token_usage_events_user_created';
            """
        )
        assert events_idx is not None
        assert "user_id" in events_idx
        assert "created_at DESC" in events_idx

        # Cascade delete when user is removed
        await conn.execute("DELETE FROM users WHERE id = $1;", user_id)
        remaining = await conn.fetchval(
            "SELECT COUNT(*) FROM ai_token_usage_events WHERE user_id = $1;",
            user_id,
        )
        assert remaining == 0
    finally:
        await conn.close()


@pytest.mark.asyncio
async def test_migration_0007_v2_source_evidence_and_builds(
    clean_pg_url: str, tmp_path: Path
) -> None:
    """Migration 0007 adds v2 source/evidence/build tables idempotently without checksum drift or baseline data loss."""
    pre_0007_dir = tmp_path / "migrations_0001_0006"
    pre_0007_dir.mkdir()
    prior_migrations = (
        "0001_initial_auth_schema.sql",
        "0002_signup_oauth_and_outbox.sql",
        "0003_outbox_worker_lease_and_delivery.sql",
        "0004_knowledge_ingestion_and_recall.sql",
        "0005_user_preferences_and_token_usage.sql",
        "0006_token_usage_windows.sql",
    )
    for filename in prior_migrations:
        (pre_0007_dir / filename).write_text(
            (DEFAULT_MIGRATIONS_DIR / filename).read_text(encoding="utf-8"),
            encoding="utf-8",
        )

    applied_pre = await run_migrations(
        clean_pg_url,
        migrations_dir=pre_0007_dir,
        max_retries=2,
        retry_delay_seconds=0.1,
    )
    assert applied_pre == list(prior_migrations)

    conn = await asyncpg.connect(clean_pg_url)
    try:
        prior_checksums = {
            row["version"]: row["checksum"]
            for row in await conn.fetch(
                "SELECT version, checksum FROM schema_migrations;"
            )
        }

        org_id = await conn.fetchval(
            "INSERT INTO organizations (name) VALUES ('V2Org') RETURNING id;"
        )
        ws_a = await conn.fetchval(
            "INSERT INTO workspaces (org_id, name) VALUES ($1, 'Workspace A') RETURNING id;",
            org_id,
        )
        ws_b = await conn.fetchval(
            "INSERT INTO workspaces (org_id, name) VALUES ($1, 'Workspace B') RETURNING id;",
            org_id,
        )
        user_a = await conn.fetchval(
            """
            INSERT INTO users (email, display_name, email_verified_at)
            VALUES ('v2-a@wikime.dev', 'User A', CURRENT_TIMESTAMP)
            RETURNING id;
            """
        )
        user_b = await conn.fetchval(
            """
            INSERT INTO users (email, display_name, email_verified_at)
            VALUES ('v2-b@wikime.dev', 'User B', CURRENT_TIMESTAMP)
            RETURNING id;
            """
        )

        item_id = await conn.fetchval(
            """
            INSERT INTO items (org_id, workspace_id, user_id, title, lifecycle_status)
            VALUES ($1, $2, $3, 'Legacy V1 Item', 'INDEXED')
            RETURNING id;
            """,
            org_id,
            ws_a,
            user_a,
        )
        item_version_id = await conn.fetchval(
            """
            INSERT INTO item_versions (item_id, workspace_id, user_id, version_number, title, status)
            VALUES ($1, $2, $3, 1, 'Legacy V1 Item', 'INDEXED')
            RETURNING id;
            """,
            item_id,
            ws_a,
            user_a,
        )
        await conn.execute(
            "UPDATE items SET current_version_id = $1 WHERE id = $2;",
            item_version_id,
            item_id,
        )
        legacy_chunk_id = await conn.fetchval(
            """
            INSERT INTO memory_chunks (
                item_id, item_version_id, workspace_id, user_id, chunk_index, chunk_text
            )
            VALUES ($1, $2, $3, $4, 0, 'Legacy baseline chunk text')
            RETURNING id;
            """,
            item_id,
            item_version_id,
            ws_a,
            user_a,
        )
    finally:
        await conn.close()

    # Apply 0007 via run_migrations, then verify idempotency via both run_migrations and raw DDL replay
    applied_0007 = await run_migrations(
        clean_pg_url,
        migrations_dir=DEFAULT_MIGRATIONS_DIR,
        max_retries=2,
        retry_delay_seconds=0.1,
    )
    assert applied_0007 == [
        "0007_v2_source_evidence_and_builds.sql",
        "0008_v2_tag_sync_and_access.sql",
        "0009_v2_embedding_generations.sql",
        "0010_neon_sleep_webhook_inbox_and_email_reconcile.sql",
        "0011_v1_049_chat_ingest_preferences.sql",
        "0012_knowledge_sections_and_parity.sql",
        "0013_ingestion_three_layer_model.sql",
        "0014_generation_manifest.sql",
    ]

    reapplied_0007 = await run_migrations(
        clean_pg_url,
        migrations_dir=DEFAULT_MIGRATIONS_DIR,
        max_retries=2,
        retry_delay_seconds=0.1,
    )
    assert reapplied_0007 == []

    migration_0007_sql = (
        DEFAULT_MIGRATIONS_DIR / "0007_v2_source_evidence_and_builds.sql"
    ).read_text(encoding="utf-8")

    conn = await asyncpg.connect(clean_pg_url)
    try:
        # Direct SQL replay is idempotent
        await conn.execute(migration_0007_sql)

        # Zero checksum drift on 0001..0006
        for version, expected_checksum in prior_checksums.items():
            actual_checksum = await conn.fetchval(
                "SELECT checksum FROM schema_migrations WHERE version = $1;",
                version,
            )
            assert actual_checksum == expected_checksum

        # Baseline users, items, and memory_chunks preserved untouched
        assert await conn.fetchval("SELECT COUNT(*) FROM users;") == 2
        preserved_item = await conn.fetchrow(
            """
            SELECT title, lifecycle_status, active_knowledge_build_id, knowledge_revision
            FROM items
            WHERE id = $1;
            """,
            item_id,
        )
        assert preserved_item is not None
        assert preserved_item["title"] == "Legacy V1 Item"
        assert preserved_item["lifecycle_status"] == "INDEXED"
        assert preserved_item["active_knowledge_build_id"] is None
        assert preserved_item["knowledge_revision"] == 0

        assert (
            await conn.fetchval(
                "SELECT knowledge_revision FROM workspaces WHERE id = $1;",
                ws_a,
            )
            == 0
        )
        assert (
            await conn.fetchval(
                "SELECT chunk_text FROM memory_chunks WHERE id = $1;",
                legacy_chunk_id,
            )
            == "Legacy baseline chunk text"
        )

        # Create v2 source revisions for tenant A and tenant B
        rev_a1 = await conn.fetchval(
            """
            INSERT INTO knowledge_source_revisions (
                workspace_id, user_id, source_kind, exact_text, exact_sha256, provenance_quality
            )
            VALUES ($1, $2, 'pasted_text', 'Alpha token is XYZ_123.', 'sha-a1', 'exact_original')
            RETURNING id;
            """,
            ws_a,
            user_a,
        )
        rev_a2 = await conn.fetchval(
            """
            INSERT INTO knowledge_source_revisions (
                workspace_id, user_id, source_kind, exact_text, exact_sha256,
                predecessor_revision_id, provenance_quality
            )
            VALUES ($1, $2, 'correction', 'Alpha token is XYZ_456.', 'sha-a2', $3, 'user_correction')
            RETURNING id;
            """,
            ws_a,
            user_a,
            rev_a1,
        )
        rev_b = await conn.fetchval(
            """
            INSERT INTO knowledge_source_revisions (
                workspace_id, user_id, source_kind, exact_text, exact_sha256
            )
            VALUES ($1, $2, 'pasted_text', 'Beta secret.', 'sha-b')
            RETURNING id;
            """,
            ws_b,
            user_b,
        )

        await conn.execute(
            """
            INSERT INTO memory_version_sources (
                item_version_id, source_revision_id, workspace_id, user_id, source_role
            )
            VALUES ($1, $2, $3, $4, 'primary');
            """,
            item_version_id,
            rev_a1,
            ws_a,
            user_a,
        )

        # Tenant-scoped FK rejects cross-workspace and cross-user references
        with pytest.raises(asyncpg.ForeignKeyViolationError):
            await conn.execute(
                """
                INSERT INTO memory_version_sources (
                    item_version_id, source_revision_id, workspace_id, user_id
                )
                VALUES ($1, $2, $3, $4);
                """,
                item_version_id,
                rev_a2,
                ws_b,
                user_a,
            )

        with pytest.raises(asyncpg.ForeignKeyViolationError):
            await conn.execute(
                """
                INSERT INTO memory_version_sources (
                    item_version_id, source_revision_id, workspace_id, user_id
                )
                VALUES ($1, $2, $3, $4);
                """,
                item_version_id,
                rev_b,
                ws_a,
                user_b,
            )

        block_a1 = await conn.fetchval(
            """
            INSERT INTO knowledge_blocks (
                source_revision_id, workspace_id, user_id, block_order, block_type,
                char_start, char_end, block_text
            )
            VALUES ($1, $2, $3, 0, 'paragraph', 0, 23, 'Alpha token is XYZ_123.')
            RETURNING id;
            """,
            rev_a1,
            ws_a,
            user_a,
        )
        with pytest.raises(asyncpg.ForeignKeyViolationError):
            await conn.execute(
                """
                INSERT INTO knowledge_blocks (
                    source_revision_id, workspace_id, user_id, block_order, block_type,
                    char_start, char_end, block_text
                )
                VALUES ($1, $2, $3, 1, 'paragraph', 0, 5, 'cross');
                """,
                rev_a1,
                ws_b,
                user_a,
            )

        assertion_a1 = await conn.fetchval(
            """
            INSERT INTO knowledge_assertions (
                source_revision_id, workspace_id, user_id, assertion_kind,
                assertion_text, manifest_fingerprint
            )
            VALUES ($1, $2, $3, 'fact', 'Alpha token is XYZ_123.', 'fp-a1')
            RETURNING id;
            """,
            rev_a1,
            ws_a,
            user_a,
        )
        assertion_a2 = await conn.fetchval(
            """
            INSERT INTO knowledge_assertions (
                source_revision_id, workspace_id, user_id, assertion_kind,
                assertion_text, manifest_fingerprint
            )
            VALUES ($1, $2, $3, 'fact', 'Alpha token is XYZ_456.', 'fp-a2')
            RETURNING id;
            """,
            rev_a2,
            ws_a,
            user_a,
        )
        assertion_b = await conn.fetchval(
            """
            INSERT INTO knowledge_assertions (
                source_revision_id, workspace_id, user_id, assertion_kind,
                assertion_text, manifest_fingerprint
            )
            VALUES ($1, $2, $3, 'fact', 'Beta secret.', 'fp-b')
            RETURNING id;
            """,
            rev_b,
            ws_b,
            user_b,
        )

        # Valid assertion_evidence vs cross-tenant assertion_evidence
        await conn.execute(
            """
            INSERT INTO assertion_evidence (
                assertion_id, source_revision_id, block_id, workspace_id, user_id,
                char_start, char_end, quotation
            )
            VALUES ($1, $2, $3, $4, $5, 0, 23, 'Alpha token is XYZ_123.');
            """,
            assertion_a1,
            rev_a1,
            block_a1,
            ws_a,
            user_a,
        )
        with pytest.raises(asyncpg.ForeignKeyViolationError):
            await conn.execute(
                """
                INSERT INTO assertion_evidence (
                    assertion_id, source_revision_id, block_id, workspace_id, user_id,
                    char_start, char_end, quotation
                )
                VALUES ($1, $2, $3, $4, $5, 0, 5, 'cross');
                """,
                assertion_b,
                rev_a1,
                block_a1,
                ws_a,
                user_a,
            )

        # Assertion relationships and memory_version_assertions
        rel_id = await conn.fetchval(
            """
            INSERT INTO assertion_relationships (
                workspace_id, user_id, incoming_assertion_id, existing_assertion_id,
                relationship_type, requires_resolution, resolution_status, resolution_action,
                decision_actor_id, decision_at, decision_revision
            )
            VALUES (
                $1, $2, $3, $4, 'SUPERSEDES', TRUE, 'RESOLVED', 'REPLACE_EXISTING',
                $2, CURRENT_TIMESTAMP, 1
            )
            RETURNING id;
            """,
            ws_a,
            user_a,
            assertion_a2,
            assertion_a1,
        )
        with pytest.raises(asyncpg.CheckViolationError):
            await conn.execute(
                """
                INSERT INTO assertion_relationships (
                    workspace_id, user_id, incoming_assertion_id, existing_assertion_id,
                    relationship_type
                )
                VALUES ($1, $2, $3, $3, 'DUPLICATE');
                """,
                ws_a,
                user_a,
                assertion_a1,
            )
        with pytest.raises(asyncpg.ForeignKeyViolationError):
            await conn.execute(
                """
                INSERT INTO assertion_relationships (
                    workspace_id, user_id, incoming_assertion_id, existing_assertion_id,
                    relationship_type
                )
                VALUES ($1, $2, $3, $4, 'UNRELATED');
                """,
                ws_a,
                user_a,
                assertion_a2,
                assertion_b,
            )

        await conn.execute(
            """
            INSERT INTO memory_version_assertions (
                item_version_id, assertion_id, workspace_id, user_id,
                inclusion_status, superseded_by_assertion_id, relationship_id,
                decision_actor_id, decision_at, decision_revision
            )
            VALUES (
                $1, $2, $3, $4, 'SUPERSEDED', $5, $6, $4, CURRENT_TIMESTAMP, 1
            );
            """,
            item_version_id,
            assertion_a1,
            ws_a,
            user_a,
            assertion_a2,
            rel_id,
        )
        with pytest.raises(asyncpg.ForeignKeyViolationError):
            await conn.execute(
                """
                INSERT INTO memory_version_assertions (
                    item_version_id, assertion_id, workspace_id, user_id
                )
                VALUES ($1, $2, $3, $4);
                """,
                item_version_id,
                assertion_b,
                ws_a,
                user_a,
            )

        # Two knowledge_index_builds coexist for the same item_version_id without collisions
        build_1 = await conn.fetchval(
            """
            INSERT INTO knowledge_index_builds (
                item_id, item_version_id, workspace_id, user_id,
                manifest_fingerprint, expected_chunk_count, state, activated_at
            )
            VALUES ($1, $2, $3, $4, 'build-fp-1', 1, 'ACTIVE', CURRENT_TIMESTAMP)
            RETURNING id;
            """,
            item_id,
            item_version_id,
            ws_a,
            user_a,
        )
        build_2 = await conn.fetchval(
            """
            INSERT INTO knowledge_index_builds (
                item_id, item_version_id, workspace_id, user_id,
                manifest_fingerprint, expected_chunk_count, state
            )
            VALUES ($1, $2, $3, $4, 'build-fp-2', 1, 'BUILDING')
            RETURNING id;
            """,
            item_id,
            item_version_id,
            ws_a,
            user_a,
        )
        assert build_1 != build_2

        chunk_1 = await conn.fetchval(
            """
            INSERT INTO knowledge_chunks (
                build_id, item_id, item_version_id, source_revision_id,
                workspace_id, user_id, chunk_index, exact_text, contextual_prefix,
                retrieval_text, exact_token_count, retrieval_token_count
            )
            VALUES (
                $1, $2, $3, $4, $5, $6, 0,
                'Alpha token is XYZ_123.', 'Context: ',
                'Context: Alpha token is XYZ_123.', 6, 8
            )
            RETURNING id;
            """,
            build_1,
            item_id,
            item_version_id,
            rev_a1,
            ws_a,
            user_a,
        )
        chunk_2 = await conn.fetchval(
            """
            INSERT INTO knowledge_chunks (
                build_id, item_id, item_version_id, source_revision_id,
                workspace_id, user_id, chunk_index, exact_text, retrieval_text
            )
            VALUES (
                $1, $2, $3, $4, $5, $6, 0,
                'Alpha token is XYZ_123.', 'Alpha token is XYZ_123.'
            )
            RETURNING id;
            """,
            build_2,
            item_id,
            item_version_id,
            rev_a1,
            ws_a,
            user_a,
        )
        assert chunk_1 != chunk_2

        # Cross-tenant chunk FK rejected
        with pytest.raises(asyncpg.ForeignKeyViolationError):
            await conn.execute(
                """
                INSERT INTO knowledge_chunks (
                    build_id, item_id, item_version_id, source_revision_id,
                    workspace_id, user_id, chunk_index, exact_text, retrieval_text
                )
                VALUES ($1, $2, $3, $4, $5, $6, 0, 'bad', 'bad');
                """,
                build_1,
                item_id,
                item_version_id,
                rev_b,
                ws_a,
                user_a,
            )

        # Dual generated tsvectors + exact identifier rows
        fts_hit = await conn.fetchval(
            """
            SELECT id FROM knowledge_chunks
            WHERE id = $1
              AND tsv_simple @@ plainto_tsquery('simple', 'XYZ_123')
              AND tsv_english @@ plainto_tsquery('english', 'token');
            """,
            chunk_1,
        )
        assert fts_hit == chunk_1

        await conn.execute(
            """
            INSERT INTO knowledge_chunk_identifiers (
                build_id, chunk_id, source_revision_id, workspace_id, user_id,
                exact_identifier, folded_identifier, char_start, char_end
            )
            VALUES ($1, $2, $3, $4, $5, 'XYZ_123', 'xyz_123', 15, 22);
            """,
            build_1,
            chunk_1,
            rev_a1,
            ws_a,
            user_a,
        )
        with pytest.raises(asyncpg.ForeignKeyViolationError):
            await conn.execute(
                """
                INSERT INTO knowledge_chunk_identifiers (
                    build_id, chunk_id, source_revision_id, workspace_id, user_id,
                    exact_identifier, folded_identifier, char_start, char_end
                )
                VALUES ($1, $2, $3, $4, $5, 'XYZ_123', 'xyz_123', 15, 22);
                """,
                build_1,
                chunk_1,
                rev_a1,
                ws_b,
                user_a,
            )

        # Verify GIN and identifier indexes exist
        index_names = {
            row["indexname"]
            for row in await conn.fetch(
                """
                SELECT indexname
                FROM pg_indexes
                WHERE schemaname = 'public'
                  AND tablename IN ('knowledge_chunks', 'knowledge_chunk_identifiers', 'knowledge_jobs');
                """
            )
        }
        assert {
            "idx_knowledge_chunks_tsv_simple_gin",
            "idx_knowledge_chunks_tsv_english_gin",
            "idx_kci_workspace_exact",
            "idx_kci_workspace_folded",
            "uq_knowledge_jobs_idempotency",
        }.issubset(index_names)

        # items.active_knowledge_build_id and ingest_drafts v2 columns
        await conn.execute(
            "UPDATE items SET active_knowledge_build_id = $1, knowledge_revision = 1 WHERE id = $2;",
            build_1,
            item_id,
        )
        assert (
            await conn.fetchval(
                "SELECT active_knowledge_build_id FROM items WHERE id = $1;",
                item_id,
            )
            == build_1
        )

        draft_id = await conn.fetchval(
            """
            INSERT INTO ingest_drafts (
                workspace_id, user_id, source_revision_id, analyzed_source_revision_id,
                analyzed_manifest_fingerprint, analyzed_knowledge_revision
            )
            VALUES ($1, $2, $3, $3, 'fp-a1', 1)
            RETURNING id;
            """,
            ws_a,
            user_a,
            rev_a1,
        )
        assert draft_id is not None

        # knowledge_jobs checkpoint + idempotency columns and partial unique index
        await conn.execute(
            """
            INSERT INTO knowledge_jobs (
                ingest_id, workspace_id, user_id, job_type, source_revision_id,
                build_id, manifest_fingerprint, checkpoint_json, idempotency_key
            )
            VALUES ($1, $2, $3, 'PUBLISH_MEMORY', $4, $5, 'build-fp-1', '{"stage":"chunks"}'::jsonb, NULL);
            """,
            draft_id,
            ws_a,
            user_a,
            rev_a1,
            build_1,
        )
        await conn.execute(
            """
            INSERT INTO knowledge_jobs (
                ingest_id, workspace_id, user_id, job_type, source_revision_id,
                build_id, manifest_fingerprint, checkpoint_json, idempotency_key
            )
            VALUES ($1, $2, $3, 'PUBLISH_MEMORY', $4, $5, 'build-fp-1', '{"stage":"chunks"}'::jsonb, NULL);
            """,
            draft_id,
            ws_a,
            user_a,
            rev_a1,
            build_1,
        )
        await conn.execute(
            """
            INSERT INTO knowledge_jobs (
                ingest_id, workspace_id, user_id, job_type, source_revision_id,
                build_id, manifest_fingerprint, checkpoint_json, idempotency_key
            )
            VALUES ($1, $2, $3, 'PUBLISH_MEMORY', $4, $5, 'build-fp-1', '{"stage":"validated"}'::jsonb, 'idem-1');
            """,
            draft_id,
            ws_a,
            user_a,
            rev_a1,
            build_1,
        )
        with pytest.raises(asyncpg.UniqueViolationError):
            await conn.execute(
                """
                INSERT INTO knowledge_jobs (
                    ingest_id, workspace_id, user_id, job_type, source_revision_id,
                    build_id, manifest_fingerprint, idempotency_key
                )
                VALUES ($1, $2, $3, 'PUBLISH_MEMORY', $4, $5, 'build-fp-1', 'idem-1');
                """,
                draft_id,
                ws_a,
                user_a,
                rev_a1,
                build_1,
            )
    finally:
        await conn.close()


@pytest.mark.asyncio
async def test_migration_0008_v2_tag_sync_and_access(
    clean_pg_url: str, tmp_path: Path
) -> None:
    """Migration 0008 adds tenant item tag and vector sync job tables with strict constraints and indexes."""
    pre_0008_dir = tmp_path / "migrations_0001_0007"
    pre_0008_dir.mkdir()
    for filename in (
        "0001_initial_auth_schema.sql",
        "0002_signup_oauth_and_outbox.sql",
        "0003_outbox_worker_lease_and_delivery.sql",
        "0004_knowledge_ingestion_and_recall.sql",
        "0005_user_preferences_and_token_usage.sql",
        "0006_token_usage_windows.sql",
        "0007_v2_source_evidence_and_builds.sql",
    ):
        (pre_0008_dir / filename).write_text(
            (DEFAULT_MIGRATIONS_DIR / filename).read_text(encoding="utf-8"),
            encoding="utf-8",
        )

    await run_migrations(
        clean_pg_url,
        migrations_dir=pre_0008_dir,
        max_retries=2,
        retry_delay_seconds=0.1,
    )

    conn = await asyncpg.connect(clean_pg_url)
    try:
        org_id = await conn.fetchval(
            "INSERT INTO organizations (name) VALUES ('Org0008') RETURNING id;"
        )
        ws_a = await conn.fetchval(
            "INSERT INTO workspaces (org_id, name) VALUES ($1, 'WS A') RETURNING id;",
            org_id,
        )
        ws_b = await conn.fetchval(
            "INSERT INTO workspaces (org_id, name) VALUES ($1, 'WS B') RETURNING id;",
            org_id,
        )
        user_a = await conn.fetchval(
            "INSERT INTO users (email, display_name, email_verified_at) VALUES ('a0008@wikime.dev', 'A', CURRENT_TIMESTAMP) RETURNING id;"
        )
        item_a = await conn.fetchval(
            """
            INSERT INTO items (workspace_id, user_id, title, lifecycle_status)
            VALUES ($1, $2, 'Tagged Item', 'INDEXED')
            RETURNING id;
            """,
            ws_a,
            user_a,
        )
        prior_checksums = {
            row["version"]: row["checksum"]
            for row in await conn.fetch("SELECT version, checksum FROM schema_migrations;")
        }
    finally:
        await conn.close()

    only_0008_dir = tmp_path / "migrations_0001_0008"
    only_0008_dir.mkdir()
    for p in pre_0008_dir.iterdir():
        (only_0008_dir / p.name).write_text(p.read_text(encoding="utf-8"), encoding="utf-8")
    migration_0008_sql = (
        DEFAULT_MIGRATIONS_DIR / "0008_v2_tag_sync_and_access.sql"
    ).read_text(encoding="utf-8")
    (only_0008_dir / "0008_v2_tag_sync_and_access.sql").write_text(
        migration_0008_sql, encoding="utf-8"
    )

    applied = await run_migrations(
        clean_pg_url,
        migrations_dir=only_0008_dir,
        max_retries=2,
        retry_delay_seconds=0.1,
    )
    assert applied == ["0008_v2_tag_sync_and_access.sql"]
    assert (
        await run_migrations(
            clean_pg_url,
            migrations_dir=only_0008_dir,
            max_retries=2,
            retry_delay_seconds=0.1,
        )
        == []
    )

    conn = await asyncpg.connect(clean_pg_url)
    try:
        # Raw DDL replay is idempotent
        await conn.execute(migration_0008_sql)

        for version, expected_checksum in prior_checksums.items():
            assert (
                await conn.fetchval(
                    "SELECT checksum FROM schema_migrations WHERE version = $1;",
                    version,
                )
                == expected_checksum
            )

        # Indexes exist with expected properties
        indexes = {
            row["indexname"]: row["indexdef"]
            for row in await conn.fetch(
                """
                SELECT indexname, indexdef
                FROM pg_indexes
                WHERE schemaname = 'public'
                  AND indexname IN (
                      'uq_items_tenant_id',
                      'idx_kit_tags_gin',
                      'idx_kit_workspace_user',
                      'idx_kvsj_claimable'
                  );
                """
            )
        }
        assert set(indexes) == {
            "uq_items_tenant_id",
            "idx_kit_tags_gin",
            "idx_kit_workspace_user",
            "idx_kvsj_claimable",
        }
        assert "gin (tags)" in indexes["idx_kit_tags_gin"].lower()
        assert "PENDING" in indexes["idx_kvsj_claimable"]
        assert "RUNNING" in indexes["idx_kvsj_claimable"]

        # Valid tag + job inserts succeed with expected defaults
        await conn.execute(
            """
            INSERT INTO knowledge_item_tags (item_id, workspace_id, user_id, tags)
            VALUES ($1, $2, $3, ARRAY['finance', 'q4']);
            """,
            item_a,
            ws_a,
            user_a,
        )
        tag_row = await conn.fetchrow(
            "SELECT tags, tag_revision FROM knowledge_item_tags WHERE item_id = $1;",
            item_a,
        )
        assert list(tag_row["tags"]) == ["finance", "q4"]
        assert tag_row["tag_revision"] == 1

        await conn.execute(
            """
            INSERT INTO knowledge_vector_sync_jobs (item_id, workspace_id, user_id, target_revision)
            VALUES ($1, $2, $3, 1);
            """,
            item_a,
            ws_a,
            user_a,
        )
        job_row = await conn.fetchrow(
            "SELECT state, applied_revision, attempts FROM knowledge_vector_sync_jobs WHERE item_id = $1;",
            item_a,
        )
        assert job_row["state"] == "PENDING"
        assert job_row["applied_revision"] == 0
        assert job_row["attempts"] == 0

        # Cross-tenant FK rejected on both tables
        item_b = await conn.fetchval(
            """
            INSERT INTO items (workspace_id, user_id, title, lifecycle_status)
            VALUES ($1, $2, 'Tenant B Item', 'INDEXED')
            RETURNING id;
            """,
            ws_b,
            user_a,
        )
        with pytest.raises(asyncpg.ForeignKeyViolationError):
            await conn.execute(
                """
                INSERT INTO knowledge_item_tags (item_id, workspace_id, user_id, tags)
                VALUES ($1, $2, $3, ARRAY['bad']);
                """,
                item_b,
                ws_a,
                user_a,
            )
        with pytest.raises(asyncpg.ForeignKeyViolationError):
            await conn.execute(
                """
                INSERT INTO knowledge_vector_sync_jobs (item_id, workspace_id, user_id, target_revision)
                VALUES ($1, $2, $3, 2);
                """,
                item_b,
                ws_a,
                user_a,
            )

        # Check constraints enforced
        with pytest.raises(asyncpg.CheckViolationError):
            await conn.execute(
                "UPDATE knowledge_item_tags SET tag_revision = 0 WHERE item_id = $1;",
                item_a,
            )
        with pytest.raises(asyncpg.CheckViolationError):
            await conn.execute(
                "UPDATE knowledge_vector_sync_jobs SET state = 'BOGUS' WHERE item_id = $1;",
                item_a,
            )
        with pytest.raises(asyncpg.CheckViolationError):
            await conn.execute(
                "UPDATE knowledge_vector_sync_jobs SET target_revision = 0 WHERE item_id = $1;",
                item_a,
            )
        with pytest.raises(asyncpg.CheckViolationError):
            await conn.execute(
                "UPDATE knowledge_vector_sync_jobs SET attempts = -1 WHERE item_id = $1;",
                item_a,
            )
    finally:
        await conn.close()


@pytest.mark.asyncio
async def test_migration_0009_v2_embedding_generations(
    clean_pg_url: str, tmp_path: Path
) -> None:
    """Migration 0009 adds nullable embedding generation columns and active partial index idempotently."""
    pre_0009_dir = tmp_path / "migrations_0001_0008"
    pre_0009_dir.mkdir()
    for filename in (
        "0001_initial_auth_schema.sql",
        "0002_signup_oauth_and_outbox.sql",
        "0003_outbox_worker_lease_and_delivery.sql",
        "0004_knowledge_ingestion_and_recall.sql",
        "0005_user_preferences_and_token_usage.sql",
        "0006_token_usage_windows.sql",
        "0007_v2_source_evidence_and_builds.sql",
        "0008_v2_tag_sync_and_access.sql",
    ):
        (pre_0009_dir / filename).write_text(
            (DEFAULT_MIGRATIONS_DIR / filename).read_text(encoding="utf-8"),
            encoding="utf-8",
        )

    await run_migrations(
        clean_pg_url,
        migrations_dir=pre_0009_dir,
        max_retries=2,
        retry_delay_seconds=0.1,
    )

    conn = await asyncpg.connect(clean_pg_url)
    try:
        org_id = await conn.fetchval(
            "INSERT INTO organizations (name) VALUES ('Org0009') RETURNING id;"
        )
        ws_id = await conn.fetchval(
            "INSERT INTO workspaces (org_id, name) VALUES ($1, 'WS 0009') RETURNING id;",
            org_id,
        )
        user_id = await conn.fetchval(
            "INSERT INTO users (email, display_name, email_verified_at) VALUES ('u0009@wikime.dev', 'U9', CURRENT_TIMESTAMP) RETURNING id;"
        )
        item_id = await conn.fetchval(
            """
            INSERT INTO items (workspace_id, user_id, title, lifecycle_status)
            VALUES ($1, $2, 'Legacy Build Item', 'INDEXED')
            RETURNING id;
            """,
            ws_id,
            user_id,
        )
        item_version_id = await conn.fetchval(
            """
            INSERT INTO item_versions (item_id, workspace_id, user_id, version_number, title)
            VALUES ($1, $2, $3, 1, 'Legacy Build Item')
            RETURNING id;
            """,
            item_id,
            ws_id,
            user_id,
        )
        legacy_build_id = await conn.fetchval(
            """
            INSERT INTO knowledge_index_builds (
                item_id, item_version_id, workspace_id, user_id,
                manifest_fingerprint, state, activated_at
            )
            VALUES ($1, $2, $3, $4, 'legacy-fp', 'ACTIVE', CURRENT_TIMESTAMP)
            RETURNING id;
            """,
            item_id,
            item_version_id,
            ws_id,
            user_id,
        )
        prior_checksums = {
            row["version"]: row["checksum"]
            for row in await conn.fetch("SELECT version, checksum FROM schema_migrations;")
        }
    finally:
        await conn.close()

    applied = await run_migrations(
        clean_pg_url,
        migrations_dir=DEFAULT_MIGRATIONS_DIR,
        max_retries=2,
        retry_delay_seconds=0.1,
    )
    assert applied == [
        "0009_v2_embedding_generations.sql",
        "0010_neon_sleep_webhook_inbox_and_email_reconcile.sql",
        "0011_v1_049_chat_ingest_preferences.sql",
        "0012_knowledge_sections_and_parity.sql",
        "0013_ingestion_three_layer_model.sql",
        "0014_generation_manifest.sql",
    ]
    assert (
        await run_migrations(
            clean_pg_url,
            migrations_dir=DEFAULT_MIGRATIONS_DIR,
            max_retries=2,
            retry_delay_seconds=0.1,
        )
        == []
    )

    migration_0009_sql = (
        DEFAULT_MIGRATIONS_DIR / "0009_v2_embedding_generations.sql"
    ).read_text(encoding="utf-8")

    conn = await asyncpg.connect(clean_pg_url)
    try:
        # Raw DDL replay is idempotent
        await conn.execute(migration_0009_sql)

        for version, expected_checksum in prior_checksums.items():
            assert (
                await conn.fetchval(
                    "SELECT checksum FROM schema_migrations WHERE version = $1;",
                    version,
                )
                == expected_checksum
            )

        # Columns exist and are nullable; pre-existing build row retains NULL
        col_rows = await conn.fetch(
            """
            SELECT column_name, data_type, is_nullable
            FROM information_schema.columns
            WHERE table_schema = 'public'
              AND table_name = 'knowledge_index_builds'
              AND column_name IN ('embedding_fingerprint', 'generation_label');
            """
        )
        cols = {r["column_name"]: r for r in col_rows}
        assert set(cols) == {"embedding_fingerprint", "generation_label"}
        assert cols["embedding_fingerprint"]["data_type"] == "text"
        assert cols["embedding_fingerprint"]["is_nullable"] == "YES"
        assert cols["generation_label"]["data_type"] == "text"
        assert cols["generation_label"]["is_nullable"] == "YES"

        legacy_row = await conn.fetchrow(
            """
            SELECT embedding_fingerprint, generation_label
            FROM knowledge_index_builds
            WHERE id = $1;
            """,
            legacy_build_id,
        )
        assert legacy_row["embedding_fingerprint"] is None
        assert legacy_row["generation_label"] is None

        # Partial index exists with WHERE state = 'ACTIVE'
        idx_def = await conn.fetchval(
            """
            SELECT indexdef
            FROM pg_indexes
            WHERE schemaname = 'public'
              AND tablename = 'knowledge_index_builds'
              AND indexname = 'idx_kib_embedding_fingerprint';
            """
        )
        assert idx_def is not None
        assert "embedding_fingerprint" in idx_def
        assert "ACTIVE" in idx_def

        # New build with explicit fingerprint + label succeeds
        new_build_id = await conn.fetchval(
            """
            INSERT INTO knowledge_index_builds (
                item_id, item_version_id, workspace_id, user_id,
                manifest_fingerprint, state, embedding_fingerprint, generation_label
            )
            VALUES ($1, $2, $3, $4, 'new-fp', 'PENDING', 'sha256-abc', 'embed-v2@2048:sha256-abc')
            RETURNING id;
            """,
            item_id,
            item_version_id,
            ws_id,
            user_id,
        )
        new_row = await conn.fetchrow(
            "SELECT embedding_fingerprint, generation_label FROM knowledge_index_builds WHERE id = $1;",
            new_build_id,
        )
        assert new_row["embedding_fingerprint"] == "sha256-abc"
        assert new_row["generation_label"] == "embed-v2@2048:sha256-abc"
    finally:
        await conn.close()


@pytest.mark.asyncio
async def test_migration_0010_webhook_inbox_and_email_reconcile(
    clean_pg_url: str, tmp_path: Path
) -> None:
    """Migration 0010 creates email_webhook_inbox and email_outbox reconciliation columns/indexes idempotently."""
    pre_0010_dir = tmp_path / "migrations_0001_0009"
    pre_0010_dir.mkdir()
    for filename in (
        "0001_initial_auth_schema.sql",
        "0002_signup_oauth_and_outbox.sql",
        "0003_outbox_worker_lease_and_delivery.sql",
        "0004_knowledge_ingestion_and_recall.sql",
        "0005_user_preferences_and_token_usage.sql",
        "0006_token_usage_windows.sql",
        "0007_v2_source_evidence_and_builds.sql",
        "0008_v2_tag_sync_and_access.sql",
        "0009_v2_embedding_generations.sql",
    ):
        (pre_0010_dir / filename).write_text(
            (DEFAULT_MIGRATIONS_DIR / filename).read_text(encoding="utf-8"),
            encoding="utf-8",
        )

    await run_migrations(
        clean_pg_url,
        migrations_dir=pre_0010_dir,
        max_retries=2,
        retry_delay_seconds=0.1,
    )

    conn = await asyncpg.connect(clean_pg_url)
    try:
        user_id = await conn.fetchval(
            """
            INSERT INTO users (email, display_name, email_verified_at)
            VALUES ('u0010@wikime.dev', 'U10', CURRENT_TIMESTAMP)
            RETURNING id;
            """
        )
        outbox_id = await conn.fetchval(
            """
            INSERT INTO email_outbox (
                user_id, event_key, template_type, recipient_email, recipient_name,
                delivery_status, resend_message_id, accepted_at, provider_delivery_status
            )
            VALUES (
                $1, 'welcome:u0010', 'welcome', 'u0010@wikime.dev', 'U10',
                'accepted', 're_msg_001', CURRENT_TIMESTAMP, 'accepted'
            )
            RETURNING id;
            """,
            user_id,
        )
        prior_checksums = {
            row["version"]: row["checksum"]
            for row in await conn.fetch("SELECT version, checksum FROM schema_migrations;")
        }
    finally:
        await conn.close()

    applied = await run_migrations(
        clean_pg_url,
        migrations_dir=DEFAULT_MIGRATIONS_DIR,
        max_retries=2,
        retry_delay_seconds=0.1,
    )
    assert applied == [
        "0010_neon_sleep_webhook_inbox_and_email_reconcile.sql",
        "0011_v1_049_chat_ingest_preferences.sql",
        "0012_knowledge_sections_and_parity.sql",
        "0013_ingestion_three_layer_model.sql",
        "0014_generation_manifest.sql",
    ]
    assert (
        await run_migrations(
            clean_pg_url,
            migrations_dir=DEFAULT_MIGRATIONS_DIR,
            max_retries=2,
            retry_delay_seconds=0.1,
        )
        == []
    )

    migration_0010_sql = (
        DEFAULT_MIGRATIONS_DIR / "0010_neon_sleep_webhook_inbox_and_email_reconcile.sql"
    ).read_text(encoding="utf-8")

    conn = await asyncpg.connect(clean_pg_url)
    try:
        # Raw DDL replay is idempotent
        await conn.execute(migration_0010_sql)

        for version, expected_checksum in prior_checksums.items():
            assert (
                await conn.fetchval(
                    "SELECT checksum FROM schema_migrations WHERE version = $1;",
                    version,
                )
                == expected_checksum
            )

        # Verify email_webhook_inbox columns
        inbox_cols = {
            row["column_name"]: row
            for row in await conn.fetch(
                """
                SELECT column_name, data_type, is_nullable
                FROM information_schema.columns
                WHERE table_schema = 'public'
                  AND table_name = 'email_webhook_inbox';
                """
            )
        }
        assert {
            "id",
            "provider",
            "event_id",
            "provider_event_at",
            "email_id",
            "event_type",
            "raw_payload",
            "applied_at",
            "outbox_id",
            "created_at",
        }.issubset(inbox_cols)

        # Verify email_outbox reconciliation columns and defaults on existing row
        outbox_row = await conn.fetchrow(
            """
            SELECT last_provider_event_at, last_event_id, reconciliation_audit
            FROM email_outbox
            WHERE id = $1;
            """,
            outbox_id,
        )
        assert outbox_row is not None
        assert outbox_row["last_provider_event_at"] is None
        assert outbox_row["last_event_id"] is None
        assert outbox_row["reconciliation_audit"] == "[]"

        # Verify 0003 CHECK constraints remain intact (including needs_reconciliation)
        constraint_names = {
            row["conname"]
            for row in await conn.fetch(
                """
                SELECT conname
                FROM pg_constraint
                WHERE conrelid = 'email_outbox'::regclass
                  AND contype = 'c';
                """
            )
        }
        assert "chk_email_outbox_delivery_status" in constraint_names
        assert "chk_email_outbox_provider_delivery_status" in constraint_names

        # Verify indexes exist with expected partial predicates
        indexes = {
            row["indexname"]: row["indexdef"]
            for row in await conn.fetch(
                """
                SELECT indexname, indexdef
                FROM pg_indexes
                WHERE schemaname = 'public'
                  AND indexname IN (
                      'idx_email_webhook_inbox_email_order',
                      'idx_email_webhook_inbox_unapplied',
                      'idx_email_outbox_resend_message_id',
                      'idx_email_outbox_accepted_reconcile'
                  );
                """
            )
        }
        assert set(indexes) == {
            "idx_email_webhook_inbox_email_order",
            "idx_email_webhook_inbox_unapplied",
            "idx_email_outbox_resend_message_id",
            "idx_email_outbox_accepted_reconcile",
        }
        assert "applied_at IS NULL" in indexes["idx_email_webhook_inbox_unapplied"]
        assert "resend_message_id IS NOT NULL" in indexes["idx_email_outbox_resend_message_id"]
        assert "delivered_at IS NULL" in indexes["idx_email_outbox_accepted_reconcile"]

        # Verify unique (provider, event_id) constraint and ON DELETE SET NULL
        await conn.execute(
            """
            INSERT INTO email_webhook_inbox (
                event_id, provider_event_at, email_id, event_type, raw_payload, outbox_id
            )
            VALUES (
                'svix_evt_1', CURRENT_TIMESTAMP, 're_msg_001', 'email.delivered',
                '{"type":"email.delivered"}'::jsonb, $1
            );
            """,
            outbox_id,
        )
        with pytest.raises(asyncpg.UniqueViolationError):
            await conn.execute(
                """
                INSERT INTO email_webhook_inbox (
                    provider, event_id, provider_event_at, email_id, event_type
                )
                VALUES (
                    'resend', 'svix_evt_1', CURRENT_TIMESTAMP, 're_msg_001', 'email.delivered'
                );
                """
            )

        await conn.execute("DELETE FROM email_outbox WHERE id = $1;", outbox_id)
        linked_outbox_id = await conn.fetchval(
            "SELECT outbox_id FROM email_webhook_inbox WHERE event_id = 'svix_evt_1';"
        )
        assert linked_outbox_id is None
    finally:
        await conn.close()


@pytest.mark.asyncio
async def test_migration_0011_v1_049_chat_ingest_preferences(
    clean_pg_url: str, tmp_path: Path
) -> None:
    """Migration 0011 adds ingest_drafts.conversation_id, user chat preferences, and chunk line ranges idempotently."""
    pre_0011_dir = tmp_path / "migrations_0001_0010"
    pre_0011_dir.mkdir()
    for filename in (
        "0001_initial_auth_schema.sql",
        "0002_signup_oauth_and_outbox.sql",
        "0003_outbox_worker_lease_and_delivery.sql",
        "0004_knowledge_ingestion_and_recall.sql",
        "0005_user_preferences_and_token_usage.sql",
        "0006_token_usage_windows.sql",
        "0007_v2_source_evidence_and_builds.sql",
        "0008_v2_tag_sync_and_access.sql",
        "0009_v2_embedding_generations.sql",
        "0010_neon_sleep_webhook_inbox_and_email_reconcile.sql",
    ):
        (pre_0011_dir / filename).write_text(
            (DEFAULT_MIGRATIONS_DIR / filename).read_text(encoding="utf-8"),
            encoding="utf-8",
        )

    await run_migrations(
        clean_pg_url,
        migrations_dir=pre_0011_dir,
        max_retries=2,
        retry_delay_seconds=0.1,
    )

    applied = await run_migrations(
        clean_pg_url,
        migrations_dir=DEFAULT_MIGRATIONS_DIR,
        max_retries=2,
        retry_delay_seconds=0.1,
    )
    assert applied == [
        "0011_v1_049_chat_ingest_preferences.sql",
        "0012_knowledge_sections_and_parity.sql",
        "0013_ingestion_three_layer_model.sql",
        "0014_generation_manifest.sql",
    ]
    assert (
        await run_migrations(
            clean_pg_url,
            migrations_dir=DEFAULT_MIGRATIONS_DIR,
            max_retries=2,
            retry_delay_seconds=0.1,
        )
        == []
    )

    migration_0011_sql = (
        DEFAULT_MIGRATIONS_DIR / "0011_v1_049_chat_ingest_preferences.sql"
    ).read_text(encoding="utf-8")

    conn = await asyncpg.connect(clean_pg_url)
    try:
        # Raw DDL replay is idempotent
        await conn.execute(migration_0011_sql)

        user_id = await conn.fetchval(
            """
            INSERT INTO users (email, display_name, email_verified_at)
            VALUES ('u0011@wikime.dev', 'U11', CURRENT_TIMESTAMP)
            RETURNING id;
            """
        )
        prefs = await conn.fetchrow(
            """
            SELECT preferred_model_profile, preferred_effort_everyday, preferred_effort_reasoning
            FROM users WHERE id = $1;
            """,
            user_id,
        )
        assert prefs is not None
        assert prefs["preferred_model_profile"] == "everyday"
        assert prefs["preferred_effort_everyday"] == "low"
        assert prefs["preferred_effort_reasoning"] == "high"

        with pytest.raises(asyncpg.CheckViolationError):
            await conn.execute(
                "UPDATE users SET preferred_model_profile = 'invalid' WHERE id = $1;",
                user_id,
            )

        org_id = await conn.fetchval(
            "INSERT INTO organizations (name) VALUES ('Org 11') RETURNING id;"
        )
        ws_id = await conn.fetchval(
            "INSERT INTO workspaces (org_id, name) VALUES ($1, 'WS 11') RETURNING id;",
            org_id,
        )
        conv_id = await conn.fetchval(
            "INSERT INTO conversations (workspace_id, user_id, title) VALUES ($1, $2, 'Upload chat') RETURNING id;",
            ws_id,
            user_id,
        )
        draft_id = await conn.fetchval(
            """
            INSERT INTO ingest_drafts (workspace_id, user_id, conversation_id, raw_text_input)
            VALUES ($1, $2, $3, 'hello')
            RETURNING id;
            """,
            ws_id,
            user_id,
            conv_id,
        )
        await conn.execute("DELETE FROM conversations WHERE id = $1;", conv_id)
        linked_conv = await conn.fetchval(
            "SELECT conversation_id FROM ingest_drafts WHERE id = $1;",
            draft_id,
        )
        assert linked_conv is None

        chunk_cols = {
            row["column_name"]
            for row in await conn.fetch(
                """
                SELECT column_name
                FROM information_schema.columns
                WHERE table_schema = 'public' AND table_name = 'memory_chunks';
                """
            )
        }
        assert {"line_start", "line_end"}.issubset(chunk_cols)
    finally:
        await conn.close()
