"""WikiMe Database One-Shot Migration and Owner-Seeding CLI (`wikime-db-migrate`).

Provides idempotent PostgreSQL lifecycle commands:
1. `migrate`: Waits for PostgreSQL, acquires an advisory lock, applies unapplied
   forward-only SQL migrations from `migrations/*.sql` inside transactions, and
   verifies SHA-256 checksums in `schema_migrations`.
2. `seed-owner`: Waits for PostgreSQL and idempotently seeds the initial owner
   organization, workspace, user, Argon2id credentials, and membership without
   ever overwriting existing user credentials.
"""

from __future__ import annotations

import argparse
import asyncio
import hashlib
import logging
import os
import re
import ssl
import sys
from pathlib import Path
from typing import Any
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit

logging.basicConfig(
    level=logging.INFO,
    format="[%(asctime)s] [%(levelname)s] [wikime-db-migrate] %(message)s",
    datefmt="%Y-%m-%d %H:%M:%S",
    handlers=[logging.StreamHandler(sys.stdout)],
)
logger = logging.getLogger("wikime-db-migrate")

DEFAULT_POSTGRES_URL = "postgresql://wikime_dev:wikime_dev_secret@postgres:5432/wikime"
DEFAULT_QDRANT_URL = "http://qdrant:6333"
DEFAULT_QDRANT_COLLECTION_NAME = "wikime_memories_v1_2048"
DEFAULT_EMBEDDING_DIMENSION = 2048
DEFAULT_MIGRATIONS_DIR = Path(__file__).resolve().parent / "migrations"
MIGRATION_ADVISORY_LOCK_ID = 849201736

SCHEMA_MIGRATIONS_DDL = """
CREATE TABLE IF NOT EXISTS schema_migrations (
    version TEXT PRIMARY KEY,
    checksum TEXT NOT NULL,
    applied_at TIMESTAMPTZ NOT NULL DEFAULT CURRENT_TIMESTAMP
);
""".strip()

try:
    from pydantic_settings import BaseSettings, SettingsConfigDict

    class Settings(BaseSettings):
        """Configuration loaded from environment variables."""

        model_config = SettingsConfigDict(
            env_prefix="",
            case_sensitive=False,
            extra="ignore",
        )
        postgres_url: str = DEFAULT_POSTGRES_URL
        postgres_user: str | None = None
        postgres_migrate_user: str | None = None
        qdrant_url: str = DEFAULT_QDRANT_URL
        qdrant_api_key: str | None = None
        qdrant_collection_name: str = DEFAULT_QDRANT_COLLECTION_NAME
        embedding_dimension: int = DEFAULT_EMBEDDING_DIMENSION
        max_retries: int = 60
        retry_delay_seconds: float = 2.0
        owner_email: str | None = None
        owner_password_hash: str | None = None
        owner_display_name: str = "Owner"
        default_org_name: str = "WikiMe"
        default_workspace_name: str = "Personal"

except ImportError:

    class Settings:  # type: ignore[no-redef]
        """Fallback configuration loader when pydantic-settings is unavailable."""

        def __init__(self) -> None:
            self.postgres_url: str = os.getenv("POSTGRES_URL", DEFAULT_POSTGRES_URL)
            self.postgres_user: str | None = os.getenv("POSTGRES_USER")
            self.postgres_migrate_user: str | None = os.getenv("POSTGRES_MIGRATE_USER")
            self.qdrant_url: str = os.getenv("QDRANT_URL", DEFAULT_QDRANT_URL)
            self.qdrant_api_key: str | None = os.getenv("QDRANT_API_KEY") or None
            self.qdrant_collection_name: str = os.getenv(
                "QDRANT_COLLECTION_NAME", DEFAULT_QDRANT_COLLECTION_NAME
            )
            self.embedding_dimension: int = int(
                os.getenv("EMBEDDING_DIMENSION", str(DEFAULT_EMBEDDING_DIMENSION))
            )
            self.max_retries: int = int(os.getenv("MAX_RETRIES", "60"))
            self.retry_delay_seconds: float = float(
                os.getenv("RETRY_DELAY_SECONDS", "2.0")
            )
            self.owner_email: str | None = os.getenv("OWNER_EMAIL")
            self.owner_password_hash: str | None = os.getenv("OWNER_PASSWORD_HASH")
            self.owner_display_name: str = os.getenv("OWNER_DISPLAY_NAME", "Owner")
            self.default_org_name: str = os.getenv("DEFAULT_ORG_NAME", "WikiMe")
            self.default_workspace_name: str = os.getenv(
                "DEFAULT_WORKSPACE_NAME", "Personal"
            )


