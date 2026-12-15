"""Standalone asynchronous worker for dormant, wake-driven transactional email outbox delivery."""

from __future__ import annotations

import asyncio
import json
import logging
import os
import signal
import socket
import time
import uuid
from collections.abc import Callable
from contextlib import suppress
from datetime import UTC, datetime, timedelta
from typing import Any

import asyncpg
import redis.asyncio as redis_async
from redis.exceptions import RedisError

from app.auth.email import (
    EmailService,
    ResendEmailService,
    get_next_outbox_wakeup_at,
    get_outbox_metrics,
    process_outbox_batch,
    reconcile_stale_accepted_emails,
)
from app.config import Settings, get_settings, validate_runtime_settings
from app.db import close_db_pool, init_db_pool
from app.wake import WAKE_CHANNEL_OUTBOX

logger = logging.getLogger(__name__)


def default_claim_owner() -> str:
    """Build a unique identifier for this outbox worker process instance."""
    return f"{socket.gethostname()}:{os.getpid()}:{uuid.uuid4().hex[:8]}"


async def run_worker_iteration(
    pool: asyncpg.Pool,
    email_service: EmailService,
    cfg: Settings,
    *,
    claim_owner: str,
) -> dict[str, int]:
    """Execute one claim-and-deliver batch pass without GET /emails polling."""
    async with pool.acquire() as conn:
        return await process_outbox_batch(
            conn,
            email_service,
            cfg,
            claim_owner=claim_owner,
            batch_size=cfg.OUTBOX_WORKER_BATCH_SIZE,
            reconcile=False,
        )


