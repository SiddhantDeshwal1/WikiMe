"""Standalone asynchronous worker for durable transactional email outbox delivery."""

from __future__ import annotations

import asyncio
import json
import logging
import os
import signal
import socket
import time
import uuid

import asyncpg

from app.auth.email import (
    EmailService,
    ResendEmailService,
    get_outbox_metrics,
    process_outbox_batch,
)
from app.config import Settings, get_settings, validate_runtime_settings
from app.db import close_db_pool, init_db_pool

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
    """Execute one claim-and-reconcile batch pass using a pooled connection."""
    async with pool.acquire() as conn:
        return await process_outbox_batch(
            conn,
            email_service,
            cfg,
            claim_owner=claim_owner,
            batch_size=cfg.OUTBOX_WORKER_BATCH_SIZE,
            reconcile=True,
        )


class OutboxWorkerRunner:
    """Polls email_outbox in bounded batches, reconciles deliveries, and logs metrics."""

    def __init__(
        self,
        *,
        cfg: Settings,
        pool: asyncpg.Pool,
        email_service: EmailService,
        claim_owner: str | None = None,
    ) -> None:
        self._cfg = cfg
        self._pool = pool
        self._email_service = email_service
        self._claim_owner = claim_owner or default_claim_owner()
        self._stop_event = asyncio.Event()
        self._last_metrics_logged_at: float | None = None
        self._last_metrics: dict[str, int] | None = None
        self._idle_poll_seconds = max(
            self._cfg.OUTBOX_WORKER_POLL_SECONDS,
            self._cfg.OUTBOX_WORKER_IDLE_POLL_SECONDS,
        )
        self._idle_streak = 0

    @property
    def claim_owner(self) -> str:
        return self._claim_owner

    def request_stop(self) -> None:
        """Signal the worker loop to exit cleanly after the active iteration."""
        self._stop_event.set()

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

    async def run_once(self) -> dict[str, int]:
        """Run one outbox processing iteration and periodic structured metrics log."""
        summary = await run_worker_iteration(
            self._pool,
            self._email_service,
            self._cfg,
            claim_owner=self._claim_owner,
        )
        if any(summary.values()):
            logger.info(
                "outbox_batch %s",
                json.dumps(
                    {
                        "event": "outbox_batch",
                        "claim_owner": self._claim_owner,
                        "summary": summary,
                    },
                    sort_keys=True,
                ),
            )
        await self.maybe_log_metrics()
        return summary

    def _next_poll_delay(self, summary: dict[str, int]) -> float:
        """Return next poll interval using exponential backoff when outbox is idle."""
        has_active_work = any(summary.values()) or (
            self._last_metrics is not None
            and any(
                self._last_metrics.get(key, 0) > 0
                for key in (
                    "pending",
                    "sending",
                    "accepted",
                    "failed",
                    "needs_reconciliation",
                )
            )
        )
        if has_active_work:
            self._idle_streak = 0
            return self._cfg.OUTBOX_WORKER_POLL_SECONDS

        delay = min(
            self._idle_poll_seconds,
            self._cfg.OUTBOX_WORKER_POLL_SECONDS * (2 ** min(self._idle_streak, 30)),
        )
        self._idle_streak += 1
        return delay

    async def run_forever(self, *, max_iterations: int | None = None) -> None:
        """Poll email_outbox until stopped or max_iterations is reached."""
        iterations = 0
        logger.info(
            "Starting outbox worker loop (claim_owner=%s, poll_seconds=%.2f, idle_poll_seconds=%.2f, batch_size=%d)",
            self._claim_owner,
            self._cfg.OUTBOX_WORKER_POLL_SECONDS,
            self._idle_poll_seconds,
            self._cfg.OUTBOX_WORKER_BATCH_SIZE,
        )
        while not self._stop_event.is_set():
            if max_iterations is not None and iterations >= max_iterations:
                break

            iterations += 1
            summary: dict[str, int] = {}
            try:
                summary = await self.run_once()
            except Exception as exc:  # noqa: BLE001
                logger.warning(
                    "Outbox worker iteration failed (claim_owner=%s, error_type=%s)",
                    self._claim_owner,
                    exc.__class__.__name__,
                )

            if self._stop_event.is_set():
                break
            if max_iterations is not None and iterations >= max_iterations:
                break

            try:
                await asyncio.wait_for(
                    self._stop_event.wait(),
                    timeout=self._next_poll_delay(summary),
                )
            except TimeoutError:
                continue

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