_PG_IDENTIFIER_RE = re.compile(r"^[a-z_][a-z0-9_]*$")


def _redact_postgres_url(postgres_url: str) -> str:
    """Return PostgreSQL target without embedded credentials for safe logging."""
    if not postgres_url or not postgres_url.strip():
        return "<empty>"
    try:
        parts = urlsplit(postgres_url.strip())
    except ValueError:
        return "<invalid-postgres-url>"

    host_part = parts.netloc.rsplit("@", 1)[-1]
    query_part = ""
    if parts.query:
        safe_params = [
            (key, "***" if key.lower() in {"password", "sslpassword"} else value)
            for key, value in parse_qsl(parts.query, keep_blank_values=True)
        ]
        query_part = urlencode(safe_params)

    if parts.scheme and host_part:
        return urlunsplit((parts.scheme, host_part, parts.path, query_part, ""))
    if host_part:
        return f"{host_part}{parts.path}" + (f"?{query_part}" if query_part else "")
    return "<redacted>"


def normalize_postgres_url(postgres_url: str) -> str:
    """Normalize a PostgreSQL DSN for asyncpg compatibility.

    Strips the libpq-only ``channel_binding`` query parameter (which asyncpg
    otherwise forwards as an unknown PostgreSQL startup parameter) while
    preserving ``sslmode`` and all other connection parameters.
    """
    stripped = postgres_url.strip()
    if not stripped:
        return ""

    parts = urlsplit(stripped)
    if not parts.query:
        return stripped

    query_params = parse_qsl(parts.query, keep_blank_values=True)
    filtered_params = [
        (key, value)
        for key, value in query_params
        if key.lower() != "channel_binding"
    ]
    if len(filtered_params) == len(query_params):
        return stripped

    return urlunsplit(
        (
            parts.scheme,
            parts.netloc,
            parts.path,
            urlencode(filtered_params),
            parts.fragment,
        )
    )


def resolve_asyncpg_ssl(postgres_url: str) -> Any:
    """Return an explicit asyncpg ``ssl`` argument when system CA trust is needed.

    asyncpg 0.32.0 handles ``sslmode=verify-full`` / ``verify-ca`` by looking only
    for ``sslrootcert``, ``PGSSLROOTCERT``, or ``~/.postgresql/root.crt`` rather
    than falling back to system CA certificates. When ``sslmode`` requires
    certificate verification and no custom root cert file is configured, return
    ``True`` (for ``verify-full``) or a system-CA ``SSLContext`` (for
    ``verify-ca``) so asyncpg uses the container's ``ca-certificates`` bundle.
    """
    stripped = postgres_url.strip()
    if not stripped:
        return None

    parts = urlsplit(stripped)
    params = {
        key.lower(): value
        for key, value in parse_qsl(parts.query, keep_blank_values=True)
    }
    sslmode = params.get("sslmode", "").strip().lower()
    if sslmode not in {"verify-full", "verify-ca"}:
        return None

    sslrootcert = params.get("sslrootcert", "").strip()
    if sslrootcert and sslrootcert.lower() != "system":
        return None
    if os.getenv("PGSSLROOTCERT", "").strip():
        return None
    if sslrootcert.lower() != "system":
        try:
            if (Path.home() / ".postgresql" / "root.crt").is_file():
                return None
        except RuntimeError:
            pass

    if sslmode == "verify-full":
        return True

    ctx = ssl.create_default_context()
    ctx.check_hostname = False
    ctx.verify_mode = ssl.CERT_REQUIRED
    return ctx


