"""Tests for V1_046 Neon sleep: DB-free /healthz, /readyz, min_size=0 eviction, and wake-driven worker."""

from __future__ import annotations

import asyncio
import contextlib
import importlib.util
import os
import socket
import sys
import time
import uuid
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any, Self

import asyncpg
import httpx
import pytest
import pytest_asyncio

_TESTS_DIR = Path(__file__).resolve().parent
_SERVICE_ROOT = _TESTS_DIR.parent
_WIKIME_DB_ROOT = _SERVICE_ROOT.parent / "wikime-db"
for _p in (_SERVICE_ROOT, _TESTS_DIR, _WIKIME_DB_ROOT):
    if str(_p) not in sys.path:
        sys.path.insert(0, str(_p))

import app.main as ai_main
import app.worker as ai_worker
from app.config import Settings
from app.extraction.runner import SubprocessExtractionRunner
from app.main import create_app
from app.worker import (
    KNOWLEDGE_WAKE_CHANNEL,
    KnowledgeWorkerRunner,
    get_next_wakeup_at,
    main_async,
)
from conftest import FakeModelProvider, FakeVectorIndex
from wikime_db import close_pool, create_pool
from wikime_db.pool import resolve_asyncpg_ssl
from wikime_db.repositories import IngestRepository, JobRepository

_DB_MAIN_SPEC = importlib.util.spec_from_file_location(
    "wikime_db_migrate_main_v1046",
    _WIKIME_DB_ROOT / "main.py",
)
assert _DB_MAIN_SPEC is not None and _DB_MAIN_SPEC.loader is not None
_DB_MAIN_MODULE = importlib.util.module_from_spec(_DB_MAIN_SPEC)
_DB_MAIN_SPEC.loader.exec_module(_DB_MAIN_MODULE)
DEFAULT_MIGRATIONS_DIR: Path = _DB_MAIN_MODULE.DEFAULT_MIGRATIONS_DIR
run_migrations = _DB_MAIN_MODULE.run_migrations


def _get_test_postgres_url() -> str:
    url = os.getenv("POSTGRES_URL", "").strip()
    if not url:
        if os.getenv("CI"):
            pytest.fail("POSTGRES_URL must be set in CI for Neon sleep PG 18 tests.")
        pytest.skip("POSTGRES_URL is not set; skipping Neon sleep PG 18 tests.")
    return url


async def _drop_all_public_tables(conn: asyncpg.Connection) -> None:
    rows = await conn.fetch(
        "SELECT tablename FROM pg_tables WHERE schemaname = 'public';"
    )
    for row in rows:
        name = str(row["tablename"]).replace('"', '""')
        await conn.execute(f'DROP TABLE IF EXISTS "{name}" CASCADE;')


@pytest_asyncio.fixture
async def clean_pg_url() -> str:
    postgres_url = _get_test_postgres_url()
    try:
        conn = await asyncpg.connect(postgres_url, timeout=5.0)
    except (OSError, asyncpg.PostgresError) as exc:
        if os.getenv("CI"):
            pytest.fail(f"Unable to connect to PostgreSQL in CI: {exc}")
        pytest.skip(f"PostgreSQL is not reachable at POSTGRES_URL: {exc}")

    try:
        await _drop_all_public_tables(conn)
    finally:
        await conn.close()

    try:
        yield postgres_url
    finally:
        cleanup = await asyncpg.connect(postgres_url, timeout=5.0)
        try:
            await _drop_all_public_tables(cleanup)
        finally:
            await cleanup.close()


@pytest_asyncio.fixture
async def db_pool(clean_pg_url: str) -> asyncpg.Pool:
    await run_migrations(
        clean_pg_url,
        migrations_dir=DEFAULT_MIGRATIONS_DIR,
        max_retries=2,
        retry_delay_seconds=0.1,
    )
    pool = await create_pool(
        clean_pg_url,
        min_size=0,
        max_size=10,
        max_inactive_connection_lifetime=60.0,
    )
    try:
        yield pool
    finally:
        await close_pool(pool)


