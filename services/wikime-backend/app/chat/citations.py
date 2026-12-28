"""Authoritative PostgreSQL citation sanitization and tombstone checks."""

from __future__ import annotations

import asyncio
import json
import logging
import math
import uuid
from collections.abc import AsyncIterator, Callable, Mapping
from datetime import UTC, date, datetime, timedelta
from typing import Annotated, Any

import asyncpg
from fastapi import APIRouter, Depends, File, Form, Query, Request, UploadFile, status
from fastapi.responses import StreamingResponse
from wikime_db.repositories import (
    ConflictRepository,
    ConversationRepository,
    IdempotencyRepository,
    IngestRepository,
    TokenUsageRepository,
    compute_request_hash,
)

from app.ai_client import AiClientProtocol, AiServiceError, get_ai_client
from app.auth.deps import ApiError, AuthContext, AuthContextDep, KnowledgeAuthDep
from app.cache import CacheDep, build_cached_json_response
from app.chat.schemas import (
    AudioTranscriptionResponse,
    ChatCapabilitiesResponse,
    ChatMessageDTO,
    ChatRequest,
    ConversationDetailDTO,
    ConversationDTO,
    ConversationListResponse,
    DailyTokenUsageItemDTO,
    DeleteConversationResponse,
    ModelProfileCapabilityDTO,
    TokenLimitWindowDTO,
    TokenUsageResponseDTO,
    UploadCapabilitiesDTO,
    parse_chat_ref,
)
from app.config import Settings, get_settings
from app.db import get_conn, get_db_pool
from app.knowledge.mappers import _draft_to_dto
from app.knowledge.schemas import IngestDraftDTO
from app.knowledge.storage import (
    ALLOWED_EXTENSIONS,
    ALLOWED_FILENAMES,
    STREAM_CHUNK_BYTES,
    get_mime_hints,
    sanitize_filename,
)

from app.chat.telemetry import _parse_optional_uuid


async def _sanitize_message_citations(
    messages: list[dict[str, Any]],
    *,
    workspace_id: uuid.UUID,
    user_id: uuid.UUID,
    conn: asyncpg.Connection,
) -> list[dict[str, Any]]:
    """Recheck persisted citations against authoritative PG item and source-revision state."""
    item_ids: set[uuid.UUID] = set()
    rev_ids: set[uuid.UUID] = set()
    for msg in messages:
        for cit in msg.get("citations") or []:
            if not isinstance(cit, dict):
                continue
            item_uuid = _parse_optional_uuid(cit.get("item_id"))
            if item_uuid is not None:
                item_ids.add(item_uuid)
            rev_uuid = _parse_optional_uuid(cit.get("source_revision_id"))
            if rev_uuid is not None:
                rev_ids.add(rev_uuid)

    if not item_ids and not rev_ids:
        return messages

    items_by_id: dict[uuid.UUID, asyncpg.Record] = {}
    if item_ids:
        item_rows = await conn.fetch(
            """
            SELECT
                i.id,
                i.workspace_id,
                i.user_id,
                i.deleted_at,
                i.lifecycle_status,
                EXISTS (
                    SELECT 1 FROM memory_version_sources mvs
                    WHERE mvs.item_version_id = i.current_version_id
                ) AS has_v2_sources,
                EXISTS (
                    SELECT 1
                    FROM memory_version_sources mvs
                    JOIN knowledge_source_revisions ksr
                      ON ksr.id = mvs.source_revision_id
                     AND ksr.workspace_id = mvs.workspace_id
                     AND ksr.user_id = mvs.user_id
                    WHERE mvs.item_version_id = i.current_version_id
                      AND ksr.deleted_at IS NULL
                ) AS has_active_v2_sources
            FROM items i
            WHERE i.id = ANY($1::uuid[]);
            """,
            list(item_ids),
        )
        items_by_id = {r["id"]: r for r in item_rows}

    revs_by_id: dict[uuid.UUID, asyncpg.Record] = {}
    if rev_ids:
        rev_rows = await conn.fetch(
            """
            SELECT id, workspace_id, user_id, deleted_at
            FROM knowledge_source_revisions
            WHERE id = ANY($1::uuid[]);
            """,
            list(rev_ids),
        )
        revs_by_id = {r["id"]: r for r in rev_rows}

    sanitized_messages: list[dict[str, Any]] = []
    for msg in messages:
        raw_citations = msg.get("citations") or []
        if not raw_citations:
            sanitized_messages.append(msg)
            continue

        new_citations: list[Any] = []
        changed = False
        for cit in raw_citations:
            if not isinstance(cit, dict):
                new_citations.append(cit)
                continue

            item_uuid = _parse_optional_uuid(cit.get("item_id"))
            rev_uuid = _parse_optional_uuid(cit.get("source_revision_id"))
            unavailable = False

            if item_uuid is not None and item_uuid in items_by_id:
                item_row = items_by_id[item_uuid]
                if (
                    item_row["deleted_at"] is not None
                    or item_row["lifecycle_status"] in {"DELETED", "DISCARDED"}
                    or item_row["workspace_id"] != workspace_id
                    or item_row["user_id"] != user_id
                    or (
                        bool(item_row["has_v2_sources"])
                        and not bool(item_row["has_active_v2_sources"])
                    )
                ):
                    unavailable = True

            if not unavailable and rev_uuid is not None and rev_uuid in revs_by_id:
                rev_row = revs_by_id[rev_uuid]
                if (
                    rev_row["deleted_at"] is not None
                    or rev_row["workspace_id"] != workspace_id
                    or rev_row["user_id"] != user_id
                ):
                    unavailable = True

            if unavailable:
                changed = True
                tombstone = {
                    k: v
                    for k, v in cit.items()
                    if k in {"item_id", "source_revision_id", "chunk_index"}
                }
                tombstone["source_unavailable"] = True
                tombstone["reason"] = "Source removed or inaccessible"
                new_citations.append(tombstone)
            else:
                new_citations.append(cit)

        if changed:
            msg_copy = dict(msg)
            msg_copy["citations"] = new_citations
            sanitized_messages.append(msg_copy)
        else:
            sanitized_messages.append(msg)

    return sanitized_messages