def validate_pg_identifier(identifier: str) -> str:
    """Validate a PostgreSQL identifier to prevent SQL injection in DDL."""
    cleaned = identifier.strip()
    if not cleaned or len(cleaned) > 63 or not _PG_IDENTIFIER_RE.fullmatch(cleaned):
        raise ValueError(
            f"Invalid PostgreSQL role identifier: {identifier!r}. "
            "Must match ^[a-z_][a-z0-9_]*$ (max 63 chars)."
        )
    return cleaned


def resolve_app_role(
    postgres_user: str | None,
    postgres_migrate_user: str | None,
) -> str | None:
    """Return runtime app role when separate migrate and runtime users are configured."""
    runtime_user = (postgres_user or "").strip()
    migrate_user = (postgres_migrate_user or "").strip()
    if not runtime_user or not migrate_user or runtime_user == migrate_user:
        return None
    return validate_pg_identifier(runtime_user)


def _normalize_email(owner_email: str | None) -> str:
    """Validate and normalize the owner email address."""
    if not owner_email or not isinstance(owner_email, str):
        raise ValueError("OWNER_EMAIL is required and must be a non-empty string.")
    normalized = owner_email.strip().lower()
    local, sep, domain = normalized.partition("@")
    if not normalized or not sep or not local or not domain or " " in normalized:
        raise ValueError("OWNER_EMAIL must be a valid email address.")
    return normalized


def _validate_argon2id_hash(password_hash: str | None) -> str:
    """Validate that the provided password hash uses the Argon2id PHC format."""
    if not password_hash or not isinstance(password_hash, str):
        raise ValueError(
            "OWNER_PASSWORD_HASH is required and must be an Argon2id hash."
        )
    normalized = password_hash.strip()
    if not normalized.startswith("$argon2id$") or any(ch.isspace() for ch in normalized):
        raise ValueError(
            "OWNER_PASSWORD_HASH must be a valid '$argon2id$' hash; plaintext passwords are rejected."
        )
    return normalized


async def wait_for_postgres(
    postgres_url: str,
    max_retries: int = 60,
    retry_delay_seconds: float = 2.0,
) -> Any:
    """Wait until PostgreSQL accepts connections and return an open connection."""
    import asyncpg

    if max_retries < 1:
        raise ValueError("max_retries must be at least 1.")

    normalized_url = normalize_postgres_url(postgres_url)
    ssl_arg = resolve_asyncpg_ssl(normalized_url)
    target = _redact_postgres_url(normalized_url)
    for attempt in range(1, max_retries + 1):
        try:
            logger.info(
                "Connecting to PostgreSQL (%s, attempt %d/%d)...",
                target,
                attempt,
                max_retries,
            )
            if ssl_arg is None:
                conn = await asyncpg.connect(normalized_url)
            else:
                conn = await asyncpg.connect(normalized_url, ssl=ssl_arg)
            try:
                await conn.execute("SELECT 1;")
            except Exception:
                await conn.close()
                raise
            logger.info("Successfully connected to PostgreSQL.")
            return conn
        except (TimeoutError, OSError, asyncpg.PostgresError) as exc:
            if attempt >= max_retries:
                break
            logger.warning(
                "PostgreSQL not ready yet: %s. Retrying in %ss...",
                exc,
                retry_delay_seconds,
            )
            await asyncio.sleep(retry_delay_seconds)

    raise RuntimeError("Timed out waiting for PostgreSQL connection.")


async def _apply_single_migration(conn: Any, migration_path: Path) -> bool:
    """Verify checksum or execute a single migration file inside a transaction."""
    version = migration_path.name
    sql_script = migration_path.read_text(encoding="utf-8")
    checksum = hashlib.sha256(sql_script.encode("utf-8")).hexdigest()

    existing = await conn.fetchrow(
        "SELECT checksum FROM schema_migrations WHERE version = $1;",
        version,
    )
    if existing is not None:
        if existing["checksum"] != checksum:
            raise RuntimeError(
                f"Checksum mismatch for already-applied migration '{version}': "
                f"recorded={existing['checksum']}, current={checksum}."
            )
        logger.info("Migration '%s' already applied (checksum verified).", version)
        return False

    logger.info("Applying migration '%s'...", version)
    async with conn.transaction():
        await conn.execute(sql_script)
        await conn.execute(
            "INSERT INTO schema_migrations (version, checksum) VALUES ($1, $2);",
            version,
            checksum,
        )
    logger.info("Applied migration '%s'.", version)
    return True