async def _seed_workspace_and_user(pool: asyncpg.Pool) -> tuple[uuid.UUID, uuid.UUID]:
    async with pool.acquire() as conn, conn.transaction():
        org_id = await conn.fetchval(
            "INSERT INTO organizations (name) VALUES ($1) RETURNING id;",
            "Neon Sleep Org",
        )
        ws_id = await conn.fetchval(
            "INSERT INTO workspaces (org_id, name) VALUES ($1, $2) RETURNING id;",
            org_id,
            "Neon Sleep Workspace",
        )
        user_id = await conn.fetchval(
            """
            INSERT INTO users (email, display_name, email_verified_at)
            VALUES ($1, $2, CURRENT_TIMESTAMP)
            RETURNING id;
            """,
            f"worker-{uuid.uuid4().hex[:8]}@wikime.test",
            "Worker Test User",
        )
        await conn.execute(
            "INSERT INTO workspace_members (workspace_id, user_id, role) VALUES ($1, $2, 'owner');",
            ws_id,
            user_id,
        )
    return ws_id, user_id


class _SpyPgPool:
    def __init__(self, *, fail_on_acquire: bool = False) -> None:
        self.acquire_calls = 0
        self.fail_on_acquire = fail_on_acquire

    @contextlib.asynccontextmanager
    async def acquire(self):
        self.acquire_calls += 1
        if self.fail_on_acquire:
            raise ConnectionError("PostgreSQL unreachable")

        class _FakeConn:
            async def fetchval(self, query: str) -> int:
                assert "SELECT 1" in query
                return 1

        yield _FakeConn()


class _SpyQdrantClient:
    def __init__(self, *, exists: bool = True, fail: bool = False) -> None:
        self.calls = 0
        self.exists = exists
        self.fail = fail

    async def collection_exists(self, _name: str) -> bool:
        self.calls += 1
        if self.fail:
            raise ConnectionError("Qdrant unreachable")
        return self.exists


class _SpyVectorStore(FakeVectorIndex):
    def __init__(self, *, exists: bool = True, fail: bool = False) -> None:
        super().__init__()
        self._client = _SpyQdrantClient(exists=exists, fail=fail)


class _CountingPoolProxy:
    """Wrap an asyncpg.Pool to count every acquire() invocation."""

    def __init__(self, inner: asyncpg.Pool) -> None:
        self._inner = inner
        self.acquire_calls = 0

    def acquire(self, *args: Any, **kwargs: Any):
        self.acquire_calls += 1
        return self._inner.acquire(*args, **kwargs)

    def __getattr__(self, name: str) -> Any:
        return getattr(self._inner, name)


