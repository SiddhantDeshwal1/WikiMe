"""Repository for durable knowledge_jobs with SKIP LOCKED claims, leases, and backoff."""

from __future__ import annotations

import uuid
from collections.abc import Mapping, Sequence
from datetime import datetime, timedelta
from typing import Any

import asyncpg

from wikime_db.repositories._base import (
    as_uuid,
    borrow_conn,
    decode_jsonb,
    encode_jsonb,
    utc_now,
)


def compute_backoff_seconds(
    attempt_count: int,
    *,
    base_seconds: float = 5.0,
    max_seconds: float = 300.0,
) -> float:
    """Compute bounded exponential backoff delay in seconds."""
    exponent = max(0, int(attempt_count) - 1)
    return float(min(max_seconds, base_seconds * (2**exponent)))


def _row_to_job(row: asyncpg.Record) -> dict[str, Any]:
    data = dict(row)
    data["payload"] = decode_jsonb(data.get("payload"), default={})
    data["checkpoint_json"] = decode_jsonb(data.get("checkpoint_json"), default={})
    return data


class JobRepository:
    """PostgreSQL durable job queue backed by knowledge_jobs."""

    def __init__(self, pool: asyncpg.Pool | None = None) -> None:
        self._pool = pool

    async def enqueue_job(
        self,
        *,
        workspace_id: uuid.UUID | str,
        user_id: uuid.UUID | str,
        job_type: str,
        ingest_id: uuid.UUID | str | None = None,
        target_revision: int = 1,
        max_attempts: int = 5,
        payload: Mapping[str, Any] | None = None,
        next_attempt_at: datetime | None = None,
        source_revision_id: uuid.UUID | str | None = None,
        build_id: uuid.UUID | str | None = None,
        manifest_fingerprint: str | None = None,
        checkpoint_json: dict[str, Any] | None = None,
        idempotency_key: str | None = None,
        now: datetime | None = None,
        conn: asyncpg.Connection | None = None,
    ) -> dict[str, Any]:
        """Enqueue a new knowledge_jobs task with optional v2 linkage and idempotency."""
        ts = utc_now(now)
        run_at = utc_now(next_attempt_at) if next_attempt_at is not None else ts
        ws_id = as_uuid(workspace_id)
        uid = as_uuid(user_id)
        src_rev_id = as_uuid(source_revision_id) if source_revision_id is not None else None
        bid = as_uuid(build_id) if build_id is not None else None
        norm_idem_key = (
            idempotency_key.strip() or None if idempotency_key is not None else None
        )
        async with borrow_conn(self._pool, conn) as db:
            row = await db.fetchrow(
                """
                INSERT INTO knowledge_jobs (
                    ingest_id, workspace_id, user_id, job_type, status,
                    target_revision, attempt_count, max_attempts,
                    next_attempt_at, payload, source_revision_id, build_id,
                    manifest_fingerprint, checkpoint_json, idempotency_key,
                    created_at, updated_at
                )
                VALUES (
                    $1, $2, $3, $4, 'queued',
                    $5, 0, $6,
                    $7, $8::jsonb, $9, $10,
                    $11, $12::jsonb, $13,
                    $14, $14
                )
                ON CONFLICT (workspace_id, user_id, job_type, idempotency_key)
                    WHERE idempotency_key IS NOT NULL
                    DO NOTHING
                RETURNING *;
                """,
                as_uuid(ingest_id) if ingest_id is not None else None,
                ws_id,
                uid,
                job_type,
                int(target_revision),
                max(1, int(max_attempts)),
                run_at,
                encode_jsonb(dict(payload) if payload is not None else {}, default={}),
                src_rev_id,
                bid,
                manifest_fingerprint,
                encode_jsonb(
                    dict(checkpoint_json) if checkpoint_json is not None else {},
                    default={},
                ),
                norm_idem_key,
                ts,
            )
            if row is None and norm_idem_key is not None:
                row = await db.fetchrow(
                    """
                    SELECT * FROM knowledge_jobs
                    WHERE workspace_id = $1
                      AND user_id = $2
                      AND job_type = $3
                      AND idempotency_key = $4
                    LIMIT 1;
                    """,
                    ws_id,
                    uid,
                    job_type,
                    norm_idem_key,
                )
            assert row is not None
            return _row_to_job(row)

    async def claim_next_job(
        self,
        *,
        worker_id: str,
        job_types: Sequence[str] | None = None,
        lease_seconds: int = 120,
        now: datetime | None = None,
        conn: asyncpg.Connection | None = None,
    ) -> dict[str, Any] | None:
        """Atomically claim the next due or lease-expired job via FOR UPDATE SKIP LOCKED."""
        if not worker_id or not worker_id.strip():
            raise ValueError("worker_id must be non-empty.")
        ts = utc_now(now)
        lease_until = ts + timedelta(seconds=max(1, int(lease_seconds)))
        types_filter = list(job_types) if job_types else None

        async with borrow_conn(self._pool, conn) as db:
            row = await db.fetchrow(
                """
                WITH candidate AS (
                    SELECT id
                    FROM knowledge_jobs
                    WHERE (
                        (status IN ('queued', 'failed') AND next_attempt_at <= $1)
                        OR (
                            status = 'running'
                            AND lease_expires_at IS NOT NULL
                            AND lease_expires_at <= $1
                        )
                    )
                      AND attempt_count < max_attempts
                      AND ($3::text[] IS NULL OR job_type = ANY($3::text[]))
                    ORDER BY next_attempt_at ASC, created_at ASC
                    LIMIT 1
                    FOR UPDATE SKIP LOCKED
                )
                UPDATE knowledge_jobs kj
                SET status = 'running',
                    claim_owner = $2,
                    claimed_at = $1,
                    heartbeat_at = $1,
                    lease_expires_at = $4,
                    attempt_count = kj.attempt_count + 1,
                    updated_at = $1
                FROM candidate
                WHERE kj.id = candidate.id
                RETURNING kj.*;
                """,
                ts,
                worker_id,
                types_filter,
                lease_until,
            )
            return _row_to_job(row) if row is not None else None

    async def heartbeat_job(
        self,
        *,
        job_id: uuid.UUID | str,
        worker_id: str,
        lease_seconds: int = 120,
        stage: str | None = None,
        now: datetime | None = None,
        conn: asyncpg.Connection | None = None,
    ) -> bool:
        """Extend the lease for a running job only if still owned by worker_id."""
        ts = utc_now(now)
        lease_until = ts + timedelta(seconds=max(1, int(lease_seconds)))
        async with borrow_conn(self._pool, conn) as db:
            updated_id = await db.fetchval(
                """
                UPDATE knowledge_jobs
                SET heartbeat_at = $3,
                    lease_expires_at = $4,
                    last_stage = COALESCE($5, last_stage),
                    updated_at = $3
                WHERE id = $1
                  AND status = 'running'
                  AND claim_owner = $2
                RETURNING id;
                """,
                as_uuid(job_id),
                worker_id,
                ts,
                lease_until,
                stage,
            )
            return updated_id is not None

    async def complete_job(
        self,
        *,
        job_id: uuid.UUID | str,
        worker_id: str,
        stage: str | None = None,
        now: datetime | None = None,
        conn: asyncpg.Connection | None = None,
    ) -> dict[str, Any] | None:
        """Mark a claimed running job as completed."""
        ts = utc_now(now)
        async with borrow_conn(self._pool, conn) as db:
            row = await db.fetchrow(
                """
                UPDATE knowledge_jobs
                SET status = 'completed',
                    lease_expires_at = NULL,
                    heartbeat_at = $3,
                    last_stage = COALESCE($4, last_stage),
                    last_error_code = NULL,
                    last_error_message = NULL,
                    updated_at = $3
                WHERE id = $1
                  AND status = 'running'
                  AND claim_owner = $2
                RETURNING *;
                """,
                as_uuid(job_id),
                worker_id,
                ts,
                stage,
            )
            return _row_to_job(row) if row is not None else None

    async def fail_job(
        self,
        *,
        job_id: uuid.UUID | str,
        worker_id: str,
        error_code: str,
        error_message: str,
        retryable: bool = True,
        stage: str | None = None,
        base_backoff_seconds: float = 5.0,
        max_backoff_seconds: float = 300.0,
        now: datetime | None = None,
        conn: asyncpg.Connection | None = None,
    ) -> dict[str, Any] | None:
        """Fail a claimed job, scheduling bounded exponential backoff or dead_letter."""
        ts = utc_now(now)
        jid = as_uuid(job_id)

        async with borrow_conn(self._pool, conn) as db:
            current = await db.fetchrow(
                """
                SELECT id, attempt_count, max_attempts
                FROM knowledge_jobs
                WHERE id = $1 AND status = 'running' AND claim_owner = $2
                FOR UPDATE;
                """,
                jid,
                worker_id,
            )
            if current is None:
                return None

            exhausted = current["attempt_count"] >= current["max_attempts"]
            if not retryable or exhausted:
                next_status = "dead_letter"
                next_attempt = ts
            else:
                next_status = "failed"
                delay = compute_backoff_seconds(
                    current["attempt_count"],
                    base_seconds=base_backoff_seconds,
                    max_seconds=max_backoff_seconds,
                )
                next_attempt = ts + timedelta(seconds=delay)

            row = await db.fetchrow(
                """
                UPDATE knowledge_jobs
                SET status = $2,
                    lease_expires_at = NULL,
                    next_attempt_at = $3,
                    last_stage = COALESCE($4, last_stage),
                    last_error_code = $5,
                    last_error_message = $6,
                    retryable = $7,
                    updated_at = $8
                WHERE id = $1
                RETURNING *;
                """,
                jid,
                next_status,
                next_attempt,
                stage,
                error_code,
                error_message,
                bool(retryable),
                ts,
            )
            return _row_to_job(row) if row is not None else None

    async def reap_exhausted_leases(
        self,
        *,
        now: datetime | None = None,
        conn: asyncpg.Connection | None = None,
    ) -> int:
        """Move expired running jobs that have exhausted max_attempts into dead_letter."""
        ts = utc_now(now)
        async with borrow_conn(self._pool, conn) as db:
            rows = await db.fetch(
                """
                UPDATE knowledge_jobs
                SET status = 'dead_letter',
                    lease_expires_at = NULL,
                    last_error_code = COALESCE(last_error_code, 'LEASE_EXHAUSTED'),
                    last_error_message = COALESCE(
                        last_error_message,
                        'Worker lease expired after reaching max_attempts.'
                    ),
                    retryable = FALSE,
                    updated_at = $1
                WHERE status = 'running'
                  AND lease_expires_at IS NOT NULL
                  AND lease_expires_at <= $1
                  AND attempt_count >= max_attempts
                RETURNING id;
                """,
                ts,
            )
            return len(rows)

    async def cancel_jobs_for_ingest(
        self,
        *,
        ingest_id: uuid.UUID | str,
        now: datetime | None = None,
        conn: asyncpg.Connection | None = None,
    ) -> int:
        """Cancel queued/failed jobs for a discarded ingest draft."""
        ts = utc_now(now)
        async with borrow_conn(self._pool, conn) as db:
            rows = await db.fetch(
                """
                UPDATE knowledge_jobs
                SET status = 'cancelled',
                    lease_expires_at = NULL,
                    updated_at = $2
                WHERE ingest_id = $1
                  AND status IN ('queued', 'failed')
                RETURNING id;
                """,
                as_uuid(ingest_id),
                ts,
            )
            return len(rows)

    async def get_job(
        self,
        *,
        job_id: uuid.UUID | str,
        conn: asyncpg.Connection | None = None,
    ) -> dict[str, Any] | None:
        """Fetch a single job by ID."""
        async with borrow_conn(self._pool, conn) as db:
            row = await db.fetchrow(
                "SELECT * FROM knowledge_jobs WHERE id = $1;",
                as_uuid(job_id),
            )
            return _row_to_job(row) if row is not None else None