async def _grant_app_role_privileges(conn: Any, app_role: str) -> None:
    """Idempotently grant least-privilege DML/sequence permissions to the runtime role."""
    validated_role = validate_pg_identifier(app_role)
    current_user = await conn.fetchval("SELECT current_user;")
    if current_user == validated_role:
        logger.info(
            "Skipping runtime role grants because current_user matches app_role (%s).",
            validated_role,
        )
        return

    logger.info(
        "Granting least-privilege runtime permissions on schema public to role '%s'...",
        validated_role,
    )
    statements = (
        f"GRANT USAGE ON SCHEMA public TO {validated_role};",
        f"GRANT SELECT, INSERT, UPDATE, DELETE ON ALL TABLES IN SCHEMA public TO {validated_role};",
        f"GRANT USAGE, SELECT ON ALL SEQUENCES IN SCHEMA public TO {validated_role};",
        f"ALTER DEFAULT PRIVILEGES IN SCHEMA public GRANT SELECT, INSERT, UPDATE, DELETE ON TABLES TO {validated_role};",
        f"ALTER DEFAULT PRIVILEGES IN SCHEMA public GRANT USAGE, SELECT ON SEQUENCES TO {validated_role};",
    )
    async with conn.transaction():
        for statement in statements:
            await conn.execute(statement)
    logger.info(
        "Least-privilege runtime permissions granted to role '%s'.",
        validated_role,
    )


async def run_migrations(
    postgres_url: str,
    migrations_dir: Path | None = None,
    max_retries: int = 60,
    retry_delay_seconds: float = 2.0,
    app_role: str | None = None,
) -> list[str]:
    """Run all pending SQL migrations under a PostgreSQL advisory lock.

    Returns the list of migration filenames newly applied during this run.
    """
    import asyncpg

    if app_role is not None:
        cleaned_role = app_role.strip()
        validated_app_role = (
            validate_pg_identifier(cleaned_role) if cleaned_role else None
        )
    else:
        validated_app_role = resolve_app_role(
            os.getenv("POSTGRES_USER"),
            os.getenv("POSTGRES_MIGRATE_USER"),
        )

    resolved_dir = (
        Path(migrations_dir) if migrations_dir is not None else DEFAULT_MIGRATIONS_DIR
    )
    if not resolved_dir.is_dir():
        raise FileNotFoundError(f"Migrations directory not found: {resolved_dir}")

    migration_files = sorted(resolved_dir.glob("*.sql"), key=lambda path: path.name)
    conn = await wait_for_postgres(
        postgres_url,
        max_retries=max_retries,
        retry_delay_seconds=retry_delay_seconds,
    )
    lock_acquired = False
    applied_versions: list[str] = []

    try:
        logger.info("Acquiring PostgreSQL migration advisory lock...")
        await conn.execute("SELECT pg_advisory_lock($1);", MIGRATION_ADVISORY_LOCK_ID)
        lock_acquired = True

        await conn.execute(SCHEMA_MIGRATIONS_DDL)

        for migration_path in migration_files:
            if await _apply_single_migration(conn, migration_path):
                applied_versions.append(migration_path.name)

        if validated_app_role is not None:
            await _grant_app_role_privileges(conn, validated_app_role)

        logger.info(
            "Migration run complete (%d newly applied, %d total files).",
            len(applied_versions),
            len(migration_files),
        )
        return applied_versions
    finally:
        if lock_acquired:
            try:
                await conn.execute(
                    "SELECT pg_advisory_unlock($1);", MIGRATION_ADVISORY_LOCK_ID
                )
            except (TimeoutError, OSError, asyncpg.PostgresError) as exc:
                logger.warning("Failed to release advisory lock cleanly: %s", exc)
        await conn.close()