class OutboxWorkerRunner:
    """Wake-driven outbox worker using Redis pub/sub, local retry timers, and 03:00 UTC recovery."""

    def __init__(
        self,
        *,
        cfg: Settings,
        pool: asyncpg.Pool,
        email_service: EmailService,
        claim_owner: str | None = None,
        now_fn: Callable[[], datetime] | None = None,
        redis_client: Any = None,
        redis_reconnect_base_seconds: float = 1.0,
        redis_reconnect_max_seconds: float = 60.0,
    ) -> None:
        self._cfg = cfg
        self._pool = pool
        self._email_service = email_service
        self._claim_owner = claim_owner or default_claim_owner()
        self._now_fn: Callable[[], datetime] = now_fn or (lambda: datetime.now(UTC))
        self._redis_client = redis_client
        self._redis_reconnect_base_seconds = max(0.01, float(redis_reconnect_base_seconds))
        self._redis_reconnect_max_seconds = max(
            self._redis_reconnect_base_seconds,
            float(redis_reconnect_max_seconds),
        )
        self._stop_event = asyncio.Event()
        self._wake_event = asyncio.Event()
        self._last_metrics_logged_at: float | None = None
        self._last_metrics: dict[str, int] | None = None
        self._next_due_at: datetime | None = None

    @property
    def claim_owner(self) -> str:
        return self._claim_owner

    def request_wake(self) -> None:
        """Wake the dormant worker loop immediately for outbox inspection."""
        self._wake_event.set()

    def request_stop(self) -> None:
        """Signal the worker loop and wake listener to exit cleanly."""
        self._stop_event.set()
        self._wake_event.set()

    def next_daily_recovery_at(self, now: datetime | None = None) -> datetime:
        """Return the next UTC daily recovery timestamp (default 03:00 UTC) after ``now``."""
        current = (now or self._now_fn()).astimezone(UTC)
        candidate = current.replace(
            hour=self._cfg.OUTBOX_DAILY_RECOVERY_HOUR_UTC,
            minute=0,
            second=0,
            microsecond=0,
        )
        if candidate <= current:
            candidate += timedelta(days=1)
        return candidate

    def compute_wait_timeout(
        self,
        *,
        now: datetime,
        next_due_at: datetime | None,
        next_recovery_at: datetime,
    ) -> tuple[float, str]:
        """Compute sleep seconds until the earliest local retry/lease timer or daily recovery."""
        current = now.astimezone(UTC)
        recovery_utc = next_recovery_at.astimezone(UTC)
        if next_due_at is not None:
            due_utc = next_due_at.astimezone(UTC)
            if due_utc <= recovery_utc:
                return max(0.0, (due_utc - current).total_seconds()), "local_timer"
        return max(0.0, (recovery_utc - current).total_seconds()), "daily_recovery"

    async def maybe_log_metrics(self, *, force: bool = False) -> dict[str, int] | None:
        """Log structured outbox status counts when the metrics interval elapses."""
        now = time.monotonic()
        if (
            not force
            and self._last_metrics_logged_at is not None
            and (now - self._last_metrics_logged_at)
            < self._cfg.OUTBOX_METRICS_LOG_INTERVAL_SECONDS
        ):
            return None

        async with self._pool.acquire() as conn:
            metrics = await get_outbox_metrics(conn)

        self._last_metrics_logged_at = now
        self._last_metrics = metrics
        logger.info(
            "outbox_metrics %s",
            json.dumps(
                {
                    "event": "outbox_metrics",
                    "claim_owner": self._claim_owner,
                    "counts": metrics,
                },
                sort_keys=True,
            ),
        )
        return metrics

    async def run_once(self, *, run_stale_reconcile: bool = True) -> dict[str, int]:
        """Drain due outbox batches, optionally run stale accepted scan, and refresh timer."""
        aggregate = {
            "claimed": 0,
            "accepted": 0,
            "delivered": 0,
            "failed": 0,
            "dead_letter": 0,
            "needs_reconciliation": 0,
            "stale_reconciled": 0,
        }

        while not self._stop_event.is_set():
            batch_summary = await run_worker_iteration(
                self._pool,
                self._email_service,
                self._cfg,
                claim_owner=self._claim_owner,
            )
            for key in (
                "claimed",
                "accepted",
                "delivered",
                "failed",
                "dead_letter",
                "needs_reconciliation",
            ):
                aggregate[key] += int(batch_summary.get(key, 0))

            if int(batch_summary.get("claimed", 0)) < self._cfg.OUTBOX_WORKER_BATCH_SIZE:
                break

        async with self._pool.acquire() as conn:
            if run_stale_reconcile:
                aggregate["stale_reconciled"] = await reconcile_stale_accepted_emails(
                    conn,
                    max_age_hours=self._cfg.OUTBOX_RECONCILIATION_AGE_HOURS,
                )
            self._next_due_at = await get_next_outbox_wakeup_at(
                conn,
                max_attempts=self._cfg.OUTBOX_MAX_ATTEMPTS,
            )

        if any(aggregate.values()):
            logger.info(
                "outbox_batch %s",
                json.dumps(
                    {
                        "event": "outbox_batch",
                        "claim_owner": self._claim_owner,
                        "summary": aggregate,
                    },
                    sort_keys=True,
                ),
            )
        await self.maybe_log_metrics()
        return aggregate

    def _should_listen_redis(self) -> bool:
        return bool(
            self._cfg.REDIS_ENABLED
            and self._cfg.REDIS_WAKE_ENABLED
            and (self._redis_client is not None or self._cfg.REDIS_URL.strip())
        )

    async def _listen_redis_wakes(self) -> None:
        """Listen on ``wikime:wake:outbox`` with exponential backoff and ZERO DB queries."""
        backoff = self._redis_reconnect_base_seconds
        while not self._stop_event.is_set():
            client = self._redis_client
            owns_client = False
            pubsub: Any = None
            try:
                if client is None:
                    client = redis_async.from_url(
                        self._cfg.REDIS_URL.strip(),
                        encoding="utf-8",
                        decode_responses=True,
                        socket_connect_timeout=5.0,
                        socket_timeout=None,
                        health_check_interval=30,
                    )
                    owns_client = True

                pubsub = client.pubsub(ignore_subscribe_messages=True)
                await pubsub.subscribe(WAKE_CHANNEL_OUTBOX)
                backoff = self._redis_reconnect_base_seconds

                while not self._stop_event.is_set():
                    message = await pubsub.get_message(
                        ignore_subscribe_messages=True,
                        timeout=None,
                    )
                    if message is not None:
                        self.request_wake()
            except asyncio.CancelledError:
                raise
            except (RedisError, OSError, TimeoutError, ValueError, RuntimeError) as exc:
                if self._stop_event.is_set():
                    break
                logger.warning(
                    "redis_wake_listener_error %s",
                    json.dumps(
                        {
                            "event": "redis_wake_listener_error",
                            "channel": WAKE_CHANNEL_OUTBOX,
                            "error_type": exc.__class__.__name__,
                            "backoff_seconds": round(backoff, 3),
                        },
                        sort_keys=True,
                    ),
                )
                try:
                    await asyncio.wait_for(self._stop_event.wait(), timeout=backoff)
                except TimeoutError:
                    pass
                backoff = min(self._redis_reconnect_max_seconds, backoff * 2.0)
            finally:
                if pubsub is not None:
                    with suppress(Exception):
                        await pubsub.aclose()
                if owns_client and client is not None:
                    with suppress(Exception):
                        await client.aclose()

    async def run_forever(self, *, max_iterations: int | None = None) -> None:
        """Run startup scan, then sleep between Redis wakes, local timers, and 03:00 UTC scans."""
        iterations = 0
        next_recovery_at = self.next_daily_recovery_at(self._now_fn())
        wake_reason = "startup"
        listener_task: asyncio.Task[None] | None = None
        if self._should_listen_redis():
            listener_task = asyncio.create_task(self._listen_redis_wakes())

        logger.info(
            "Starting dormant outbox worker (claim_owner=%s, recovery_hour_utc=%d, batch_size=%d)",
            self._claim_owner,
            self._cfg.OUTBOX_DAILY_RECOVERY_HOUR_UTC,
            self._cfg.OUTBOX_WORKER_BATCH_SIZE,
        )
        try:
            while not self._stop_event.is_set():
                if max_iterations is not None and iterations >= max_iterations:
                    break

                iterations += 1
                self._wake_event.clear()
                now_before = self._now_fn()
                due_recovery = wake_reason in ("startup", "daily_recovery") or (
                    now_before.astimezone(UTC) >= next_recovery_at
                )
                if now_before.astimezone(UTC) >= next_recovery_at:
                    next_recovery_at = self.next_daily_recovery_at(now_before)

                try:
                    await self.run_once(run_stale_reconcile=due_recovery)
                except Exception as exc:  # noqa: BLE001
                    logger.warning(
                        "Outbox worker iteration failed (claim_owner=%s, error_type=%s)",
                        self._claim_owner,
                        exc.__class__.__name__,
                    )
                    self._next_due_at = self._now_fn() + timedelta(
                        seconds=self._cfg.OUTBOX_WORKER_POLL_SECONDS
                    )

                if self._stop_event.is_set():
                    break
                if max_iterations is not None and iterations >= max_iterations:
                    break

                delay, timeout_reason = self.compute_wait_timeout(
                    now=self._now_fn(),
                    next_due_at=self._next_due_at,
                    next_recovery_at=next_recovery_at,
                )
                try:
                    await asyncio.wait_for(self._wake_event.wait(), timeout=delay)
                    wake_reason = "wake_signal"
                except TimeoutError:
                    wake_reason = timeout_reason
        finally:
            if listener_task is not None:
                listener_task.cancel()
                with suppress(asyncio.CancelledError):
                    await listener_task

        logger.info("Outbox worker loop stopped (claim_owner=%s)", self._claim_owner)