class _InProcessRespPubSubServer:
    """Minimal TCP RESP2 server supporting AUTH/SELECT/SUBSCRIBE and server-pushed messages."""

    def __init__(self) -> None:
        self._server: asyncio.AbstractServer | None = None
        self._subscribers: list[tuple[asyncio.StreamWriter, str]] = []
        self.subscribe_events: list[str] = []
        self.port: int = 0

    async def __aenter__(self) -> Self:
        self._server = await asyncio.start_server(self._handle_client, "127.0.0.1", 0)
        sock = self._server.sockets[0]
        self.port = int(sock.getsockname()[1])
        return self

    async def __aexit__(self, *_args: object) -> None:
        for writer, _ in list(self._subscribers):
            writer.close()
            with contextlib.suppress(Exception):
                await writer.wait_closed()
        self._subscribers.clear()
        if self._server is not None:
            self._server.close()
            await self._server.wait_closed()

    @staticmethod
    def _encode_array(*items: bytes | int) -> bytes:
        out = [f"*{len(items)}\r\n".encode("ascii")]
        for item in items:
            if isinstance(item, int):
                out.append(f":{item}\r\n".encode("ascii"))
            else:
                out.append(f"${len(item)}\r\n".encode("ascii") + item + b"\r\n")
        return b"".join(out)

    async def _read_command(self, reader: asyncio.StreamReader) -> list[str] | None:
        header = await reader.readline()
        if not header:
            return None
        if not header.startswith(b"*"):
            return [header.decode("utf-8", errors="replace").strip()]
        argc = int(header[1:].strip())
        parts: list[str] = []
        for _ in range(argc):
            len_line = await reader.readline()
            length = int(len_line[1:].strip())
            data = await reader.readexactly(length)
            await reader.readexactly(2)
            parts.append(data.decode("utf-8", errors="replace"))
        return parts

    async def _handle_client(
        self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter
    ) -> None:
        try:
            while True:
                cmd = await self._read_command(reader)
                if not cmd:
                    break
                op = cmd[0].upper()
                if op == "SUBSCRIBE" and len(cmd) >= 2:
                    channel = cmd[1]
                    self._subscribers.append((writer, channel))
                    self.subscribe_events.append(channel)
                    writer.write(
                        self._encode_array(b"subscribe", channel.encode("utf-8"), 1)
                    )
                    await writer.drain()
                elif op in {"AUTH", "SELECT", "PING"}:
                    writer.write(b"+OK\r\n")
                    await writer.drain()
                elif op == "UNSUBSCRIBE":
                    writer.write(self._encode_array(b"unsubscribe", b"", 0))
                    await writer.drain()
                    break
                else:
                    writer.write(b"+OK\r\n")
                    await writer.drain()
        except (OSError, asyncio.IncompleteReadError):
            pass
        finally:
            self._subscribers = [(w, ch) for w, ch in self._subscribers if w is not writer]
            writer.close()
            with contextlib.suppress(Exception):
                await writer.wait_closed()

    async def publish(self, channel: str, payload: str = "1") -> int:
        frame = self._encode_array(
            b"message",
            channel.encode("utf-8"),
            payload.encode("utf-8"),
        )
        sent = 0
        for writer, sub_channel in list(self._subscribers):
            if sub_channel == channel:
                writer.write(frame)
                await writer.drain()
                sent += 1
        return sent


def _free_closed_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.bind(("127.0.0.1", 0))
        return int(sock.getsockname()[1])


async def _wait_until(predicate, *, timeout: float = 3.0, interval: float = 0.02) -> None:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if predicate():
            return
        await asyncio.sleep(interval)
    raise AssertionError(f"Condition not satisfied within {timeout:.2f}s")


async def _wait_until_async(predicate, *, timeout: float = 3.0, interval: float = 0.02) -> None:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if await predicate():
            return
        await asyncio.sleep(interval)
    raise AssertionError(f"Async condition not satisfied within {timeout:.2f}s")


@pytest.mark.asyncio
async def test_healthz_is_strictly_db_free_and_qdrant_free() -> None:
    spy_pool = _SpyPgPool()
    spy_vs = _SpyVectorStore()
    cfg = Settings(_env_file=None, AI_ENABLED=True, QDRANT_ENABLED=True, POSTGRES_URL="")
    app = create_app(
        cfg=cfg,
        pg_pool=spy_pool,
        vector_store=spy_vs,
        model_provider=FakeModelProvider(),
    )

    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app),
        base_url="http://testserver",
    ) as client:
        resp = await client.get("/healthz")

    assert resp.status_code == 200
    body = resp.json()
    assert body["status"] == "healthy"
    assert body["service"] == "wikime-ai"
    assert body["ai_enabled"] is True
    assert "timestamp" in body
    assert "postgres" not in body
    assert "qdrant" not in body
    assert spy_pool.acquire_calls == 0
    assert spy_vs._client.calls == 0


