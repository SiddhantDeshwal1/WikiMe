"""Repository for per-user daily AI token usage accounting."""

from __future__ import annotations

import uuid
from datetime import date, datetime
from typing import Any

import asyncpg

from wikime_db.repositories._base import as_uuid, borrow_conn, utc_now


def _coerce_date(value: date | datetime) -> date:
    if isinstance(value, datetime):
        return value.date()
    return value


class TokenUsageRepository:
    """Data access for daily_ai_token_usage ledger and ai_token_usage_events windows."""

    def __init__(self, pool: asyncpg.Pool | None = None) -> None:
        self._pool = pool

    async def record_daily_usage(
        self,
        *,
        user_id: uuid.UUID | str,
        usage_date: date | datetime,
        prompt_tokens: int,
        completion_tokens: int,
        total_tokens: int,
        request_increment: int = 1,
        now: datetime | None = None,
        conn: asyncpg.Connection | None = None,
    ) -> dict[str, Any]:
        """Atomically upsert daily token usage and record an event row in one transaction."""
        ts = utc_now(now)
        uid = as_uuid(user_id)
        day = _coerce_date(usage_date)
        p_tokens = max(0, int(prompt_tokens))
        c_tokens = max(0, int(completion_tokens))
        t_tokens = max(0, int(total_tokens))
        req_inc = max(0, int(request_increment))

        async def _write(db: asyncpg.Connection) -> dict[str, Any]:
            row = await db.fetchrow(
                """
                INSERT INTO daily_ai_token_usage (
                    user_id,
                    usage_date,
                    prompt_tokens,
                    completion_tokens,
                    total_tokens,
                    request_count,
                    created_at,
                    updated_at
                )
                VALUES ($1, $2, $3, $4, $5, $6, $7, $7)
                ON CONFLICT (user_id, usage_date) DO UPDATE
                SET
                    prompt_tokens = daily_ai_token_usage.prompt_tokens + EXCLUDED.prompt_tokens,
                    completion_tokens = daily_ai_token_usage.completion_tokens + EXCLUDED.completion_tokens,
                    total_tokens = daily_ai_token_usage.total_tokens + EXCLUDED.total_tokens,
                    request_count = daily_ai_token_usage.request_count + EXCLUDED.request_count,
                    updated_at = EXCLUDED.updated_at
                RETURNING *;
                """,
                uid,
                day,
                p_tokens,
                c_tokens,
                t_tokens,
                req_inc,
                ts,
            )
            assert row is not None
            if req_inc > 0 or t_tokens > 0:
                await db.execute(
                    """
                    INSERT INTO ai_token_usage_events (
                        user_id,
                        prompt_tokens,
                        completion_tokens,
                        total_tokens,
                        created_at
                    )
                    VALUES ($1, $2, $3, $4, $5);
                    """,
                    uid,
                    p_tokens,
                    c_tokens,
                    t_tokens,
                    ts,
                )
            return dict(row)

        async with borrow_conn(self._pool, conn) as db:
            if db.is_in_transaction():
                return await _write(db)
            async with db.transaction():
                return await _write(db)

    async def get_window_usage(
        self,
        *,
        user_id: uuid.UUID | str,
        window_start: datetime,
        now: datetime | None = None,
        conn: asyncpg.Connection | None = None,
    ) -> dict[str, Any]:
        """Return rolling-window token usage summary for a user in [window_start, now]."""
        uid = as_uuid(user_id)
        start = utc_now(window_start)
        end = utc_now(now)

        async with borrow_conn(self._pool, conn) as db:
            row = await db.fetchrow(
                """
                SELECT
                    COALESCE(SUM(total_tokens), 0)::bigint AS used_tokens,
                    MIN(created_at) AS oldest_event_at,
                    COUNT(*)::int AS request_count
                FROM ai_token_usage_events
                WHERE user_id = $1
                  AND created_at >= $2
                  AND created_at <= $3;
                """,
                uid,
                start,
                end,
            )
            assert row is not None
            return {
                "used_tokens": int(row["used_tokens"]),
                "oldest_event_at": row["oldest_event_at"],
                "request_count": int(row["request_count"]),
            }

    async def get_daily_usage(
        self,
        *,
        user_id: uuid.UUID | str,
        start_date: date | datetime,
        end_date: date | datetime,
        conn: asyncpg.Connection | None = None,
    ) -> list[dict[str, Any]]:
        """Return daily token usage rows for a user in [start_date, end_date] ascending."""
        uid = as_uuid(user_id)
        start = _coerce_date(start_date)
        end = _coerce_date(end_date)

        async with borrow_conn(self._pool, conn) as db:
            rows = await db.fetch(
                """
                SELECT
                    user_id,
                    usage_date,
                    prompt_tokens,
                    completion_tokens,
                    total_tokens,
                    request_count,
                    created_at,
                    updated_at
                FROM daily_ai_token_usage
                WHERE user_id = $1
                  AND usage_date >= $2
                  AND usage_date <= $3
                ORDER BY usage_date ASC;
                """,
                uid,
                start,
                end,
            )
            return [dict(row) for row in rows]