def _install_signal_handlers(
    loop: asyncio.AbstractEventLoop,
    runner: OutboxWorkerRunner,
) -> None:
    for sig in (signal.SIGINT, signal.SIGTERM):
        try:
            loop.add_signal_handler(sig, runner.request_stop)
        except NotImplementedError:
            signal.signal(sig, lambda _signum, _frame: runner.request_stop())


async def main_async(cfg: Settings | None = None) -> None:
    """Validate runtime settings, connect to PostgreSQL, and run the outbox worker."""
    resolved_cfg = cfg or get_settings()
    validate_runtime_settings(resolved_cfg)
    pool = await init_db_pool(
        resolved_cfg.POSTGRES_URL,
        min_size=0,
        max_size=5,
        max_inactive_connection_lifetime=60.0,
    )
    email_service = ResendEmailService(resolved_cfg)
    runner = OutboxWorkerRunner(
        cfg=resolved_cfg,
        pool=pool,
        email_service=email_service,
    )
    _install_signal_handlers(asyncio.get_running_loop(), runner)
    try:
        await runner.run_forever()
    finally:
        await close_db_pool()


def main() -> None:
    """CLI entrypoint for `python -m app.auth.worker`."""
    if not logging.getLogger().handlers:
        logging.basicConfig(
            level=logging.INFO,
            format="%(asctime)s %(levelname)s [%(name)s] %(message)s",
        )
    asyncio.run(main_async())


if __name__ == "__main__":
    main()