async def _get_or_create_organization(conn: Any, org_name: str) -> Any:
    """Return the existing organization ID matching `org_name` or create one."""
    row = await conn.fetchrow(
        "SELECT id FROM organizations WHERE name = $1 ORDER BY created_at ASC LIMIT 1;",
        org_name,
    )
    if row is not None:
        return row["id"]

    created = await conn.fetchrow(
        "INSERT INTO organizations (name) VALUES ($1) RETURNING id;",
        org_name,
    )
    return created["id"]


async def _get_or_create_workspace(
    conn: Any, org_id: Any, workspace_name: str
) -> Any:
    """Return an existing workspace ID in `org_id` matching `workspace_name` or create one."""
    row = await conn.fetchrow(
        "SELECT id FROM workspaces WHERE org_id = $1 AND name = $2 ORDER BY created_at ASC LIMIT 1;",
        org_id,
        workspace_name,
    )
    if row is not None:
        return row["id"]

    created = await conn.fetchrow(
        "INSERT INTO workspaces (org_id, name) VALUES ($1, $2) RETURNING id;",
        org_id,
        workspace_name,
    )
    return created["id"]


async def run_seed_owner(
    postgres_url: str,
    owner_email: str | None,
    owner_password_hash: str | None,
    owner_display_name: str = "Owner",
    default_org_name: str = "WikiMe",
    default_workspace_name: str = "Personal",
    max_retries: int = 60,
    retry_delay_seconds: float = 2.0,
) -> bool:
    """Idempotently seed the initial owner user, credentials, org, and workspace.

    Returns True if a new owner user was created, or False if the owner already existed.
    Existing user records and credentials are never overwritten.
    """
    normalized_email = _normalize_email(owner_email)
    validated_hash = _validate_argon2id_hash(owner_password_hash)
    display_name = (owner_display_name or "").strip() or "Owner"
    org_name = (default_org_name or "").strip() or "WikiMe"
    workspace_name = (default_workspace_name or "").strip() or "Personal"

    conn = await wait_for_postgres(
        postgres_url,
        max_retries=max_retries,
        retry_delay_seconds=retry_delay_seconds,
    )

    try:
        async with conn.transaction():
            existing_user = await conn.fetchrow(
                "SELECT id, email_verified_at FROM users WHERE LOWER(email) = $1;",
                normalized_email,
            )

            if existing_user is not None:
                user_id = existing_user["id"]
                logger.info(
                    "Owner user '%s' already exists (id=%s); leaving existing credentials untouched.",
                    normalized_email,
                    user_id,
                )
                if existing_user["email_verified_at"] is None:
                    await conn.execute(
                        """
                        UPDATE users
                        SET email_verified_at = CURRENT_TIMESTAMP,
                            updated_at = CURRENT_TIMESTAMP
                        WHERE id = $1 AND email_verified_at IS NULL;
                        """,
                        user_id,
                    )
                    logger.info(
                        "Backfilled email_verified_at for existing owner '%s'.",
                        normalized_email,
                    )
                membership = await conn.fetchrow(
                    "SELECT workspace_id FROM workspace_members WHERE user_id = $1 LIMIT 1;",
                    user_id,
                )
                if membership is None:
                    org_id = await _get_or_create_organization(conn, org_name)
                    workspace_id = await _get_or_create_workspace(
                        conn, org_id, workspace_name
                    )
                    await conn.execute(
                        """
                        INSERT INTO workspace_members (workspace_id, user_id, role)
                        VALUES ($1, $2, 'owner')
                        ON CONFLICT (workspace_id, user_id) DO NOTHING;
                        """,
                        workspace_id,
                        user_id,
                    )
                    logger.info(
                        "Added missing default workspace membership for existing owner '%s'.",
                        normalized_email,
                    )
                return False

            org_id = await _get_or_create_organization(conn, org_name)
            workspace_row = await conn.fetchrow(
                "INSERT INTO workspaces (org_id, name) VALUES ($1, $2) RETURNING id;",
                org_id,
                workspace_name,
            )
            workspace_id = workspace_row["id"]

            user_row = await conn.fetchrow(
                """
                INSERT INTO users (email, display_name, email_verified_at)
                VALUES ($1, $2, CURRENT_TIMESTAMP)
                RETURNING id;
                """,
                normalized_email,
                display_name,
            )
            user_id = user_row["id"]

            await conn.execute(
                "INSERT INTO user_credentials (user_id, password_hash) VALUES ($1, $2);",
                user_id,
                validated_hash,
            )
            await conn.execute(
                "INSERT INTO workspace_members (workspace_id, user_id, role) VALUES ($1, $2, 'owner');",
                workspace_id,
                user_id,
            )

            logger.info(
                "Seeded owner user '%s' (id=%s) in organization '%s' and workspace '%s'.",
                normalized_email,
                user_id,
                org_name,
                workspace_name,
            )
            return True
    finally:
        await conn.close()


