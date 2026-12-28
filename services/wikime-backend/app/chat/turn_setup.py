"""Persistent chat turn setup, idempotent replay checks, and temporary history sanitization."""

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

from app.chat.citations import _sanitize_message_citations
from app.chat.replay import _replay_existing_response_sse
from app.chat.telemetry import (
    _sanitize_clarification_history_metadata,
)


async def prepare_chat_turn(
    *,
    request: Request,
    payload: ChatRequest,
    auth: AuthContext,
    cache: Any,
    pool: asyncpg.Pool,
    conv_repo: Any,
    idempotency_repo: Any,
    query: str,
    request_id: str,
    resolved_effort: str,
    default_effective_model: str,
) -> tuple[uuid.UUID | None, uuid.UUID | None, list[dict[str, Any]], StreamingResponse | None]:
    conv_id: uuid.UUID | None = None if payload.temporary else payload.conversation_id
    assistant_msg_id: uuid.UUID | None = None
    history: list[dict[str, Any]] = []

    if not payload.temporary:
        header_idem_key = (request.headers.get("idempotency-key") or "").strip() or None
        client_req_id = (payload.client_request_id or "").strip() or None
        effective_client_req_id = client_req_id or header_idem_key
        chat_start_key = header_idem_key or client_req_id

        async with pool.acquire() as conn:
            if conv_id is None and chat_start_key is not None:
                start_hash = compute_request_hash(
                    {
                        "query": query,
                        "model_profile": payload.model_profile,
                        "effort": resolved_effort,
                        "allow_general_knowledge": bool(payload.allow_general_knowledge),
                    }
                )
                now = datetime.now(UTC)
                replay_conv_id: uuid.UUID | None = None
                replay_client_req_id: str = effective_client_req_id or chat_start_key
                created_new = False

                async with conn.transaction():
                    idem = await idempotency_repo.get_or_reserve(
                        user_id=auth.user_id,
                        workspace_id=auth.workspace_id,
                        scope="chat_start",
                        idempotency_key=chat_start_key,
                        request_hash=start_hash,
                        now=now,
                        conn=conn,
                    )
                    if idem.status == "conflict":
                        raise ApiError(
                            status_code=status.HTTP_409_CONFLICT,
                            code="IDEMPOTENCY_CONFLICT",
                            detail="Idempotency key already used with a different chat payload.",
                        )
                    if idem.status == "in_progress":
                        raise ApiError(
                            status_code=status.HTTP_409_CONFLICT,
                            code="CLIENT_REQUEST_IN_PROGRESS",
                            detail="A response for this client_request_id is already in progress.",
                        )
                    if idem.status == "replay" and idem.record is not None:
                        body = dict(idem.record.get("response_body") or {})
                        raw_conv = body.get("conversation_id")
                        if not raw_conv:
                            raise ApiError(
                                status_code=status.HTTP_409_CONFLICT,
                                code="CLIENT_REQUEST_IN_PROGRESS",
                                detail="A response for this client_request_id is already in progress.",
                            )
                        replay_conv_id = uuid.UUID(str(raw_conv))
                        if body.get("client_request_id"):
                            replay_client_req_id = str(body["client_request_id"])
                    else:
                        created_conv = await conv_repo.create_conversation(
                            workspace_id=auth.workspace_id,
                            user_id=auth.user_id,
                            title=query[:80],
                            now=now,
                            conn=conn,
                        )
                        conv_id = created_conv["id"]
                        assert conv_id is not None
                        assistant_req_id = f"{replay_client_req_id}:assistant"
                        try:
                            await conv_repo.append_message(
                                conversation_id=conv_id,
                                workspace_id=auth.workspace_id,
                                user_id=auth.user_id,
                                role="user",
                                content=query,
                                status="completed",
                                client_request_id=replay_client_req_id,
                                now=now,
                                conn=conn,
                            )
                            assistant_row = await conv_repo.append_message(
                                conversation_id=conv_id,
                                workspace_id=auth.workspace_id,
                                user_id=auth.user_id,
                                role="assistant",
                                content="",
                                status="streaming",
                                client_request_id=assistant_req_id,
                                now=now + timedelta(microseconds=1),
                                conn=conn,
                            )
                            assistant_msg_id = assistant_row["id"]
                        except asyncpg.UniqueViolationError as exc:
                            raise ApiError(
                                status_code=status.HTTP_409_CONFLICT,
                                code="CLIENT_REQUEST_IN_PROGRESS",
                                detail="Duplicate client_request_id is already being processed.",
                            ) from exc

                        await idempotency_repo.store_response(
                            user_id=auth.user_id,
                            workspace_id=auth.workspace_id,
                            scope="chat_start",
                            idempotency_key=chat_start_key,
                            response_status=status.HTTP_200_OK,
                            response_body={
                                "conversation_id": str(conv_id),
                                "chat_id": conv_id.hex,
                                "client_request_id": replay_client_req_id,
                            },
                            conn=conn,
                        )
                        created_new = True

                if replay_conv_id is not None:
                    existing_conv = await conv_repo.get_conversation(
                        conversation_id=replay_conv_id,
                        workspace_id=auth.workspace_id,
                        user_id=auth.user_id,
                        conn=conn,
                    )
                    if existing_conv is None:
                        raise ApiError(
                            status_code=status.HTTP_404_NOT_FOUND,
                            code="CONVERSATION_NOT_FOUND",
                            detail="Conversation not found.",
                        )
                    prior_assistant = (
                        await conv_repo.get_message_by_client_request_id(
                            conversation_id=replay_conv_id,
                            client_request_id=f"{replay_client_req_id}:assistant",
                            conn=conn,
                        )
                    )
                    if prior_assistant is None or prior_assistant["status"] in {
                        "pending",
                        "streaming",
                    }:
                        raise ApiError(
                            status_code=status.HTTP_409_CONFLICT,
                            code="CLIENT_REQUEST_IN_PROGRESS",
                            detail="A response for this client_request_id is already in progress.",
                        )
                    sanitized_prior = (
                        await _sanitize_message_citations(
                            [prior_assistant],
                            workspace_id=auth.workspace_id,
                            user_id=auth.user_id,
                            conn=conn,
                        )
                    )[0]
                    return conv_id, None, [], StreamingResponse(
                        _replay_existing_response_sse(
                            conversation_id=replay_conv_id,
                            assistant_msg=sanitized_prior,
                            request_id=request_id,
                        ),
                        media_type="text/event-stream",
                        headers={
                            "Cache-Control": "no-cache",
                            "Connection": "keep-alive",
                            "X-Accel-Buffering": "no",
                        },
                    )
                if created_new:
                    await cache.invalidate_conversations(auth.workspace_id, auth.user_id)
            else:
                if conv_id is not None:
                    existing_conv = await conv_repo.get_conversation(
                        conversation_id=conv_id,
                        workspace_id=auth.workspace_id,
                        user_id=auth.user_id,
                        conn=conn,
                    )
                    if existing_conv is None:
                        raise ApiError(
                            status_code=status.HTTP_404_NOT_FOUND,
                            code="CONVERSATION_NOT_FOUND",
                            detail="Conversation not found.",
                        )
                    for msg in existing_conv.get("messages") or []:
                        if msg.get("role") in {"user", "assistant"} and msg.get("status") in {
                            "completed",
                            "no_answer",
                        }:
                            turn: dict[str, Any] = {
                                "role": str(msg["role"]),
                                "content": str(msg.get("content") or ""),
                            }
                            msg_meta = msg.get("retrieval_metadata")
                            if (
                                turn["role"] == "assistant"
                                and isinstance(msg_meta, Mapping)
                                and str(msg_meta.get("interaction_kind") or "")
                                .strip()
                                .lower()
                                == "clarification"
                            ):
                                turn["retrieval_metadata"] = dict(msg_meta)
                            history.append(turn)
                    history = history[-10:]
                else:
                    created_conv = await conv_repo.create_conversation(
                        workspace_id=auth.workspace_id,
                        user_id=auth.user_id,
                        title=query[:80],
                        conn=conn,
                    )
                    conv_id = created_conv["id"]
                    await cache.invalidate_conversations(auth.workspace_id, auth.user_id)

                assert conv_id is not None
                assistant_req_id = (
                    f"{effective_client_req_id}:assistant"
                    if effective_client_req_id
                    else None
                )

                if effective_client_req_id is not None:
                    prior_user = await conv_repo.get_message_by_client_request_id(
                        conversation_id=conv_id,
                        client_request_id=effective_client_req_id,
                        conn=conn,
                    )
                    if prior_user is not None:
                        prior_assistant = (
                            await conv_repo.get_message_by_client_request_id(
                                conversation_id=conv_id,
                                client_request_id=assistant_req_id or "",
                                conn=conn,
                            )
                        )
                        if prior_assistant is None or prior_assistant["status"] in {
                            "pending",
                            "streaming",
                        }:
                            raise ApiError(
                                status_code=status.HTTP_409_CONFLICT,
                                code="CLIENT_REQUEST_IN_PROGRESS",
                                detail="A response for this client_request_id is already in progress.",
                            )
                        sanitized_prior = (
                            await _sanitize_message_citations(
                                [prior_assistant],
                                workspace_id=auth.workspace_id,
                                user_id=auth.user_id,
                                conn=conn,
                            )
                        )[0]
                        return conv_id, None, [], StreamingResponse(
                            _replay_existing_response_sse(
                                conversation_id=conv_id,
                                assistant_msg=sanitized_prior,
                                request_id=request_id,
                            ),
                            media_type="text/event-stream",
                            headers={
                                "Cache-Control": "no-cache",
                                "Connection": "keep-alive",
                                "X-Accel-Buffering": "no",
                            },
                        )

                now = datetime.now(UTC)
                try:
                    async with conn.transaction():
                        await conv_repo.append_message(
                            conversation_id=conv_id,
                            workspace_id=auth.workspace_id,
                            user_id=auth.user_id,
                            role="user",
                            content=query,
                            status="completed",
                            client_request_id=effective_client_req_id,
                            now=now,
                            conn=conn,
                        )
                        assistant_row = await conv_repo.append_message(
                            conversation_id=conv_id,
                            workspace_id=auth.workspace_id,
                            user_id=auth.user_id,
                            role="assistant",
                            content="",
                            status="streaming",
                            client_request_id=assistant_req_id,
                            now=now + timedelta(microseconds=1),
                            conn=conn,
                        )
                        assistant_msg_id = assistant_row["id"]
                except asyncpg.UniqueViolationError as exc:
                    raise ApiError(
                        status_code=status.HTTP_409_CONFLICT,
                        code="CLIENT_REQUEST_IN_PROGRESS",
                        detail="Duplicate client_request_id is already being processed.",
                    ) from exc
    else:
        for turn_dto in payload.history:
            cleaned_content = (turn_dto.content or "").strip()
            if not cleaned_content:
                continue
            turn: dict[str, Any] = {
                "role": turn_dto.role,
                "content": cleaned_content,
            }
            if turn_dto.role == "assistant":
                sanitized_meta = _sanitize_clarification_history_metadata(
                    turn_dto.retrieval_metadata
                )
                if sanitized_meta is not None:
                    turn["retrieval_metadata"] = sanitized_meta
            history.append(turn)
        history = history[-10:]

    return conv_id, assistant_msg_id, history, None