@pytest.mark.asyncio
async def test_readyz_returns_200_when_ready_and_503_when_dependencies_unavailable(
    db_pool: asyncpg.Pool,
) -> None:
    cfg_ok = Settings(_env_file=None, AI_ENABLED=True, QDRANT_ENABLED=True, POSTGRES_URL="")
    spy_vs_ok = _SpyVectorStore(exists=True)
    app_ok = create_app(
        cfg=cfg_ok,
        pg_pool=db_pool,
        vector_store=spy_vs_ok,
        model_provider=FakeModelProvider(),
    )

    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app_ok),
        base_url="http://testserver",
    ) as client:
        ready_resp = await client.get("/readyz")
    assert ready_resp.status_code == 200
    assert ready_resp.json()["status"] == "ready"
    assert ready_resp.json()["postgres"] == "ok"
    assert ready_resp.json()["qdrant"] == "ok"
    assert spy_vs_ok._client.calls == 1

    # Missing pg_pool -> 503
    app_no_pg = create_app(
        cfg=cfg_ok,
        pg_pool=None,
        vector_store=_SpyVectorStore(exists=True),
        model_provider=FakeModelProvider(),
    )
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app_no_pg),
        base_url="http://testserver",
    ) as client:
        no_pg_resp = await client.get("/readyz")
    assert no_pg_resp.status_code == 503
    assert no_pg_resp.json()["status"] == "not_ready"
    assert no_pg_resp.json()["postgres"] == "unavailable"

    # Failing pg_pool -> 503
    app_bad_pg = create_app(
        cfg=cfg_ok,
        pg_pool=_SpyPgPool(fail_on_acquire=True),
        vector_store=_SpyVectorStore(exists=True),
        model_provider=FakeModelProvider(),
    )
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app_bad_pg),
        base_url="http://testserver",
    ) as client:
        bad_pg_resp = await client.get("/readyz")
    assert bad_pg_resp.status_code == 503
    assert bad_pg_resp.json()["postgres"] == "unavailable"

    # Failing Qdrant when QDRANT_ENABLED=True -> 503
    app_bad_qdrant = create_app(
        cfg=cfg_ok,
        pg_pool=db_pool,
        vector_store=_SpyVectorStore(fail=True),
        model_provider=FakeModelProvider(),
    )
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app_bad_qdrant),
        base_url="http://testserver",
    ) as client:
        bad_qdrant_resp = await client.get("/readyz")
    assert bad_qdrant_resp.status_code == 503
    assert bad_qdrant_resp.json()["postgres"] == "ok"
    assert bad_qdrant_resp.json()["qdrant"] == "unavailable"


@pytest.mark.asyncio
async def test_lifespan_create_pool_uses_min_size_zero_and_preserves_tls_verify_full(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    captured: dict[str, Any] = {}
    spy_pool = _SpyPgPool()

    async def fake_create_pool(postgres_url: str, **kwargs: Any) -> Any:
        captured["postgres_url"] = postgres_url
        captured["kwargs"] = kwargs
        return spy_pool

    async def fake_close_pool(pool: Any) -> None:
        captured["closed"] = pool is spy_pool

    monkeypatch.setattr(ai_main, "create_pool", fake_create_pool)
    monkeypatch.setattr(ai_main, "close_pool", fake_close_pool)

    dsn = "postgresql://wikime:secret@ep-demo.us-east-2.aws.neon.tech/wikime?sslmode=verify-full"
    cfg = Settings(
        _env_file=None,
        POSTGRES_URL=dsn,
        QDRANT_ENABLED=False,
    )
    app = create_app(cfg=cfg, model_provider=FakeModelProvider())

    async with app.router.lifespan_context(app):
        assert captured["postgres_url"] == dsn
        assert captured["kwargs"] == {
            "min_size": 0,
            "max_size": 10,
            "max_inactive_connection_lifetime": 60.0,
        }

    assert captured.get("closed") is True
    assert resolve_asyncpg_ssl(dsn) is True


@pytest.mark.asyncio
async def test_pg_pool_min_size_zero_evicts_idle_sessions_and_cold_reconnects(
    clean_pg_url: str,
) -> None:
    await run_migrations(
        clean_pg_url,
        migrations_dir=DEFAULT_MIGRATIONS_DIR,
        max_retries=2,
        retry_delay_seconds=0.1,
    )
    app_name = f"wikime_ai_sleep_{uuid.uuid4().hex[:8]}"
    pool = await create_pool(
        clean_pg_url,
        min_size=0,
        max_size=10,
        max_inactive_connection_lifetime=0.2,
        server_settings={"application_name": app_name},
    )
    inspect_conn = await asyncpg.connect(clean_pg_url, timeout=5.0)
    try:
        cfg = Settings(_env_file=None, QDRANT_ENABLED=False, POSTGRES_URL="")
        app = create_app(cfg=cfg, pg_pool=pool, model_provider=FakeModelProvider())

        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app),
            base_url="http://testserver",
        ) as client:
            resp1 = await client.get("/readyz")
            assert resp1.status_code == 200
            assert pool.get_size() >= 1

            active_sessions = await inspect_conn.fetchval(
                "SELECT count(*) FROM pg_stat_activity WHERE application_name = $1;",
                app_name,
            )
            assert int(active_sessions) >= 1

            # Wait past max_inactive_connection_lifetime=0.2s -> 0 idle Neon sessions
            await _wait_until(lambda: pool.get_size() == 0, timeout=2.5)
            evicted_sessions = await inspect_conn.fetchval(
                "SELECT count(*) FROM pg_stat_activity WHERE application_name = $1;",
                app_name,
            )
            assert int(evicted_sessions) == 0

            # Cold reconnect succeeds cleanly
            resp2 = await client.get("/readyz")
            assert resp2.status_code == 200
            assert resp2.json()["status"] == "ready"
    finally:
        await inspect_conn.close()
        await close_pool(pool)


