"""Idempotent SSE replay for already-persisted chat turns."""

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

from app.chat.telemetry import (
    _MODEL_BY_PROFILE,
    _build_done_payload,
    _clean_short_telemetry_str,
    _extract_non_empty_disclaimer,
    _format_sse,
    _normalize_clarification_payload,
    _sanitize_public_error_message,
    _sanitize_save_proposal_payload,
)


async def _replay_existing_response_sse(
    *,
    conversation_id: uuid.UUID,
    assistant_msg: dict[str, Any],
    request_id: str | None = None,
) -> AsyncIterator[str]:
    yield _format_sse(
        "conversation",
        {
            "conversation_id": str(conversation_id),
            "chat_id": conversation_id.hex,
            "request_id": request_id,
        },
    )

    msg_status = str(assistant_msg.get("status") or "completed")
    content = str(assistant_msg.get("content") or "")
    citations = list(assistant_msg.get("citations") or [])
    retrieval_meta = assistant_msg.get("retrieval_metadata")
    meta_mapping = retrieval_meta if isinstance(retrieval_meta, Mapping) else {}
    if (
        meta_mapping.get("outside_notes") is True
        or str(meta_mapping.get("knowledge_status") or "").strip() == "general_fallback"
    ):
        citations = []
    interaction_kind = str(meta_mapping.get("interaction_kind") or "").strip().lower()
    is_clarification = interaction_kind == "clarification"
    is_save_proposal = interaction_kind == "save_proposal"
    replay_error_code: str | None = None

    intent_val = _clean_short_telemetry_str(meta_mapping.get("intent"), max_len=64)
    response_mode_val = _clean_short_telemetry_str(
        meta_mapping.get("response_mode"), max_len=64
    )
    model_profile_val = (
        str(meta_mapping.get("model_profile") or "everyday").strip().lower()
    )
    if model_profile_val not in _MODEL_BY_PROFILE:
        model_profile_val = "everyday"
    effort_val = str(meta_mapping.get("effort") or "low").strip().lower()
    if effort_val not in {"low", "medium", "high"}:
        effort_val = "low"
    if "effective_model" in meta_mapping and meta_mapping.get("effective_model") is None:
        effective_model_val: str | None = None
    else:
        effective_model_val = (
            _clean_short_telemetry_str(meta_mapping.get("effective_model"), max_len=160)
            or _MODEL_BY_PROFILE[model_profile_val]
        )

    if intent_val is not None or response_mode_val is not None:
        show_progress_val = bool(
            meta_mapping.get(
                "show_progress",
                response_mode_val in {"general", "grounded", "ingest"},
            )
        )
        yield _format_sse(
            "intent",
            {
                "intent": intent_val,
                "response_mode": response_mode_val,
                "show_progress": show_progress_val,
            },
        )

    if msg_status == "no_answer":
        yield _format_sse(
            "no_answer",
            {"message": content or "Nothing found in your saved knowledge."},
        )
        finish_reason = "no_answer"
    elif msg_status == "failed":
        replay_error_code = str(meta_mapping.get("error_code") or "AI_SERVICE_ERROR")
        raw_retryable = meta_mapping.get("retryable")
        retryable = True if raw_retryable is None else bool(raw_retryable)
        error_payload: dict[str, Any] = {
            "code": replay_error_code,
            "message": _sanitize_public_error_message(replay_error_code, content),
            "retryable": retryable,
        }
        stale_reasons = meta_mapping.get("stale_reasons")
        if isinstance(stale_reasons, list) and stale_reasons:
            error_payload["stale_reasons"] = list(stale_reasons)
        yield _format_sse("error", error_payload)
        finish_reason = "error"
    elif msg_status == "stopped":
        if content:
            yield _format_sse("token", {"token": content})
        for cit in citations:
            yield _format_sse("citation", cit)
        finish_reason = "stopped"
    elif is_clarification:
        clar_meta = meta_mapping.get("clarification")
        if isinstance(clar_meta, Mapping):
            clar_payload = _normalize_clarification_payload(
                clar_meta,
                fallback_request_id=str(assistant_msg["id"]),
                fallback_question=content,
            )
        else:
            clar_payload = {
                "request_id": str(assistant_msg["id"]),
                "question": content,
            }
        yield _format_sse("clarification", clar_payload)
        finish_reason = "clarification"
    elif is_save_proposal:
        save_meta = meta_mapping.get("save_proposal")
        if isinstance(save_meta, Mapping):
            save_payload = _sanitize_save_proposal_payload(
                save_meta,
                fallback_request_id=str(assistant_msg["id"]),
            )
        else:
            save_payload = {
                "request_id": str(assistant_msg["id"]),
                "text": content,
            }
        if content and content != save_payload["text"]:
            yield _format_sse("token", {"token": content})
        yield _format_sse("save_proposal", save_payload)
        finish_reason = str(meta_mapping.get("finish_reason") or "stop")
    else:
        if content:
            yield _format_sse("token", {"token": content})
        for cit in citations:
            yield _format_sse("citation", cit)
        finish_reason = "stop" if msg_status == "completed" else msg_status

    done_payload: dict[str, Any] = {
        "conversation_id": str(conversation_id),
        "chat_id": conversation_id.hex,
        "message_id": str(assistant_msg["id"]),
        "request_id": request_id,
        "finish_reason": finish_reason,
        "model_profile": model_profile_val,
        "effort": effort_val,
        "effective_model": effective_model_val,
        "intent": intent_val,
        "response_mode": response_mode_val,
        "replayed": True,
    }
    if isinstance(meta_mapping.get("knowledge_status"), str):
        done_payload["knowledge_status"] = str(meta_mapping["knowledge_status"])
    if isinstance(meta_mapping.get("outside_notes"), bool):
        done_payload["outside_notes"] = bool(meta_mapping["outside_notes"])
    if msg_status == "failed" and replay_error_code is not None:
        done_payload["error_code"] = replay_error_code
    if not is_clarification and meta_mapping:
        done_payload["retrieval_metadata"] = dict(meta_mapping)
        delivery_status = meta_mapping.get("delivery_status")
        if isinstance(delivery_status, str) and delivery_status.strip():
            done_payload["delivery_status"] = delivery_status.strip()
        snapshot_disclaimer = _extract_non_empty_disclaimer(
            meta_mapping.get("snapshot_disclaimer")
        )
        if snapshot_disclaimer is not None:
            done_payload["snapshot_disclaimer"] = snapshot_disclaimer

    yield _format_sse("done", done_payload)
