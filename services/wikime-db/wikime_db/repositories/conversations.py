"""Repository for persistent chat conversations and idempotent messages."""

from __future__ import annotations

import uuid
from collections.abc import Mapping, Sequence
from datetime import datetime
from typing import Any

import asyncpg

from wikime_db.repositories._base import (
    as_uuid,
    borrow_conn,
    decode_jsonb,
    encode_jsonb,
    utc_now,
)


def _row_to_message(row: asyncpg.Record) -> dict[str, Any]:
    data = dict(row)
    data["citations"] = decode_jsonb(data.get("citations"), default=[])
    data["retrieval_metadata"] = decode_jsonb(
        data.get("retrieval_metadata"), default={}
    )
    return data


class ConversationRepository:
    """Data access for conversations and conversation_messages."""

    def __init__(self, pool: asyncpg.Pool | None = None) -> None:
        self._pool = pool

    async def create_conversation(
        self,
        *,
        workspace_id: uuid.UUID | str,
        user_id: uuid.UUID | str,
        title: str = "New Chat",
        now: datetime | None = None,
        conn: asyncpg.Connection | None = None,
    ) -> dict[str, Any]:
        """Create a new chat conversation."""
        ts = utc_now(now)
        async with borrow_conn(self._pool, conn) as db:
            row = await db.fetchrow(
                """
                INSERT INTO conversations (
                    workspace_id, user_id, title, last_message_at, created_at, updated_at
                )
                VALUES ($1, $2, $3, $4, $4, $4)
                RETURNING *;
                """,
                as_uuid(workspace_id),
                as_uuid(user_id),
                (title or "New Chat").strip()[:200] or "New Chat",
                ts,
            )
            assert row is not None
            return dict(row)

    async def list_conversations(
        self,
        *,
        workspace_id: uuid.UUID | str,
        user_id: uuid.UUID | str,
        limit: int = 50,
        offset: int = 0,
        conn: asyncpg.Connection | None = None,
    ) -> list[dict[str, Any]]:
        """List active (non-deleted) conversations ordered by most recent message."""
        async with borrow_conn(self._pool, conn) as db:
            rows = await db.fetch(
                """
                SELECT * FROM conversations
                WHERE workspace_id = $1
                  AND user_id = $2
                  AND deleted_at IS NULL
                ORDER BY last_message_at DESC, created_at DESC
                LIMIT $3 OFFSET $4;
                """,
                as_uuid(workspace_id),
                as_uuid(user_id),
                max(1, int(limit)),
                max(0, int(offset)),
            )
            return [dict(r) for r in rows]

    async def get_conversation(
        self,
        *,
        conversation_id: uuid.UUID | str,
        workspace_id: uuid.UUID | str,
        user_id: uuid.UUID | str,
        message_limit: int | None = None,
        conn: asyncpg.Connection | None = None,
    ) -> dict[str, Any] | None:
        """Fetch a conversation with its messages ordered chronologically (optionally bounded to the latest N)."""
        cid = as_uuid(conversation_id)
        ws_id = as_uuid(workspace_id)
        uid = as_uuid(user_id)

        async with borrow_conn(self._pool, conn) as db:
            conv = await db.fetchrow(
                """
                SELECT * FROM conversations
                WHERE id = $1
                  AND workspace_id = $2
                  AND user_id = $3
                  AND deleted_at IS NULL;
                """,
                cid,
                ws_id,
                uid,
            )
            if conv is None:
                return None

            if message_limit is not None and int(message_limit) > 0:
                messages = await db.fetch(
                    """
                    SELECT * FROM (
                        SELECT * FROM conversation_messages
                        WHERE conversation_id = $1
                        ORDER BY created_at DESC, id DESC
                        LIMIT $2
                    ) recent
                    ORDER BY created_at ASC, id ASC;
                    """,
                    cid,
                    int(message_limit),
                )
            else:
                messages = await db.fetch(
                    """
                    SELECT * FROM conversation_messages
                    WHERE conversation_id = $1
                    ORDER BY created_at ASC, id ASC;
                    """,
                    cid,
                )
            result = dict(conv)
            result["messages"] = [_row_to_message(m) for m in messages]
            return result

    async def soft_delete_conversation(
        self,
        *,
        conversation_id: uuid.UUID | str,
        workspace_id: uuid.UUID | str,
        user_id: uuid.UUID | str,
        now: datetime | None = None,
        conn: asyncpg.Connection | None = None,
    ) -> bool:
        """Soft-delete a conversation; returns True if a row was updated."""
        ts = utc_now(now)
        async with borrow_conn(self._pool, conn) as db:
            deleted_id = await db.fetchval(
                """
                UPDATE conversations
                SET deleted_at = $4, updated_at = $4
                WHERE id = $1
                  AND workspace_id = $2
                  AND user_id = $3
                  AND deleted_at IS NULL
                RETURNING id;
                """,
                as_uuid(conversation_id),
                as_uuid(workspace_id),
                as_uuid(user_id),
                ts,
            )
            return deleted_id is not None

    async def get_message_by_client_request_id(
        self,
        *,
        conversation_id: uuid.UUID | str,
        client_request_id: str,
        conn: asyncpg.Connection | None = None,
    ) -> dict[str, Any] | None:
        """Fetch an existing message matching (conversation_id, client_request_id)."""
        async with borrow_conn(self._pool, conn) as db:
            row = await db.fetchrow(
                """
                SELECT * FROM conversation_messages
                WHERE conversation_id = $1 AND client_request_id = $2;
                """,
                as_uuid(conversation_id),
                client_request_id,
            )
            return _row_to_message(row) if row is not None else None

    async def append_message(
        self,
        *,
        conversation_id: uuid.UUID | str,
        workspace_id: uuid.UUID | str,
        user_id: uuid.UUID | str,
        role: str,
        content: str,
        status: str = "completed",
        citations: Sequence[Mapping[str, Any]] = (),
        retrieval_metadata: Mapping[str, Any] | None = None,
        client_request_id: str | None = None,
        now: datetime | None = None,
        completed_at: datetime | None = None,
        conn: asyncpg.Connection | None = None,
    ) -> dict[str, Any]:
        """Append a message to a conversation and update last_message_at."""
        ts = utc_now(now)
        cid = as_uuid(conversation_id)
        ws_id = as_uuid(workspace_id)
        uid = as_uuid(user_id)
        done_at = (
            utc_now(completed_at)
            if completed_at is not None
            else (ts if status in {"completed", "stopped", "no_answer"} else None)
        )

        async with borrow_conn(self._pool, conn) as db:
            row = await db.fetchrow(
                """
                INSERT INTO conversation_messages (
                    conversation_id, workspace_id, user_id, role, content,
                    status, citations, retrieval_metadata, client_request_id,
                    created_at, completed_at
                )
                VALUES (
                    $1, $2, $3, $4, $5,
                    $6, $7::jsonb, $8::jsonb, $9,
                    $10, $11
                )
                RETURNING *;
                """,
                cid,
                ws_id,
                uid,
                role,
                content,
                status,
                encode_jsonb(list(citations), default=[]),
                encode_jsonb(
                    dict(retrieval_metadata) if retrieval_metadata is not None else {},
                    default={},
                ),
                client_request_id,
                ts,
                done_at,
            )
            assert row is not None

            await db.execute(
                """
                UPDATE conversations
                SET last_message_at = $2, updated_at = $2
                WHERE id = $1;
                """,
                cid,
                ts,
            )
            return _row_to_message(row)

    async def update_message_completion(
        self,
        *,
        message_id: uuid.UUID | str,
        content: str,
        status: str,
        citations: Sequence[Mapping[str, Any]] | None = None,
        retrieval_metadata: Mapping[str, Any] | None = None,
        completed_at: datetime | None = None,
        conn: asyncpg.Connection | None = None,
    ) -> dict[str, Any] | None:
        """Update final content, status, citations, and completion timestamp for a streamed reply."""
        ts = utc_now(completed_at)
        async with borrow_conn(self._pool, conn) as db:
            row = await db.fetchrow(
                """
                UPDATE conversation_messages
                SET content = $2,
                    status = $3,
                    citations = COALESCE($4::jsonb, citations),
                    retrieval_metadata = COALESCE($5::jsonb, retrieval_metadata),
                    completed_at = $6
                WHERE id = $1
                RETURNING *;
                """,
                as_uuid(message_id),
                content,
                status,
                encode_jsonb(list(citations)) if citations is not None else None,
                encode_jsonb(dict(retrieval_metadata))
                if retrieval_metadata is not None
                else None,
                ts,
            )
            return _row_to_message(row) if row is not None else None

    async def search_conversations(
        self,
        *,
        workspace_id: uuid.UUID | str,
        user_id: uuid.UUID | str,
        query_text: str,
        limit: int = 20,
        conn: asyncpg.Connection | None = None,
    ) -> list[dict[str, Any]]:
        """Search non-deleted conversations and messages matching query_text."""
        cleaned = (query_text or "").strip()
        if not cleaned:
            return []
        pattern = f"%{cleaned}%"

        async with borrow_conn(self._pool, conn) as db:
            rows = await db.fetch(
                """
                SELECT DISTINCT ON (c.id)
                    c.id AS conversation_id,
                    c.title,
                    c.last_message_at,
                    cm.id AS matched_message_id,
                    cm.role AS matched_role,
                    cm.content AS matched_content,
                    cm.created_at AS matched_created_at
                FROM conversations c
                LEFT JOIN conversation_messages cm ON cm.conversation_id = c.id
                WHERE c.workspace_id = $1
                  AND c.user_id = $2
                  AND c.deleted_at IS NULL
                  AND (c.title ILIKE $3 OR cm.content ILIKE $3)
                ORDER BY c.id, cm.created_at DESC NULLS LAST
                LIMIT $4;
                """,
                as_uuid(workspace_id),
                as_uuid(user_id),
                pattern,
                max(1, int(limit)),
            )
            return [dict(r) for r in rows]