@pytest.mark.asyncio
async def test_main_async_exits_cleanly_when_ai_disabled(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def _fail_if_called(*_args: Any, **_kwargs: Any) -> Any:
        raise AssertionError("Should not open PG pool or Qdrant client when AI_ENABLED=False")

    monkeypatch.setattr(ai_worker, "create_pool", _fail_if_called)
    monkeypatch.setattr(ai_worker, "QdrantVectorStore", _fail_if_called)

    cfg = Settings(
        _env_file=None,
        AI_ENABLED=False,
        POSTGRES_URL="postgresql://wikime:wikime@127.0.0.1:55445/wikime",
    )
    await main_async(cfg)


@pytest.mark.asyncio
async def test_get_next_wakeup_at_pg18_inspects_retry_and_lease_timestamps(
    db_pool: asyncpg.Pool,
) -> None:
    assert await get_next_wakeup_at(db_pool) is None

    ws_id, user_id = await _seed_workspace_and_user(db_pool)
    repo = JobRepository(db_pool)
    now = datetime(2026, 12, 15, 10, 0, 0, tzinfo=UTC)

    # Completed / cancelled / dead-letter / non-retryable failed jobs produce None
    completed = await repo.enqueue_job(
        workspace_id=ws_id,
        user_id=user_id,
        job_type="CLEANUP_EXPIRED_DRAFTS",
        now=now,
    )
    claimed_c = await repo.claim_next_job(worker_id="w1", lease_seconds=60, now=now)
    assert claimed_c is not None
    await repo.complete_job(job_id=completed["id"], worker_id="w1", now=now)

    dead = await repo.enqueue_job(
        workspace_id=ws_id,
        user_id=user_id,
        job_type="CLEANUP_EXPIRED_DRAFTS",
        now=now,
    )
    claimed_d = await repo.claim_next_job(worker_id="w1", lease_seconds=60, now=now)
    assert claimed_d is not None
    await repo.fail_job(
        job_id=dead["id"],
        worker_id="w1",
        error_code="BAD",
        error_message="non-retryable",
        retryable=False,
        now=now,
    )
    assert await get_next_wakeup_at(db_pool) is None

    # Queued job in +120s, retryable failed job in +30s -> +30s wins
    await repo.enqueue_job(
        workspace_id=ws_id,
        user_id=user_id,
        job_type="CLEANUP_EXPIRED_DRAFTS",
        next_attempt_at=now + timedelta(seconds=120),
        now=now,
    )
    retry_job = await repo.enqueue_job(
        workspace_id=ws_id,
        user_id=user_id,
        job_type="CLEANUP_EXPIRED_DRAFTS",
        now=now,
    )
    await repo.claim_next_job(worker_id="w1", lease_seconds=60, now=now)
    failed_row = await repo.fail_job(
        job_id=retry_job["id"],
        worker_id="w1",
        error_code="TEMP",
        error_message="retry",
        retryable=True,
        base_backoff_seconds=30.0,
        now=now,
    )
    assert failed_row is not None
    expected_retry_at = failed_row["next_attempt_at"]
    assert await get_next_wakeup_at(db_pool) == expected_retry_at

    # Running job with lease_expires_at in +10s -> +10s wins
    await repo.enqueue_job(
        workspace_id=ws_id,
        user_id=user_id,
        job_type="CLEANUP_EXPIRED_DRAFTS",
        now=now,
    )
    running_row = await repo.claim_next_job(worker_id="w2", lease_seconds=10, now=now)
    assert running_row is not None
    assert await get_next_wakeup_at(db_pool) == running_row["lease_expires_at"]


@pytest.mark.asyncio
async def test_redis_wake_signal_triggers_immediate_job_drain(
    db_pool: asyncpg.Pool,
    tmp_path: Path,
) -> None:
    ws_id, user_id = await _seed_workspace_and_user(db_pool)
    ingest_repo = IngestRepository(db_pool)
    job_repo = JobRepository(db_pool)
    vec_index = FakeVectorIndex()
    provider = FakeModelProvider()

    async with _InProcessRespPubSubServer() as resp_server:
        cfg = Settings(
            _env_file=None,
            UPLOAD_STORAGE_ROOT=str(tmp_path / "uploads"),
            REDIS_WAKE_ENABLED=True,
            REDIS_URL=f"redis://127.0.0.1:{resp_server.port}/0",
            KNOWLEDGE_WORKER_POLL_SECONDS=30.0,
            KNOWLEDGE_WORKER_IDLE_POLL_SECONDS=360.0,
        )
        runner = KnowledgeWorkerRunner(
            cfg=cfg,
            pool=db_pool,
            vector_store=vec_index,
            model_provider=provider,
            extraction_runner=SubprocessExtractionRunner(use_subprocess=False),
            heartbeat_path=tmp_path / "worker.heartbeat",
        )
        loop_task = asyncio.create_task(runner.run_forever())
        try:
            await _wait_until(
                lambda: KNOWLEDGE_WAKE_CHANNEL in resp_server.subscribe_events,
                timeout=3.0,
            )
            # Let startup drain complete and settle into idle wait
            await asyncio.sleep(0.05)

            draft = await ingest_repo.create_draft(
                workspace_id=ws_id,
                user_id=user_id,
                raw_text_input="Redis wake signal wakes KnowledgeWorkerRunner immediately.",
            )
            job = await job_repo.enqueue_job(
                workspace_id=ws_id,
                user_id=user_id,
                job_type="PROCESS_UPLOAD",
                ingest_id=draft["id"],
            )

            started = time.monotonic()
            delivered = await resp_server.publish(KNOWLEDGE_WAKE_CHANNEL, "1")
            assert delivered == 1

            async def _is_completed() -> bool:
                row = await job_repo.get_job(job_id=job["id"])
                return row is not None and row["status"] == "completed"

            await _wait_until_async(_is_completed, timeout=2.0)
            elapsed = time.monotonic() - started
            assert elapsed < 1.5
        finally:
            runner.request_stop()
            await asyncio.wait_for(loop_task, timeout=3.0)


@pytest.mark.asyncio
async def test_redis_outage_and_reconnect_backoff_makes_zero_pg_queries(
    db_pool: asyncpg.Pool,
    tmp_path: Path,
) -> None:
    counting_pool = _CountingPoolProxy(db_pool)
    closed_port = _free_closed_port()
    cfg = Settings(
        _env_file=None,
        UPLOAD_STORAGE_ROOT=str(tmp_path / "uploads"),
        REDIS_WAKE_ENABLED=True,
        REDIS_URL=f"redis://127.0.0.1:{closed_port}/0",
    )
    runner = KnowledgeWorkerRunner(
        cfg=cfg,
        pool=counting_pool,  # type: ignore[arg-type]
        vector_store=FakeVectorIndex(),
        model_provider=FakeModelProvider(),
        extraction_runner=SubprocessExtractionRunner(use_subprocess=False),
        heartbeat_path=tmp_path / "worker.heartbeat",
        redis_backoff_base_seconds=0.03,
        redis_backoff_max_seconds=0.06,
    )
    loop_task = asyncio.create_task(runner.run_forever())
    try:
        # Wait for initial startup drain (reap + claim + next-wakeup) to settle
        await _wait_until(
            lambda: runner.redis_reconnect_attempts >= 2 and counting_pool.acquire_calls >= 3,
            timeout=2.0,
        )
        baseline_acquire_calls = counting_pool.acquire_calls

        # Let multiple Redis reconnect attempts occur
        await _wait_until(lambda: runner.redis_reconnect_attempts >= 6, timeout=2.0)
        assert counting_pool.acquire_calls == baseline_acquire_calls
    finally:
        runner.request_stop()
        await asyncio.wait_for(loop_task, timeout=3.0)


@pytest.mark.asyncio
async def test_local_timer_wakes_on_retry_next_attempt_at_and_lease_expiry(
    db_pool: asyncpg.Pool,
    tmp_path: Path,
) -> None:
    ws_id, user_id = await _seed_workspace_and_user(db_pool)
    ingest_repo = IngestRepository(db_pool)
    job_repo = JobRepository(db_pool)
    cfg = Settings(
        _env_file=None,
        UPLOAD_STORAGE_ROOT=str(tmp_path / "uploads"),
        REDIS_WAKE_ENABLED=False,
        REDIS_URL="",
    )

    # 1. Retry timer wake via next_attempt_at
    draft_retry = await ingest_repo.create_draft(
        workspace_id=ws_id,
        user_id=user_id,
        raw_text_input="Retry timer wake verification.",
    )
    retry_at = datetime.now(UTC) + timedelta(milliseconds=200)
    retry_job = await job_repo.enqueue_job(
        workspace_id=ws_id,
        user_id=user_id,
        job_type="PROCESS_UPLOAD",
        ingest_id=draft_retry["id"],
        next_attempt_at=retry_at,
    )

    runner = KnowledgeWorkerRunner(
        cfg=cfg,
        pool=db_pool,
        vector_store=FakeVectorIndex(),
        model_provider=FakeModelProvider(),
        extraction_runner=SubprocessExtractionRunner(use_subprocess=False),
        heartbeat_path=tmp_path / "worker.heartbeat",
    )
    loop_task = asyncio.create_task(runner.run_forever())
    try:
        async def _retry_done() -> bool:
            row = await job_repo.get_job(job_id=retry_job["id"])
            return row is not None and row["status"] == "completed"

        await _wait_until_async(_retry_done, timeout=2.0)
    finally:
        runner.request_stop()
        await asyncio.wait_for(loop_task, timeout=3.0)

    # 2. Lease expiry timer wake via lease_expires_at
    draft_lease = await ingest_repo.create_draft(
        workspace_id=ws_id,
        user_id=user_id,
        raw_text_input="Lease expiry timer wake verification.",
    )
    lease_job = await job_repo.enqueue_job(
        workspace_id=ws_id,
        user_id=user_id,
        job_type="PROCESS_UPLOAD",
        ingest_id=draft_lease["id"],
    )
    # Simulate dead worker holding a short lease expiring in ~200ms
    async with db_pool.acquire() as conn:
        await conn.execute(
            """
            UPDATE knowledge_jobs
            SET status = 'running',
                claim_owner = 'crashed-worker-1',
                claimed_at = $2,
                heartbeat_at = $2,
                lease_expires_at = $3,
                attempt_count = 1
            WHERE id = $1;
            """,
            lease_job["id"],
            datetime.now(UTC),
            datetime.now(UTC) + timedelta(milliseconds=200),
        )

    runner2 = KnowledgeWorkerRunner(
        cfg=cfg,
        pool=db_pool,
        vector_store=FakeVectorIndex(),
        model_provider=FakeModelProvider(),
        extraction_runner=SubprocessExtractionRunner(use_subprocess=False),
        claim_owner="reclaimer-worker-2",
        heartbeat_path=tmp_path / "worker2.heartbeat",
    )
    loop_task2 = asyncio.create_task(runner2.run_forever())
    try:
        async def _lease_reclaimed_and_done() -> bool:
            row = await job_repo.get_job(job_id=lease_job["id"])
            return row is not None and row["status"] == "completed"

        await _wait_until_async(_lease_reclaimed_and_done, timeout=2.0)
        final_row = await job_repo.get_job(job_id=lease_job["id"])
        assert final_row is not None
        assert final_row["claim_owner"] == "reclaimer-worker-2"
        assert final_row["attempt_count"] == 2
    finally:
        runner2.request_stop()
        await asyncio.wait_for(loop_task2, timeout=3.0)


@pytest.mark.asyncio
async def test_lost_redis_signal_recovered_on_startup_and_0300_utc_window(
    db_pool: asyncpg.Pool,
    tmp_path: Path,
) -> None:
    ws_id, user_id = await _seed_workspace_and_user(db_pool)
    ingest_repo = IngestRepository(db_pool)
    job_repo = JobRepository(db_pool)
    cfg = Settings(
        _env_file=None,
        UPLOAD_STORAGE_ROOT=str(tmp_path / "uploads"),
        REDIS_WAKE_ENABLED=False,
        REDIS_URL="",
        KNOWLEDGE_DAILY_RECOVERY_HOUR_UTC=3,
    )

    # Hold simulated clock 600ms before 03:00:00 UTC until startup drain completes
    # so slow runners cannot cross 03:00:00 UTC before the idle sleep window starts.
    sim_start = datetime(2026, 12, 15, 2, 59, 59, 400_000, tzinfo=UTC)
    mono_anchor: float | None = None

    # 1. Startup recovery for job enqueued with lost Redis signal before worker started
    startup_draft = await ingest_repo.create_draft(
        workspace_id=ws_id,
        user_id=user_id,
        raw_text_input="Startup drain recovers lost Redis signal.",
        now=sim_start,
    )
    startup_job = await job_repo.enqueue_job(
        workspace_id=ws_id,
        user_id=user_id,
        job_type="PROCESS_UPLOAD",
        ingest_id=startup_draft["id"],
        now=sim_start,
    )

    def _sim_now() -> datetime:
        if mono_anchor is None:
            return sim_start
        return sim_start + timedelta(seconds=time.monotonic() - mono_anchor)

    runner = KnowledgeWorkerRunner(
        cfg=cfg,
        pool=db_pool,
        vector_store=FakeVectorIndex(),
        model_provider=FakeModelProvider(),
        extraction_runner=SubprocessExtractionRunner(use_subprocess=False),
        heartbeat_path=tmp_path / "worker.heartbeat",
        now_fn=_sim_now,
    )
    loop_task = asyncio.create_task(runner.run_forever())
    try:
        async def _startup_done() -> bool:
            row = await job_repo.get_job(job_id=startup_job["id"])
            return row is not None and row["status"] == "completed"

        await _wait_until_async(_startup_done, timeout=1.5)
        mono_anchor = time.monotonic()
        # Allow worker to finish idle check and enter sleep waiting for 03:00 UTC
        await asyncio.sleep(0.05)

        # 2. Enqueue job while worker is sleeping (03:00 UTC timer pending), WITHOUT Redis signal
        missed_draft = await ingest_repo.create_draft(
            workspace_id=ws_id,
            user_id=user_id,
            raw_text_input="03:00 UTC daily recovery sweeps missed Redis signal.",
            now=sim_start,
        )
        missed_job = await job_repo.enqueue_job(
            workspace_id=ws_id,
            user_id=user_id,
            job_type="PROCESS_UPLOAD",
            ingest_id=missed_draft["id"],
            now=sim_start,
        )

        async def _daily_done() -> bool:
            row = await job_repo.get_job(job_id=missed_job["id"])
            return row is not None and row["status"] == "completed"

        await _wait_until_async(_daily_done, timeout=2.5)
    finally:
        runner.request_stop()
        await asyncio.wait_for(loop_task, timeout=3.0)
