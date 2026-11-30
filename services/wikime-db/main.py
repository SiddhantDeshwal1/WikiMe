"""WikiMe Database Initialization, Migration, and Readiness Probe Daemon.

Performs idempotent datastore initialization:
1. Waits for PostgreSQL, Redis, and Qdrant to be responsive with configurable retries.
2. Applies PostgreSQL relational DDL schemas from `schemas/schema.sql`.
3. Creates default Qdrant collections (e.g. `memories` with 1536-dim Cosine vectors).
4. Maintains an active periodic health loop as a long-running container service.
"""

from __future__ import annotations

import asyncio
import logging
import os
import signal
import sys
from pathlib import Path

# Configure structured logging
logging.basicConfig(
    level=logging.INFO,
    format="[%(asctime)s] [%(levelname)s] [wikime-db] %(message)s",
    datefmt="%Y-%m-%d %H:%M:%S",
    handlers=[logging.StreamHandler(sys.stdout)],
)
logger = logging.getLogger("wikime-db")

# Load configuration via pydantic-settings when available, falling back to os.environ
try:
    from pydantic_settings import BaseSettings, SettingsConfigDict

    class Settings(BaseSettings):
        model_config = SettingsConfigDict(
            env_prefix="",
            case_sensitive=False,
            extra="ignore",
        )
        postgres_url: str = (
            "postgresql://wikime_dev:wikime_dev_secret@postgres:5432/wikime"
        )
        redis_url: str = "redis://redis:6379/0"
        qdrant_url: str = "http://qdrant:6333"
        health_interval_seconds: int = 60
        max_retries: int = 60
        retry_delay_seconds: float = 2.0

except ImportError:

    class Settings:  # type: ignore[no-redef]
        def __init__(self) -> None:
            self.postgres_url: str = os.getenv(
                "POSTGRES_URL",
                "postgresql://wikime_dev:wikime_dev_secret@postgres:5432/wikime",
            )
            self.redis_url: str = os.getenv("REDIS_URL", "redis://redis:6379/0")
            self.qdrant_url: str = os.getenv(
                "QDRANT_URL", "http://qdrant:6333"
            )
            self.health_interval_seconds: int = int(
                os.getenv("HEALTH_INTERVAL_SECONDS", "60")
            )
            self.max_retries: int = int(os.getenv("MAX_RETRIES", "60"))
            self.retry_delay_seconds: float = float(
                os.getenv("RETRY_DELAY_SECONDS", "2.0")
            )


async def wait_for_postgres(settings: Settings):
    """Wait for PostgreSQL database to accept connections."""
    import asyncpg

    attempt = 0
    while attempt < settings.max_retries:
        attempt += 1
        try:
            logger.info(
                f"Connecting to PostgreSQL (attempt {attempt}/{settings.max_retries})..."
            )
            conn = await asyncpg.connect(settings.postgres_url)
            await conn.execute("SELECT 1;")
            logger.info("Successfully connected to PostgreSQL.")
            return conn
        except Exception as exc:
            logger.warning(
                f"PostgreSQL not ready yet: {exc}. Retrying in {settings.retry_delay_seconds}s..."
            )
            await asyncio.sleep(settings.retry_delay_seconds)

    raise RuntimeError("Timed out waiting for PostgreSQL connection.")


async def wait_for_redis(settings: Settings) -> None:
    """Wait for Redis instance to respond to PING."""
    import redis.asyncio as aioredis

    attempt = 0
    while attempt < settings.max_retries:
        attempt += 1
        try:
            logger.info(
                f"Connecting to Redis (attempt {attempt}/{settings.max_retries})..."
            )
            client = aioredis.from_url(settings.redis_url)
            pong = await client.ping()
            await client.aclose()
            if pong:
                logger.info("Successfully connected to Redis.")
                return
        except Exception as exc:
            logger.warning(
                f"Redis not ready yet: {exc}. Retrying in {settings.retry_delay_seconds}s..."
            )
            await asyncio.sleep(settings.retry_delay_seconds)

    raise RuntimeError("Timed out waiting for Redis connection.")


async def wait_for_qdrant(settings: Settings) -> None:
    """Wait for Qdrant vector database to respond to cluster/collections probe."""
    from qdrant_client import AsyncQdrantClient

    attempt = 0
    while attempt < settings.max_retries:
        attempt += 1
        try:
            logger.info(
                f"Connecting to Qdrant (attempt {attempt}/{settings.max_retries})..."
            )
            client = AsyncQdrantClient(url=settings.qdrant_url)
            await client.get_collections()
            await client.close()
            logger.info("Successfully connected to Qdrant.")
            return
        except Exception as exc:
            logger.warning(
                f"Qdrant not ready yet: {exc}. Retrying in {settings.retry_delay_seconds}s..."
            )
            await asyncio.sleep(settings.retry_delay_seconds)

    raise RuntimeError("Timed out waiting for Qdrant connection.")