async def run_ensure_qdrant(
    qdrant_url: str = DEFAULT_QDRANT_URL,
    qdrant_api_key: str | None = None,
    collection_name: str = DEFAULT_QDRANT_COLLECTION_NAME,
    dimension: int = DEFAULT_EMBEDDING_DIMENSION,
    max_retries: int = 60,
    retry_delay_seconds: float = 2.0,
) -> None:
    """Wait for Qdrant and idempotently ensure the 2,048-dim collection and payload indexes."""
    from wikime_db.vector_store import QdrantVectorStore

    if max_retries < 1:
        raise ValueError("max_retries must be at least 1.")

    resolved_url = (qdrant_url or "").strip() or DEFAULT_QDRANT_URL
    resolved_api_key = (
        qdrant_api_key.strip() or None if qdrant_api_key is not None else None
    )
    target = resolved_url.split("@")[-1]
    for attempt in range(1, max_retries + 1):
        store = QdrantVectorStore(
            url=resolved_url,
            api_key=resolved_api_key,
            collection_name=collection_name,
            dimension=dimension,
        )
        try:
            logger.info(
                "Ensuring Qdrant collection '%s' (dim=%d) at %s (attempt %d/%d)...",
                collection_name,
                dimension,
                target,
                attempt,
                max_retries,
            )
            await store.ensure_collection()
            logger.info(
                "Qdrant collection '%s' (dim=%d) and payload indexes verified.",
                collection_name,
                dimension,
            )
            return
        except ValueError:
            raise
        except Exception as exc:
            if attempt >= max_retries:
                raise RuntimeError(
                    f"Timed out ensuring Qdrant collection '{collection_name}': {exc}"
                ) from exc
            logger.warning(
                "Qdrant not ready yet: %s. Retrying in %ss...",
                exc,
                retry_delay_seconds,
            )
            await asyncio.sleep(retry_delay_seconds)
        finally:
            await store.close()