async def apply_postgres_schema(conn, schema_path: Path) -> None:
    """Execute SQL schema against PostgreSQL."""
    if not schema_path.is_file():
        raise FileNotFoundError(f"Schema file not found at: {schema_path}")

    logger.info(f"Loading schema SQL from: {schema_path}")
    sql_script = schema_path.read_text(encoding="utf-8")

    logger.info("Applying PostgreSQL schema...")
    await conn.execute(sql_script)
    logger.info("PostgreSQL schema successfully applied.")


async def init_qdrant_collections(settings: Settings) -> None:
    """Ensure required vector collections exist in Qdrant."""
    from qdrant_client import AsyncQdrantClient
    from qdrant_client.models import Distance, VectorParams

    logger.info("Checking Qdrant collections...")
    client = AsyncQdrantClient(url=settings.qdrant_url)
    try:
        collections_resp = await client.get_collections()
        existing_names = {c.name for c in collections_resp.collections}

        # Initialize 'memories' collection with 1536-dim vectors and Cosine distance
        collection_name = "memories"
        if collection_name not in existing_names:
            logger.info(
                f"Collection '{collection_name}' not found. Creating collection (dim=1536, metric=Cosine)..."
            )
            await client.create_collection(
                collection_name=collection_name,
                vectors_config=VectorParams(size=1536, distance=Distance.COSINE),
            )
            logger.info(f"Collection '{collection_name}' created successfully.")
        else:
            logger.info(f"Collection '{collection_name}' already exists.")
    finally:
        await client.close()


async def check_health(settings: Settings) -> None:
    """Run a single health check across all datastores."""
    import asyncpg
    import redis.asyncio as aioredis
    from qdrant_client import AsyncQdrantClient

    # Check PostgreSQL
    pg_conn = await asyncpg.connect(settings.postgres_url)
    try:
        await pg_conn.execute("SELECT 1;")
    finally:
        await pg_conn.close()

    # Check Redis
    r_client = aioredis.from_url(settings.redis_url)
    try:
        await r_client.ping()
    finally:
        await r_client.aclose()

    # Check Qdrant
    q_client = AsyncQdrantClient(url=settings.qdrant_url)
    try:
        await q_client.get_collections()
    finally:
        await q_client.close()


async def run_daemon() -> None:
    """Main orchestration sequence for wikime-db."""
    settings = Settings()
    schema_path = Path(__file__).resolve().parent / "schemas" / "schema.sql"

    logger.info("Starting WikiMe DB initialization & migration runner...")
    logger.info(f"PostgreSQL target: {settings.postgres_url.split('@')[-1]}")
    logger.info(f"Redis target: {settings.redis_url}")
    logger.info(f"Qdrant target: {settings.qdrant_url}")

    # 1. Wait for all datastores
    pg_conn = await wait_for_postgres(settings)
    try:
        await wait_for_redis(settings)
        await wait_for_qdrant(settings)

        # 2. Execute SQL schema migrations
        await apply_postgres_schema(pg_conn, schema_path)

        # 3. Initialize Qdrant vector collections
        await init_qdrant_collections(settings)

    finally:
        await pg_conn.close()

    logger.info("All datastores initialized and verified successfully.")
    logger.info(
        f"Entering periodic health daemon loop (interval: {settings.health_interval_seconds}s)..."
    )

    # 4. Periodic health daemon loop
    stop_event = asyncio.Event()

    def _signal_handler() -> None:
        logger.info("Termination signal received. Shutting down daemon...")
        stop_event.set()

    loop = asyncio.get_running_loop()
    for sig in (signal.SIGTERM, signal.SIGINT):
        try:
            loop.add_signal_handler(sig, _signal_handler)
        except NotImplementedError:
            # Platform does not support signal handlers (e.g. Windows)
            pass

    while not stop_event.is_set():
        try:
            await asyncio.wait_for(
                stop_event.wait(), timeout=settings.health_interval_seconds
            )
            break
        except asyncio.TimeoutError:
            pass

        try:
            await check_health(settings)
            logger.info("Health check passed: PostgreSQL, Redis, Qdrant OK.")
        except Exception as exc:
            logger.error(f"Periodic health check failed: {exc}")

    logger.info("WikiMe DB daemon stopped.")


def main() -> None:
    try:
        asyncio.run(run_daemon())
    except (KeyboardInterrupt, SystemExit):
        logger.info("Shutdown complete.")
    except Exception as exc:
        logger.critical(f"Fatal error during initialization: {exc}", exc_info=True)
        sys.exit(1)


if __name__ == "__main__":
    main()