def build_parser() -> argparse.ArgumentParser:
    """Construct the CLI argument parser for `wikime-db-migrate`."""
    parser = argparse.ArgumentParser(
        prog="wikime-db-migrate",
        description="WikiMe PostgreSQL migration and idempotent owner-seeding runner.",
    )
    subparsers = parser.add_subparsers(dest="command", required=True)

    migrate_parser = subparsers.add_parser(
        "migrate",
        help="Wait for PostgreSQL and apply pending SQL migrations.",
    )
    migrate_parser.add_argument(
        "--migrations-dir",
        type=Path,
        default=None,
        help="Optional path to SQL migrations directory (defaults to ./migrations).",
    )

    seed_parser = subparsers.add_parser(
        "seed-owner",
        help="Wait for PostgreSQL and idempotently seed the initial owner account.",
    )
    seed_parser.add_argument(
        "--owner-email",
        default=None,
        help="Owner email address (defaults to OWNER_EMAIL env var).",
    )
    seed_parser.add_argument(
        "--owner-password-hash",
        default=None,
        help="Argon2id password hash starting with $argon2id$ (defaults to OWNER_PASSWORD_HASH env var).",
    )
    seed_parser.add_argument(
        "--owner-display-name",
        default=None,
        help="Owner display name (defaults to OWNER_DISPLAY_NAME env var or 'Owner').",
    )
    seed_parser.add_argument(
        "--default-org-name",
        default=None,
        help="Default organization name (defaults to DEFAULT_ORG_NAME env var or 'WikiMe').",
    )
    seed_parser.add_argument(
        "--default-workspace-name",
        default=None,
        help="Default workspace name (defaults to DEFAULT_WORKSPACE_NAME env var or 'Personal').",
    )

    qdrant_parser = subparsers.add_parser(
        "ensure-qdrant",
        help="Wait for Qdrant and idempotently create/validate the vector collection and payload indexes.",
    )
    qdrant_parser.add_argument(
        "--qdrant-url",
        default=None,
        help="Qdrant URL (defaults to QDRANT_URL env var).",
    )
    qdrant_parser.add_argument(
        "--collection-name",
        default=None,
        help="Qdrant collection name (defaults to QDRANT_COLLECTION_NAME env var).",
    )
    qdrant_parser.add_argument(
        "--dimension",
        type=int,
        default=None,
        help="Embedding vector dimension (defaults to EMBEDDING_DIMENSION env var or 2048).",
    )

    return parser


async def async_main(argv: list[str] | None = None) -> int:
    """Parse CLI arguments and execute the requested one-shot command."""
    parser = build_parser()
    args = parser.parse_args(argv)
    settings = Settings()

    if args.command == "migrate":
        app_role = resolve_app_role(
            settings.postgres_user,
            settings.postgres_migrate_user,
        )
        await run_migrations(
            postgres_url=settings.postgres_url,
            migrations_dir=args.migrations_dir,
            max_retries=settings.max_retries,
            retry_delay_seconds=settings.retry_delay_seconds,
            app_role=app_role or "",
        )
        return 0

    if args.command == "seed-owner":
        await run_seed_owner(
            postgres_url=settings.postgres_url,
            owner_email=(
                args.owner_email
                if args.owner_email is not None
                else settings.owner_email
            ),
            owner_password_hash=(
                args.owner_password_hash
                if args.owner_password_hash is not None
                else settings.owner_password_hash
            ),
            owner_display_name=(
                args.owner_display_name
                if args.owner_display_name is not None
                else settings.owner_display_name
            ),
            default_org_name=(
                args.default_org_name
                if args.default_org_name is not None
                else settings.default_org_name
            ),
            default_workspace_name=(
                args.default_workspace_name
                if args.default_workspace_name is not None
                else settings.default_workspace_name
            ),
            max_retries=settings.max_retries,
            retry_delay_seconds=settings.retry_delay_seconds,
        )
        return 0

    if args.command == "ensure-qdrant":
        await run_ensure_qdrant(
            qdrant_url=(
                args.qdrant_url
                if args.qdrant_url is not None
                else settings.qdrant_url
            ),
            qdrant_api_key=settings.qdrant_api_key,
            collection_name=(
                args.collection_name
                if args.collection_name is not None
                else settings.qdrant_collection_name
            ),
            dimension=(
                args.dimension
                if args.dimension is not None
                else settings.embedding_dimension
            ),
            max_retries=settings.max_retries,
            retry_delay_seconds=settings.retry_delay_seconds,
        )
        return 0

    parser.error(f"Unknown command: {args.command}")
    return 2


def main(argv: list[str] | None = None) -> None:
    """CLI entrypoint."""
    try:
        exit_code = asyncio.run(async_main(argv))
        sys.exit(exit_code)
    except (KeyboardInterrupt, SystemExit) as exc:
        if isinstance(exc, SystemExit):
            raise
        logger.info("Interrupted.")
        sys.exit(130)
    except Exception as exc:
        logger.critical("Fatal error: %s", exc, exc_info=True)
        sys.exit(1)


if __name__ == "__main__":
    main()
