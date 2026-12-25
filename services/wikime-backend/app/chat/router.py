"""FastAPI SSE chat proxy and conversation history endpoints."""

from __future__ import annotations

import asyncio
import json
import logging
import math
import uuid
from collections.abc import AsyncIterator, Mapping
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
from app.auth.deps import ApiError, AuthContextDep, KnowledgeAuthDep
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
from app.knowledge.schemas import IngestDraftDTO
from app.knowledge.service import _draft_to_dto
from app.knowledge.storage import (
    ALLOWED_EXTENSIONS,
    ALLOWED_FILENAMES,
    STREAM_CHUNK_BYTES,
    get_mime_hints,
    sanitize_filename,
)

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/api/v1", tags=["chat"])

DbConnDep = Annotated[asyncpg.Connection, Depends(get_conn)]
AiClientDep = Annotated[AiClientProtocol, Depends(get_ai_client)]
SettingsDep = Annotated[Settings, Depends(get_settings)]


def _format_sse(event: str, data: dict[str, Any]) -> str:
    return f"event: {event}\ndata: {json.dumps(data, separators=(',', ':'))}\n\n"


_ALLOWED_USAGE_STAGES = frozenset(
    {
        "planner",
        "contextualizer",
        "assessor",
        "corrective_retrieval",
        "composer",
        "verifier",
        "repair",
        "answer",
    }
)
_ALLOWED_USAGE_SOURCES = frozenset({"provider", "estimated", "mixed"})
_ALLOWED_DIAGNOSTIC_FIELDS = frozenset(
    {
        "stage_durations_ms",
        "model_versions",
        "prompt_versions",
        "candidate_counts",
        "coverage",
        "build_ids",
        "repair_counts",
        "error_code",
        "request_id",
        "workspace_id",
        "user_id",
        "pipeline_version",
    }
)
_ALLOWED_COVERAGE_FIELDS = frozenset(
    {"covered_subquestions", "total_subquestions", "outcome"}
)
_SENSITIVE_TELEMETRY_KEYS = frozenset(
    {
        "text",
        "prompt",
        "prompts",
        "message",
        "messages",
        "draft",
        "prose",
        "raw_text",
        "extracted_text",
        "excerpt",
        "snippet",
        "query",
        "queries",
        "question",
        "questions",
        "reasoning",
        "thought",
        "thoughts",
        "chunk_text",
        "exact_text",
        "content",
        "note",
        "notes",
        "body",
        "answer",
        "secret",
        "token",
        "api_key",
        "password",
        "authorization",
    }
)


def _is_sensitive_telemetry_key(key: str) -> bool:
    normalized = key.strip().lower()
    if normalized in _SENSITIVE_TELEMETRY_KEYS:
        return True
    parts = [part for part in normalized.replace("-", "_").split("_") if part]
    return any(part in _SENSITIVE_TELEMETRY_KEYS for part in parts)


def _clean_short_telemetry_str(value: Any, *, max_len: int = 160) -> str | None:
    if value is None or isinstance(value, (dict, list, tuple, set)):
        return None
    cleaned = " ".join(str(value).split()).strip()
    if not cleaned:
        return None
    return cleaned[:max_len]


def _coerce_nonneg_int(value: Any, *, default: int = 0) -> int:
    if value is None or isinstance(value, bool):
        return default
    try:
        return max(0, int(value))
    except (TypeError, ValueError):
        return default


def _extract_usage_dict(raw: Any) -> dict[str, int] | None:
    if not isinstance(raw, dict):
        return None
    prompt = raw.get("prompt_tokens")
    completion = raw.get("completion_tokens")
    total = raw.get("total_tokens")
    if prompt is None and completion is None and total is None:
        return None
    prompt_tokens = max(0, int(prompt or 0))
    completion_tokens = max(0, int(completion or 0))
    total_tokens = (
        max(0, int(total)) if total is not None else prompt_tokens + completion_tokens
    )
    if total_tokens == 0 and (prompt_tokens + completion_tokens) > 0:
        total_tokens = prompt_tokens + completion_tokens
    return {
        "prompt_tokens": prompt_tokens,
        "completion_tokens": completion_tokens,
        "total_tokens": total_tokens,
    }


def _sanitize_usage_by_stage(raw: Any) -> dict[str, dict[str, Any]] | None:
    if not isinstance(raw, Mapping):
        return None
    cleaned: dict[str, dict[str, Any]] = {}
    for stage_key, stage_val in raw.items():
        stage_name = str(stage_key).strip().lower()
        if stage_name not in _ALLOWED_USAGE_STAGES or not isinstance(stage_val, Mapping):
            continue
        entry: dict[str, Any] = {
            "prompt_tokens": _coerce_nonneg_int(stage_val.get("prompt_tokens")),
            "completion_tokens": _coerce_nonneg_int(stage_val.get("completion_tokens")),
            "total_tokens": _coerce_nonneg_int(stage_val.get("total_tokens")),
            "call_count": _coerce_nonneg_int(
                stage_val.get("call_count", stage_val.get("request_count"))
            ),
            "request_count": _coerce_nonneg_int(
                stage_val.get("request_count", stage_val.get("call_count"))
            ),
            "retry_or_repair_count": _coerce_nonneg_int(
                stage_val.get("retry_or_repair_count")
            ),
        }
        for opt_int_key in ("provider_total_tokens", "estimated_total_tokens"):
            if opt_int_key in stage_val:
                entry[opt_int_key] = _coerce_nonneg_int(stage_val.get(opt_int_key))
        raw_src = stage_val.get("usage_source")
        if isinstance(raw_src, str) and raw_src.strip().lower() in _ALLOWED_USAGE_SOURCES:
            entry["usage_source"] = raw_src.strip().lower()
        raw_models = stage_val.get("models")
        if isinstance(raw_models, list):
            models = [
                cleaned_model
                for m in raw_models[:8]
                if (cleaned_model := _clean_short_telemetry_str(m, max_len=160)) is not None
            ]
            if models:
                entry["models"] = models
        cleaned[stage_name] = entry
    return cleaned or None


def _parse_captured_usage(raw: Any) -> dict[str, Any] | None:
    base = _extract_usage_dict(raw)
    if base is None or not isinstance(raw, Mapping):
        return None
    raw_req = raw.get("request_count")
    if raw_req is None:
        raw_req = raw.get("call_count")
    request_count = max(1, _coerce_nonneg_int(raw_req, default=1))
    parsed: dict[str, Any] = {
        **base,
        "request_count": request_count,
    }
    raw_source = raw.get("usage_source")
    if (
        isinstance(raw_source, str)
        and raw_source.strip().lower() in _ALLOWED_USAGE_SOURCES
    ):
        parsed["usage_source"] = raw_source.strip().lower()
    by_stage = _sanitize_usage_by_stage(raw.get("by_stage"))
    if by_stage is not None:
        parsed["by_stage"] = by_stage
    return parsed


def _sanitize_v2_diagnostics(raw: Any) -> dict[str, Any] | None:
    if not isinstance(raw, Mapping):
        return None
    sanitized: dict[str, Any] = {}
    for raw_key, raw_val in raw.items():
        key = str(raw_key).strip()
        if key not in _ALLOWED_DIAGNOSTIC_FIELDS:
            continue
        if key == "stage_durations_ms" and isinstance(raw_val, Mapping):
            durations: dict[str, float] = {}
            for k, v in raw_val.items():
                sk = _clean_short_telemetry_str(k, max_len=80)
                if not sk or _is_sensitive_telemetry_key(sk) or isinstance(v, bool):
                    continue
                try:
                    num = float(v)
                except (TypeError, ValueError):
                    continue
                if math.isfinite(num) and num >= 0.0:
                    durations[sk] = round(num, 3)
            sanitized[key] = durations
        elif key in {"model_versions", "prompt_versions"} and isinstance(raw_val, Mapping):
            str_map: dict[str, str] = {}
            for k, v in raw_val.items():
                sk = _clean_short_telemetry_str(k, max_len=80)
                sv = _clean_short_telemetry_str(v, max_len=160)
                if sk and sv and not _is_sensitive_telemetry_key(sk):
                    str_map[sk] = sv
            sanitized[key] = str_map
        elif key in {"candidate_counts", "repair_counts"} and isinstance(raw_val, Mapping):
            int_map: dict[str, int] = {}
            for k, v in raw_val.items():
                sk = _clean_short_telemetry_str(k, max_len=80)
                if sk and not _is_sensitive_telemetry_key(sk) and not isinstance(v, bool):
                    int_map[sk] = _coerce_nonneg_int(v)
            sanitized[key] = int_map
        elif key == "coverage" and isinstance(raw_val, Mapping):
            cov: dict[str, Any] = {}
            for k, v in raw_val.items():
                ck = str(k).strip()
                if ck not in _ALLOWED_COVERAGE_FIELDS or _is_sensitive_telemetry_key(ck):
                    continue
                if ck in {"covered_subquestions", "total_subquestions"} and not isinstance(v, bool):
                    cov[ck] = _coerce_nonneg_int(v)
                elif ck == "outcome":
                    ov = _clean_short_telemetry_str(v, max_len=80)
                    if ov is not None:
                        cov[ck] = ov
            sanitized[key] = cov
        elif key == "build_ids" and isinstance(raw_val, list):
            bids: list[str] = []
            for item in raw_val:
                bid = _clean_short_telemetry_str(item, max_len=128)
                if bid is not None and bid not in bids:
                    bids.append(bid)
            sanitized[key] = bids
        elif key in {"error_code", "request_id", "workspace_id", "user_id", "pipeline_version"}:
            scalar = _clean_short_telemetry_str(raw_val, max_len=128)
            if scalar is not None:
                sanitized[key] = scalar
    return sanitized or None


def _row_to_conversation_dto(row: dict[str, Any]) -> ConversationDTO:
    ts = row.get("last_message_at") or row["updated_at"] or row["created_at"]
    return ConversationDTO(
        id=row["id"],
        chat_id=row["id"].hex,
        title=str(row.get("title") or "New Chat"),
        last_message_at=row.get("last_message_at"),
        created_at=row["created_at"],
        updated_at=row["updated_at"],
        timestamp=ts,
    )


def _row_to_message_dto(row: dict[str, Any]) -> ChatMessageDTO:
    return ChatMessageDTO(
        id=row["id"],
        role=str(row["role"]),
        content=str(row.get("content") or ""),
        status=str(row.get("status") or "completed"),
        timestamp=row["created_at"],
        created_at=row["created_at"],
        client_request_id=(
            str(row["client_request_id"])
            if row.get("client_request_id") is not None
            else None
        ),
        citations=list(row.get("citations") or []),
        retrieval_metadata=dict(row.get("retrieval_metadata") or {}),
    )


def _parse_optional_uuid(raw: Any) -> uuid.UUID | None:
    if raw is None or isinstance(raw, bool):
        return None
    if isinstance(raw, uuid.UUID):
        return raw
    try:
        return uuid.UUID(str(raw).strip())
    except (TypeError, ValueError, AttributeError):
        return None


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


def _normalize_clarification_options(raw_options: Any) -> list[str] | None:
    if not isinstance(raw_options, list):
        return None
    options = [
        str(opt).strip()
        for opt in raw_options
        if isinstance(opt, str) and opt.strip()
    ][:4]
    return options or None


def _normalize_clarification_payload(
    raw_data: Mapping[str, Any],
    *,
    fallback_request_id: str,
    fallback_question: str = "",
) -> dict[str, Any]:
    raw_req_id = raw_data.get("request_id")
    clar_req_id = (
        raw_req_id.strip()
        if isinstance(raw_req_id, str)
        else str(raw_req_id or "").strip()
    ) or fallback_request_id
    question = str(raw_data.get("question") or "").strip() or fallback_question
    clar_payload: dict[str, Any] = {
        "request_id": clar_req_id,
        "question": question,
    }
    options = _normalize_clarification_options(raw_data.get("options"))
    if options:
        clar_payload["options"] = options
    return clar_payload


def _sanitize_clarification_history_metadata(
    raw_meta: Mapping[str, Any] | None,
) -> dict[str, Any] | None:
    if not isinstance(raw_meta, Mapping):
        return None
    interaction_kind = raw_meta.get("interaction_kind")
    if (
        not isinstance(interaction_kind, str)
        or interaction_kind.strip().lower() != "clarification"
    ):
        return None
    sanitized: dict[str, Any] = {"interaction_kind": "clarification"}
    raw_clar = raw_meta.get("clarification")
    if isinstance(raw_clar, Mapping):
        clar_entry: dict[str, Any] = {}
        raw_req_id = raw_clar.get("request_id")
        if isinstance(raw_req_id, str) and raw_req_id.strip():
            clar_entry["request_id"] = raw_req_id.strip()[:128]
        raw_question = raw_clar.get("question")
        if isinstance(raw_question, str) and raw_question.strip():
            clar_entry["question"] = raw_question.strip()
        options = _normalize_clarification_options(raw_clar.get("options"))
        if options:
            clar_entry["options"] = options
        if clar_entry:
            sanitized["clarification"] = clar_entry
    top_options = _normalize_clarification_options(raw_meta.get("options"))
    if top_options:
        sanitized["options"] = top_options
    return sanitized


_UNSET_EFFECTIVE_MODEL: Any = object()


def _build_done_payload(
    *,
    conversation_id: uuid.UUID | None,
    message_id: uuid.UUID | None,
    finish_reason: str,
    model_profile: str = "everyday",
    effort: str = "low",
    effective_model: str | None = _UNSET_EFFECTIVE_MODEL,
    intent: str | None = None,
    response_mode: str | None = None,
    knowledge_status: str | None = None,
    outside_notes: bool | None = None,
    request_id: str | None = None,
    error_code: str | None = None,
    snapshot_disclaimer: str | None = None,
) -> dict[str, Any]:
    resolved_effective_model = (
        _MODEL_BY_PROFILE.get(model_profile, _MODEL_BY_PROFILE["everyday"])
        if effective_model is _UNSET_EFFECTIVE_MODEL
        else effective_model
    )
    payload: dict[str, Any] = {
        "conversation_id": str(conversation_id) if conversation_id else None,
        "chat_id": conversation_id.hex if conversation_id else None,
        "message_id": str(message_id) if message_id else None,
        "request_id": request_id,
        "finish_reason": finish_reason,
        "model_profile": model_profile,
        "effort": effort,
        "effective_model": resolved_effective_model,
        "intent": intent,
        "response_mode": response_mode,
    }
    if knowledge_status is not None:
        payload["knowledge_status"] = knowledge_status
    if outside_notes is not None:
        payload["outside_notes"] = bool(outside_notes)
    if error_code is not None:
        payload["error_code"] = error_code
    if snapshot_disclaimer:
        payload["snapshot_disclaimer"] = snapshot_disclaimer
    return payload


_MODEL_BY_PROFILE: dict[str, str] = {
    "everyday": "nvidia/nemotron-3.5-lightning-30b-a3b",
    "reasoning": "nvidia/nemotron-3.5-super-vl-120b-a12b",
}

_INTERNAL_DIAGNOSTIC_MARKERS: tuple[str, ...] = (
    "traceback (most recent call last)",
    'file "/',
    "httpx.",
    "asyncpg.",
    "http://wikime-ai",
    "https://wikime-ai",
    "127.0.0.1",
    "[errno ",
    "stack trace",
)

_ALLOWLISTED_ERROR_BY_CODE: dict[str, str] = {
    "RATE_LIMITED": "Too many requests right now. Please wait a moment and try again.",
    "AI_RATE_LIMITED": "Too many requests right now. Please wait a moment and try again.",
    "AI_SERVICE_TIMEOUT": "The AI service timed out. Please try again.",
    "AI_STREAM_TIMEOUT": "The AI response timed out. Please try again.",
    "AI_SERVICE_UNAVAILABLE": "The AI service is temporarily unavailable. Please try again.",
    "AI_STREAM_ERROR": "Unable to complete the response stream. Please try again.",
    "AI_SERVICE_ERROR": "AI service failed while generating an answer.",
    "PROVIDER_UNAVAILABLE": "Model provider is temporarily unavailable. Please try again.",
    "RETRIEVAL_FAILED": "Unable to retrieve saved knowledge right now. Please try again.",
    "VERIFICATION_FAILED": "Unable to verify a grounded answer from your saved knowledge.",
    "KNOWLEDGE_CHANGED": "Your saved knowledge changed while generating this answer. Please retry.",
    "CHAT_STREAM_ERROR": "Unexpected error while streaming chat response.",
}


def _contains_internal_leak(text: str) -> bool:
    lowered = text.lower()
    return any(marker in lowered for marker in _INTERNAL_DIAGNOSTIC_MARKERS)


def _sanitize_public_status_payload(raw_data: Mapping[str, Any]) -> dict[str, Any]:
    cleaned: dict[str, Any] = {}
    if "stage" in raw_data:
        stage = _clean_short_telemetry_str(raw_data.get("stage"), max_len=64)
        if stage is not None:
            cleaned["stage"] = stage
    if "step" in raw_data:
        step = _clean_short_telemetry_str(raw_data.get("step"), max_len=64)
        if step is not None:
            cleaned["step"] = step
    if "show_progress" in raw_data:
        cleaned["show_progress"] = bool(raw_data.get("show_progress"))
    raw_msg = raw_data.get("message")
    if raw_msg is not None:
        msg_str = " ".join(str(raw_msg).split()).strip()
        if msg_str and not _contains_internal_leak(msg_str):
            cleaned["message"] = msg_str[:200]
        else:
            cleaned["message"] = "Working on your request..."
    return cleaned


def _sanitize_public_error_message(code: str, raw_message: Any) -> str:
    fallback = _ALLOWLISTED_ERROR_BY_CODE.get(
        code, "Unable to complete this request right now. Please try again."
    )
    if raw_message is None:
        return fallback
    text = str(raw_message).strip()
    if not text or "\n" in text or len(text) > 280 or _contains_internal_leak(text):
        return fallback
    return " ".join(text.split())


def _sanitize_save_proposal_payload(
    raw_data: Mapping[str, Any],
    *,
    fallback_request_id: str,
) -> dict[str, str]:
    raw_req_id = raw_data.get("request_id")
    req_id = (
        raw_req_id.strip()
        if isinstance(raw_req_id, str)
        else str(raw_req_id or "").strip()
    ) or fallback_request_id
    text = str(raw_data.get("text") or "").strip()
    return {"request_id": req_id[:128], "text": text}


def _extract_non_empty_disclaimer(raw_value: Any) -> str | None:
    if not isinstance(raw_value, str):
        return None
    cleaned = raw_value.strip()
    return cleaned or None


_VERIFIED_DELIVERY_METADATA_KEYS = (
    "pipeline_version",
    "snapshot_checked_at",
    "snapshot_disclaimer",
    "verification_status",
    "approved_answer",
    "claim_evidence_map",
    "outcome",
    "prompt_versions",
    "knowledge_status",
    "outside_notes",
    "outside_notes_label",
    "can_offer_general_fallback",
    "missing_information",
    "route_counts",
    "degraded",
    "degraded_reason",
    "effective_answer_model",
    "query_model",
    "verify_model",
    "generation_id",
    "route_version",
    "collection_name",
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


@router.get(
    "/chat/capabilities",
    response_model=ChatCapabilitiesResponse,
    summary="Get authenticated chat model profiles, efforts, and upload limits",
)
async def get_chat_capabilities(
    auth: AuthContextDep,
    cfg: SettingsDep,
):
    del auth
    return ChatCapabilitiesResponse(
        default_model_profile="everyday",
        default_effort="low",
        model_profiles={
            "everyday": ModelProfileCapabilityDTO(
                id="everyday",
                label="Nemotron 3.5 Lightning 30B",
                default_effort="low",
                supported_efforts=["low", "medium", "high"],
                enabled=True,
            ),
            "reasoning": ModelProfileCapabilityDTO(
                id="reasoning",
                label="Nemotron 3.5 Super VL 120B",
                default_effort="high",
                supported_efforts=["low", "medium", "high"],
                enabled=True,
            ),
        },
        efforts=["low", "medium", "high"],
        upload=UploadCapabilitiesDTO(
            max_files=cfg.MAX_UPLOAD_FILES,
            max_file_bytes=cfg.MAX_UPLOAD_FILE_BYTES,
            max_total_bytes=cfg.MAX_UPLOAD_TOTAL_BYTES,
            max_extracted_chars=cfg.MAX_SOURCE_CHARS,
            max_pdf_pages=cfg.MAX_PDF_PAGES,
            allowed_extensions=sorted(ALLOWED_EXTENSIONS),
            allowed_filenames=list(ALLOWED_FILENAMES),
            mime_hints=get_mime_hints(),
        ),
    )


@router.post(
    "/chat",
    summary="Stream grounded RAG chat response over SSE",
)
async def stream_chat(
    payload: ChatRequest,
    request: Request,
    auth: KnowledgeAuthDep,
    ai_client: AiClientDep,
    cache: CacheDep,
):
    query = (payload.query or "").strip()
    if not query:
        raise ApiError(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            code="EMPTY_QUERY",
            detail="Query must not be empty.",
        )

    request_id = (
        (request.headers.get("x-request-id") or "").strip()
        or (payload.client_request_id or "").strip()
        or (request.headers.get("idempotency-key") or "").strip()
        or str(uuid.uuid4())
    )[:128]
    resolved_effort: str = (
        payload.effort
        if payload.effort is not None
        else ("high" if payload.think_mode else "low")
    )
    default_effective_model = _MODEL_BY_PROFILE[payload.model_profile]

    conv_repo = ConversationRepository()
    usage_repo = TokenUsageRepository()
    idempotency_repo = IdempotencyRepository()
    pool = get_db_pool()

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
                    return StreamingResponse(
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
                        return StreamingResponse(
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

    async def _persist_completion(
        *,
        content: str,
        final_status: str,
        citations: list[dict[str, Any]],
        retrieval_metadata: dict[str, Any],
    ) -> None:
        if payload.temporary or assistant_msg_id is None:
            return
        try:
            async with pool.acquire() as persist_conn:
                await conv_repo.update_message_completion(
                    message_id=assistant_msg_id,
                    content=content,
                    status=final_status,
                    citations=citations,
                    retrieval_metadata=retrieval_metadata,
                    completed_at=datetime.now(UTC),
                    conn=persist_conn,
                )
            await cache.invalidate_conversations(auth.workspace_id, auth.user_id)
        except Exception:
            logger.exception(
                "Failed to persist completion for assistant message %s",
                assistant_msg_id,
            )

    async def _persist_token_usage(
        *,
        usage_date: date,
        prompt_tokens: int,
        completion_tokens: int,
        total_tokens: int,
        request_increment: int = 1,
    ) -> None:
        try:
            async with pool.acquire() as usage_conn:
                await usage_repo.record_daily_usage(
                    user_id=auth.user_id,
                    usage_date=usage_date,
                    prompt_tokens=prompt_tokens,
                    completion_tokens=completion_tokens,
                    total_tokens=total_tokens,
                    request_increment=max(1, int(request_increment)),
                    conn=usage_conn,
                )
            await cache.invalidate_token_usage(auth.user_id)
        except Exception:
            logger.exception(
                "Failed to persist daily token usage for user %s",
                auth.user_id,
            )

    async def _event_stream() -> AsyncIterator[str]:
        tokens: list[str] = []
        citations: list[dict[str, Any]] = []
        retrieval_metadata: dict[str, Any] = {
            "request_id": request_id,
            "model_profile": payload.model_profile,
            "effort": resolved_effort,
            "effective_model": default_effective_model,
            "allow_general_knowledge": bool(payload.allow_general_knowledge),
        }
        captured_usage: dict[str, Any] | None = None
        final_status = "completed"
        finish_reason = "stop"
        no_answer_text = ""
        error_text = ""
        error_code: str | None = None
        clarification_payload: dict[str, Any] | None = None
        clarification_text = ""
        save_proposal_payload: dict[str, str] | None = None
        save_proposal_text = ""
        intent_value: str | None = None
        response_mode_value: str | None = None
        knowledge_status_value: str | None = None
        outside_notes_value: bool | None = None
        show_progress_value: bool | None = None
        effective_model_value: str | None = default_effective_model
        done_emitted = False

        if conv_id is not None:
            yield _format_sse(
                "conversation",
                {
                    "conversation_id": str(conv_id),
                    "chat_id": conv_id.hex,
                    "request_id": request_id,
                },
            )

        import inspect as _inspect

        _stream_kwargs: dict[str, Any] = {
            "workspace_id": str(auth.workspace_id),
            "user_id": str(auth.user_id),
            "conversation_id": str(conv_id) if conv_id else None,
            "query": query,
            "history": history,
            "think_mode": payload.think_mode,
            "model_profile": payload.model_profile,
            "effort": resolved_effort,
            "request_id": request_id,
        }
        try:
            _sig = _inspect.signature(ai_client.stream_rag_chat)
            if "allow_general_knowledge" in _sig.parameters or any(
                p.kind == _inspect.Parameter.VAR_KEYWORD for p in _sig.parameters.values()
            ):
                _stream_kwargs["allow_general_knowledge"] = bool(payload.allow_general_knowledge)
        except (TypeError, ValueError):
            pass

        ai_stream = ai_client.stream_rag_chat(**_stream_kwargs)

        try:
            async for evt in ai_stream:
                if await request.is_disconnected():
                    if not done_emitted and final_status not in {"failed", "no_answer"}:
                        final_status = "stopped"
                        finish_reason = "client_disconnected"
                    break

                evt_name = str(evt.get("event") or "message")
                evt_data = evt.get("data")
                if not isinstance(evt_data, dict):
                    evt_data = {"value": evt_data}

                if final_status == "failed" and evt_name not in {"done", "usage"}:
                    continue

                if evt_name == "intent":
                    intent_value = _clean_short_telemetry_str(
                        evt_data.get("intent"), max_len=64
                    )
                    response_mode_value = _clean_short_telemetry_str(
                        evt_data.get("response_mode"), max_len=64
                    )
                    show_progress_value = bool(evt_data.get("show_progress", False))
                    if evt_data.get("effective_model"):
                        cleaned_eff = _clean_short_telemetry_str(
                            evt_data.get("effective_model"), max_len=160
                        )
                        if cleaned_eff is not None:
                            effective_model_value = cleaned_eff
                    if intent_value is not None:
                        retrieval_metadata["intent"] = intent_value
                    if response_mode_value is not None:
                        retrieval_metadata["response_mode"] = response_mode_value
                    retrieval_metadata["show_progress"] = show_progress_value
                    retrieval_metadata["effective_model"] = effective_model_value
                    yield _format_sse(
                        "intent",
                        {
                            "intent": intent_value,
                            "response_mode": response_mode_value,
                            "show_progress": show_progress_value,
                        },
                    )
                elif evt_name == "status":
                    yield _format_sse("status", _sanitize_public_status_payload(evt_data))
                elif evt_name == "token":
                    token_piece = str(
                        evt_data["token"]
                        if "token" in evt_data
                        else evt_data.get("content", "")
                    )
                    if token_piece:
                        tokens.append(token_piece)
                    yield _format_sse("token", {"token": token_piece})
                elif evt_name == "citation":
                    citations.append(evt_data)
                    yield _format_sse("citation", evt_data)
                elif evt_name == "clarification":
                    fallback_req_id = (
                        (
                            request_id.strip()
                            if isinstance(request_id, str) and request_id.strip()
                            else ""
                        )
                        or (str(assistant_msg_id) if assistant_msg_id else "")
                        or str(uuid.uuid4())
                    )
                    clar_payload = _normalize_clarification_payload(
                        evt_data,
                        fallback_request_id=fallback_req_id,
                    )
                    clarification_payload = clar_payload
                    clarification_text = str(clar_payload["question"])
                    finish_reason = "clarification"
                    final_status = "completed"
                    retrieval_metadata["interaction_kind"] = "clarification"
                    retrieval_metadata["clarification"] = clar_payload
                    yield _format_sse("clarification", clar_payload)
                elif evt_name == "save_proposal":
                    fallback_req_id = (
                        (
                            request_id.strip()
                            if isinstance(request_id, str) and request_id.strip()
                            else ""
                        )
                        or (str(assistant_msg_id) if assistant_msg_id else "")
                        or str(uuid.uuid4())
                    )
                    save_payload = _sanitize_save_proposal_payload(
                        evt_data,
                        fallback_request_id=fallback_req_id,
                    )
                    save_proposal_payload = save_payload
                    save_proposal_text = save_payload["text"]
                    final_status = "completed"
                    retrieval_metadata["interaction_kind"] = "save_proposal"
                    retrieval_metadata["save_proposal"] = save_payload
                    yield _format_sse("save_proposal", save_payload)
                elif evt_name == "no_answer":
                    final_status = "no_answer"
                    finish_reason = "no_answer"
                    no_answer_text = str(
                        evt_data.get("message")
                        or "Nothing found in your saved knowledge."
                    )
                    yield _format_sse("no_answer", {"message": no_answer_text})
                elif evt_name == "error":
                    final_status = "failed"
                    finish_reason = "error"
                    error_code = (
                        _clean_short_telemetry_str(evt_data.get("code"), max_len=64)
                        or "AI_SERVICE_ERROR"
                    )
                    raw_retryable = evt_data.get("retryable")
                    error_retryable = (
                        True if raw_retryable is None else bool(raw_retryable)
                    )
                    error_text = _sanitize_public_error_message(
                        error_code,
                        evt_data.get("message") or evt_data.get("detail"),
                    )
                    raw_stale = evt_data.get("stale_reasons")
                    stale_reasons = (
                        list(raw_stale)
                        if isinstance(raw_stale, list) and raw_stale
                        else None
                    )
                    if isinstance(evt_data.get("retrieval_metadata"), dict):
                        retrieval_metadata.update(evt_data["retrieval_metadata"])
                    if "v2_diagnostics" in retrieval_metadata or "v2_diagnostics" in evt_data:
                        raw_diag = retrieval_metadata.get(
                            "v2_diagnostics", evt_data.get("v2_diagnostics")
                        )
                        sanitized_diag = _sanitize_v2_diagnostics(raw_diag)
                        if sanitized_diag is not None:
                            retrieval_metadata["v2_diagnostics"] = sanitized_diag
                        else:
                            retrieval_metadata.pop("v2_diagnostics", None)
                    retrieval_metadata["error_code"] = error_code
                    retrieval_metadata["retryable"] = error_retryable
                    if stale_reasons is not None:
                        retrieval_metadata["stale_reasons"] = stale_reasons

                    error_payload: dict[str, Any] = {
                        "code": error_code,
                        "message": error_text,
                        "retryable": error_retryable,
                    }
                    if stale_reasons is not None:
                        error_payload["stale_reasons"] = stale_reasons
                    yield _format_sse("error", error_payload)
                elif evt_name == "usage":
                    usage_candidate = (
                        evt_data.get("usage")
                        if isinstance(evt_data.get("usage"), dict)
                        else evt_data
                    )
                    parsed_usage = _parse_captured_usage(usage_candidate)
                    if parsed_usage is not None:
                        captured_usage = parsed_usage
                elif evt_name == "done":
                    incoming_meta = evt_data.get("retrieval_metadata")
                    if isinstance(incoming_meta, dict):
                        merged_meta = dict(incoming_meta)
                        if final_status == "failed":
                            merged_meta.update(retrieval_metadata)
                        retrieval_metadata = merged_meta
                    for verified_key in _VERIFIED_DELIVERY_METADATA_KEYS:
                        if (
                            verified_key not in retrieval_metadata
                            and verified_key in evt_data
                            and evt_data[verified_key] is not None
                        ):
                            retrieval_metadata[verified_key] = evt_data[verified_key]
                    if "v2_diagnostics" in retrieval_metadata or "v2_diagnostics" in evt_data:
                        raw_diag = retrieval_metadata.get(
                            "v2_diagnostics", evt_data.get("v2_diagnostics")
                        )
                        sanitized_diag = _sanitize_v2_diagnostics(raw_diag)
                        if sanitized_diag is not None:
                            retrieval_metadata["v2_diagnostics"] = sanitized_diag
                        else:
                            retrieval_metadata.pop("v2_diagnostics", None)

                    cleaned_disclaimer = _extract_non_empty_disclaimer(
                        retrieval_metadata.get("snapshot_disclaimer")
                    )
                    if cleaned_disclaimer is not None:
                        retrieval_metadata["snapshot_disclaimer"] = cleaned_disclaimer
                    else:
                        retrieval_metadata.pop("snapshot_disclaimer", None)

                    if "effective_model" in evt_data and evt_data.get("effective_model") is None:
                        effective_model_value = None
                    else:
                        done_effective_model = _clean_short_telemetry_str(
                            evt_data.get("effective_answer_model")
                            or retrieval_metadata.get("effective_answer_model")
                            or evt_data.get("effective_model")
                            or retrieval_metadata.get("effective_model"),
                            max_len=160,
                        )
                        if done_effective_model is not None:
                            effective_model_value = done_effective_model
                    if intent_value is None:
                        intent_value = _clean_short_telemetry_str(
                            evt_data.get("intent") or retrieval_metadata.get("intent"),
                            max_len=64,
                        )
                    if response_mode_value is None:
                        response_mode_value = _clean_short_telemetry_str(
                            evt_data.get("response_mode")
                            or retrieval_metadata.get("response_mode"),
                            max_len=64,
                        )

                    retrieval_metadata["request_id"] = request_id
                    retrieval_metadata["model_profile"] = payload.model_profile
                    retrieval_metadata["effort"] = resolved_effort
                    retrieval_metadata["effective_model"] = effective_model_value
                    if intent_value is not None:
                        retrieval_metadata["intent"] = intent_value
                    if response_mode_value is not None:
                        retrieval_metadata["response_mode"] = response_mode_value
                    if show_progress_value is not None:
                        retrieval_metadata["show_progress"] = show_progress_value

                    raw_ks = evt_data.get("knowledge_status") or retrieval_metadata.get(
                        "knowledge_status"
                    )
                    if isinstance(raw_ks, str) and raw_ks.strip():
                        knowledge_status_value = raw_ks.strip()
                        retrieval_metadata["knowledge_status"] = knowledge_status_value
                    raw_outside = evt_data.get("outside_notes")
                    if isinstance(raw_outside, bool):
                        outside_notes_value = raw_outside
                        retrieval_metadata["outside_notes"] = raw_outside
                    if (
                        outside_notes_value is True
                        or retrieval_metadata.get("outside_notes") is True
                        or knowledge_status_value == "general_fallback"
                        or retrieval_metadata.get("knowledge_status") == "general_fallback"
                    ):
                        citations.clear()

                    if clarification_payload is not None:
                        retrieval_metadata["interaction_kind"] = "clarification"
                        retrieval_metadata["clarification"] = clarification_payload
                        finish_reason = "clarification"
                    elif save_proposal_payload is not None:
                        retrieval_metadata["interaction_kind"] = "save_proposal"
                        retrieval_metadata["save_proposal"] = save_proposal_payload
                        if evt_data.get("finish_reason"):
                            finish_reason = str(evt_data["finish_reason"])
                        retrieval_metadata["finish_reason"] = finish_reason
                    elif final_status == "failed":
                        finish_reason = "error"
                    elif evt_data.get("finish_reason"):
                        finish_reason = str(evt_data["finish_reason"])
                    parsed_usage = _parse_captured_usage(evt_data.get("usage"))
                    if parsed_usage is not None:
                        captured_usage = parsed_usage
                    yield _format_sse(
                        "done",
                        _build_done_payload(
                            conversation_id=conv_id,
                            message_id=assistant_msg_id,
                            finish_reason=finish_reason,
                            model_profile=payload.model_profile,
                            effort=resolved_effort,
                            effective_model=effective_model_value,
                            intent=intent_value,
                            response_mode=response_mode_value,
                            knowledge_status=knowledge_status_value,
                            outside_notes=outside_notes_value,
                            request_id=request_id,
                            error_code=error_code,
                            snapshot_disclaimer=(
                                cleaned_disclaimer
                                if clarification_payload is None
                                else None
                            ),
                        ),
                    )
                    done_emitted = True
                    break

            if not done_emitted and final_status != "stopped":
                yield _format_sse(
                    "done",
                    _build_done_payload(
                        conversation_id=conv_id,
                        message_id=assistant_msg_id,
                        finish_reason=finish_reason,
                        model_profile=payload.model_profile,
                        effort=resolved_effort,
                        effective_model=effective_model_value,
                        intent=intent_value,
                        response_mode=response_mode_value,
                        knowledge_status=knowledge_status_value,
                        outside_notes=outside_notes_value,
                        request_id=request_id,
                        error_code=error_code,
                    ),
                )
                done_emitted = True
        except (asyncio.CancelledError, GeneratorExit):
            if not done_emitted and final_status not in {"failed", "no_answer"}:
                final_status = "stopped"
                finish_reason = "client_disconnected"
            raise
        except AiServiceError as exc:
            final_status = "failed"
            finish_reason = "error"
            error_code = exc.code
            error_text = _sanitize_public_error_message(exc.code, exc.detail)
            retrieval_metadata["error_code"] = exc.code
            retrieval_metadata["retryable"] = exc.retryable
            yield _format_sse(
                "error",
                {
                    "code": exc.code,
                    "message": error_text,
                    "retryable": exc.retryable,
                },
            )
            yield _format_sse(
                "done",
                _build_done_payload(
                    conversation_id=conv_id,
                    message_id=assistant_msg_id,
                    finish_reason="error",
                    model_profile=payload.model_profile,
                    effort=resolved_effort,
                    effective_model=effective_model_value,
                    intent=intent_value,
                    response_mode=response_mode_value,
                    error_code=exc.code,
                ),
            )
            done_emitted = True
        except Exception:
            logger.exception("Unexpected chat streaming error")
            final_status = "failed"
            finish_reason = "error"
            error_code = "CHAT_STREAM_ERROR"
            error_text = "Unexpected error while streaming chat response."
            retrieval_metadata["error_code"] = error_code
            retrieval_metadata["retryable"] = True
            yield _format_sse(
                "error",
                {
                    "code": error_code,
                    "message": error_text,
                    "retryable": True,
                },
            )
            yield _format_sse(
                "done",
                _build_done_payload(
                    conversation_id=conv_id,
                    message_id=assistant_msg_id,
                    finish_reason="error",
                    model_profile=payload.model_profile,
                    effort=resolved_effort,
                    effective_model=effective_model_value,
                    intent=intent_value,
                    response_mode=response_mode_value,
                    error_code=error_code,
                ),
            )
            done_emitted = True
        finally:
            if hasattr(ai_stream, "aclose"):
                try:
                    await asyncio.shield(ai_stream.aclose())
                except BaseException:
                    logger.debug("Ignoring stream close error", exc_info=True)

            final_content = "".join(tokens)
            if not final_content:
                if final_status == "no_answer":
                    final_content = (
                        no_answer_text or "Nothing found in your saved knowledge."
                    )
                elif final_status == "failed":
                    final_content = error_text
                elif clarification_payload is not None and final_status != "stopped":
                    final_content = clarification_text
                    citations = []
                    final_status = "completed"
                    retrieval_metadata["interaction_kind"] = "clarification"
                    retrieval_metadata["clarification"] = clarification_payload
                elif save_proposal_payload is not None and final_status != "stopped":
                    final_content = save_proposal_text or "Proposed saving a memory."
                    final_status = "completed"
                    retrieval_metadata["interaction_kind"] = "save_proposal"
                    retrieval_metadata["save_proposal"] = save_proposal_payload

            retrieval_metadata["model_profile"] = payload.model_profile
            retrieval_metadata["effort"] = resolved_effort
            retrieval_metadata["effective_model"] = effective_model_value
            if intent_value is not None:
                retrieval_metadata["intent"] = intent_value
            if response_mode_value is not None:
                retrieval_metadata["response_mode"] = response_mode_value
            if show_progress_value is not None:
                retrieval_metadata["show_progress"] = show_progress_value

            if final_status == "stopped":
                retrieval_metadata["delivery_status"] = "interrupted"
                retrieval_metadata["generation_valid"] = bool(tokens)
            elif final_status == "completed":
                retrieval_metadata["delivery_status"] = "delivered"
                retrieval_metadata["generation_valid"] = True
            else:
                retrieval_metadata["delivery_status"] = (
                    "delivered" if done_emitted else "interrupted"
                )
                retrieval_metadata["generation_valid"] = final_status == "no_answer"

            if captured_usage is not None:
                if "usage_source" in captured_usage:
                    retrieval_metadata.setdefault(
                        "usage_source", captured_usage["usage_source"]
                    )
                if "by_stage" in captured_usage:
                    retrieval_metadata.setdefault("by_stage", captured_usage["by_stage"])

            if (
                outside_notes_value is True
                or retrieval_metadata.get("outside_notes") is True
                or knowledge_status_value == "general_fallback"
                or retrieval_metadata.get("knowledge_status") == "general_fallback"
            ):
                citations = []

            if not payload.temporary and assistant_msg_id is not None:
                await asyncio.shield(
                    _persist_completion(
                        content=final_content,
                        final_status=final_status,
                        citations=citations,
                        retrieval_metadata=retrieval_metadata,
                    )
                )

            completion_text = "".join(tokens)
            if captured_usage is not None:
                prompt_tokens = int(captured_usage["prompt_tokens"])
                completion_tokens = int(captured_usage["completion_tokens"])
                total_tokens = int(captured_usage["total_tokens"])
                request_increment = max(
                    1, int(captured_usage.get("request_count") or 1)
                )
            else:
                prompt_tokens = max(1, len(query) // 4)
                completion_tokens = len(completion_text) // 4
                total_tokens = prompt_tokens + completion_tokens
                request_increment = 1

            await asyncio.shield(
                _persist_token_usage(
                    usage_date=datetime.now(UTC).date(),
                    prompt_tokens=prompt_tokens,
                    completion_tokens=completion_tokens,
                    total_tokens=total_tokens,
                    request_increment=request_increment,
                )
            )

    return StreamingResponse(
        _event_stream(),
        media_type="text/event-stream",
        headers={
            "Cache-Control": "no-cache",
            "Connection": "keep-alive",
            "X-Accel-Buffering": "no",
            "X-Request-Id": request_id,
        },
    )


@router.get(
    "/conversations",
    response_model=ConversationListResponse,
    summary="List conversations",
)
async def list_conversations(
    request: Request,
    auth: KnowledgeAuthDep,
    conn: DbConnDep,
    cfg: SettingsDep,
    cache: CacheDep,
    limit: int = Query(50, ge=1, le=100),
    offset: int = Query(0, ge=0),
):
    cache_key = cache.conversations_key(auth.workspace_id, auth.user_id, limit, offset)
    cached = await cache.get_json(cache_key)
    if isinstance(cached, dict):
        return build_cached_json_response(request, cached)

    repo = ConversationRepository()
    rows = await repo.list_conversations(
        workspace_id=auth.workspace_id,
        user_id=auth.user_id,
        limit=limit,
        offset=offset,
        conn=conn,
    )
    resp = ConversationListResponse(
        items=[_row_to_conversation_dto(r) for r in rows]
    )
    payload = resp.model_dump(mode="json")
    await cache.set_json(
        cache_key,
        payload,
        ttl_seconds=cfg.CACHE_CONVERSATIONS_TTL_SECONDS,
    )
    return build_cached_json_response(request, payload)


@router.get(
    "/conversations/{chat_ref}",
    response_model=ConversationDetailDTO,
    summary="Get conversation detail with messages",
)
async def get_conversation(
    chat_ref: str,
    auth: KnowledgeAuthDep,
    conn: DbConnDep,
):
    conversation_id = parse_chat_ref(chat_ref)
    repo = ConversationRepository()
    conv = await repo.get_conversation(
        conversation_id=conversation_id,
        workspace_id=auth.workspace_id,
        user_id=auth.user_id,
        conn=conn,
    )
    if conv is None:
        raise ApiError(
            status_code=status.HTTP_404_NOT_FOUND,
            code="CONVERSATION_NOT_FOUND",
            detail="Conversation not found.",
        )
    base = _row_to_conversation_dto(conv)
    hydrated_messages = [
        msg
        for msg in (conv.get("messages") or [])
        if not (
            str(msg.get("status") or "").strip().lower() == "streaming"
            and not str(msg.get("content") or "").strip()
        )
    ]
    sanitized_messages = await _sanitize_message_citations(
        hydrated_messages,
        workspace_id=auth.workspace_id,
        user_id=auth.user_id,
        conn=conn,
    )
    draft_rows = await IngestRepository().list_drafts(
        workspace_id=auth.workspace_id,
        user_id=auth.user_id,
        status_filter="all",
        conversation_id=conversation_id,
        conn=conn,
    )
    ingests: list[IngestDraftDTO] = []
    if draft_rows:
        all_conflicts = await ConflictRepository().list_conflicts(
            workspace_id=auth.workspace_id,
            user_id=auth.user_id,
            status=None,
            conn=conn,
        )
        by_ingest: dict[uuid.UUID, list[dict[str, Any]]] = {}
        for conflict in all_conflicts:
            by_ingest.setdefault(conflict["ingest_id"], []).append(conflict)
        ingests = [
            _draft_to_dto(d, by_ingest.get(d["id"], []))
            for d in draft_rows
        ]
    return ConversationDetailDTO(
        **base.model_dump(),
        messages=[_row_to_message_dto(m) for m in sanitized_messages],
        ingests=ingests,
    )


@router.delete(
    "/conversations/{chat_ref}",
    response_model=DeleteConversationResponse,
    summary="Soft-delete a conversation",
)
async def delete_conversation(
    chat_ref: str,
    auth: KnowledgeAuthDep,
    conn: DbConnDep,
    cache: CacheDep,
):
    conversation_id = parse_chat_ref(chat_ref)
    repo = ConversationRepository()
    deleted = await repo.soft_delete_conversation(
        conversation_id=conversation_id,
        workspace_id=auth.workspace_id,
        user_id=auth.user_id,
        conn=conn,
    )
    if not deleted:
        raise ApiError(
            status_code=status.HTTP_404_NOT_FOUND,
            code="CONVERSATION_NOT_FOUND",
            detail="Conversation not found.",
        )
    await cache.invalidate_conversations(auth.workspace_id, auth.user_id)
    return DeleteConversationResponse(id=conversation_id, status="DELETED")


_FIVE_HOUR_WINDOW_SECONDS = 18_000
_WEEKLY_WINDOW_SECONDS = 604_800


async def _compute_token_limit_window(
    *,
    usage_repo: TokenUsageRepository,
    user_id: uuid.UUID,
    limit: int,
    window_seconds: int,
    now_utc: datetime,
    conn: asyncpg.Connection,
) -> TokenLimitWindowDTO:
    window_start = now_utc - timedelta(seconds=window_seconds)
    if hasattr(usage_repo, "get_window_usage"):
        stats = await usage_repo.get_window_usage(
            user_id=user_id,
            window_start=window_start,
            now=now_utc,
            conn=conn,
        )
    else:
        stats = {"used_tokens": 0, "oldest_event_at": None, "request_count": 0}

    used = max(0, int(stats.get("used_tokens") or 0))
    oldest_event_at = stats.get("oldest_event_at")
    if isinstance(oldest_event_at, str):
        oldest_event_at = datetime.fromisoformat(oldest_event_at)
    if isinstance(oldest_event_at, datetime) and oldest_event_at.tzinfo is None:
        oldest_event_at = oldest_event_at.replace(tzinfo=UTC)

    reset_at = (
        oldest_event_at + timedelta(seconds=window_seconds)
        if oldest_event_at is not None and used > 0
        else now_utc + timedelta(seconds=window_seconds)
    )
    remaining = max(0, limit - used)
    percent_remaining = (
        round(max(0.0, min(100.0, (remaining / limit) * 100.0)), 1)
        if limit > 0
        else 0.0
    )
    return TokenLimitWindowDTO(
        limit=limit,
        used=used,
        remaining=remaining,
        window_seconds=window_seconds,
        reset_at=reset_at,
        percent_remaining=percent_remaining,
    )


@router.get(
    "/usage/tokens",
    response_model=TokenUsageResponseDTO,
    summary="Get daily AI token usage ledger",
)
async def get_token_usage(
    request: Request,
    auth: AuthContextDep,
    conn: DbConnDep,
    cfg: SettingsDep,
    cache: CacheDep,
    days: int = Query(365, ge=7, le=366),
):
    now_utc = datetime.now(UTC)
    end_date = now_utc.date()
    cache_key = cache.token_usage_key(auth.user_id, days, end_date)
    cached = await cache.get_json(cache_key)
    if isinstance(cached, dict):
        return build_cached_json_response(request, cached)

    start_date = end_date - timedelta(days=days - 1)
    last_30_start = end_date - timedelta(days=29)

    usage_repo = TokenUsageRepository()
    rows = await usage_repo.get_daily_usage(
        user_id=auth.user_id,
        start_date=start_date,
        end_date=end_date,
        conn=conn,
    )
    by_date = {row["usage_date"]: row for row in rows}

    day_items: list[DailyTokenUsageItemDTO] = []
    total_tokens = 0
    prompt_tokens = 0
    completion_tokens = 0
    total_requests = 0
    active_days = 0
    today_tokens = 0
    last_30_days_tokens = 0

    for offset in range(days):
        cur_date = start_date + timedelta(days=offset)
        row = by_date.get(cur_date)
        p_tok = int(row["prompt_tokens"]) if row else 0
        c_tok = int(row["completion_tokens"]) if row else 0
        t_tok = int(row["total_tokens"]) if row else 0
        req_cnt = int(row["request_count"]) if row else 0

        day_items.append(
            DailyTokenUsageItemDTO(
                date=cur_date,
                count=t_tok,
                prompt_tokens=p_tok,
                completion_tokens=c_tok,
                request_count=req_cnt,
            )
        )
        total_tokens += t_tok
        prompt_tokens += p_tok
        completion_tokens += c_tok
        total_requests += req_cnt
        if t_tok > 0:
            active_days += 1
        if cur_date == end_date:
            today_tokens = t_tok
        if cur_date >= last_30_start:
            last_30_days_tokens += t_tok

    five_hour_limit = await _compute_token_limit_window(
        usage_repo=usage_repo,
        user_id=auth.user_id,
        limit=cfg.TOKEN_LIMIT_5H,
        window_seconds=_FIVE_HOUR_WINDOW_SECONDS,
        now_utc=now_utc,
        conn=conn,
    )
    weekly_limit = await _compute_token_limit_window(
        usage_repo=usage_repo,
        user_id=auth.user_id,
        limit=cfg.TOKEN_LIMIT_WEEKLY,
        window_seconds=_WEEKLY_WINDOW_SECONDS,
        now_utc=now_utc,
        conn=conn,
    )

    dto = TokenUsageResponseDTO(
        period_days=days,
        start_date=start_date,
        end_date=end_date,
        total_tokens=total_tokens,
        prompt_tokens=prompt_tokens,
        completion_tokens=completion_tokens,
        total_requests=total_requests,
        active_days=active_days,
        today_tokens=today_tokens,
        last_30_days_tokens=last_30_days_tokens,
        days=day_items,
        five_hour_limit=five_hour_limit,
        weekly_limit=weekly_limit,
    )
    payload = dto.model_dump(mode="json")
    await cache.set_json(
        cache_key,
        payload,
        ttl_seconds=cfg.CACHE_TOKEN_USAGE_TTL_SECONDS,
    )
    return build_cached_json_response(request, payload)


def _detect_audio_media_type(data: bytes) -> tuple[str, str]:
    """Validate audio container/stream magic bytes and return (mime_type, default_ext)."""
    if len(data) >= 12 and data[:4] == b"RIFF" and data[8:12] == b"WAVE":
        return "audio/wav", ".wav"
    if len(data) >= 4 and data[:4] == b"\x1a\x45\xdf\xa3":
        return "audio/webm", ".webm"
    if len(data) >= 4 and data[:4] == b"OggS":
        return "audio/ogg", ".ogg"
    if (len(data) >= 3 and data[:3] == b"ID3") or (
        len(data) >= 2 and data[0] == 0xFF and (data[1] & 0xE0) == 0xE0
    ):
        return "audio/mpeg", ".mp3"
    if len(data) >= 8 and data[4:8] == b"ftyp":
        return "audio/mp4", ".m4a"
    if len(data) >= 4 and data[:4] == b"fLaC":
        return "audio/flac", ".flac"
    raise ApiError(
        status_code=status.HTTP_415_UNSUPPORTED_MEDIA_TYPE,
        code="UNSUPPORTED_AUDIO_FORMAT",
        detail=(
            "Unsupported audio format. Supported formats: "
            "WAV, WebM, OGG, MP3, MP4/M4A, FLAC."
        ),
    )


async def _read_bounded_audio_upload(
    file: UploadFile,
    *,
    max_bytes: int,
) -> bytes:
    """Read an uploaded audio file up to max_bytes, rejecting empty or oversized inputs."""
    chunks: list[bytes] = []
    total_bytes = 0
    hard_ceiling = max_bytes + 1
    try:
        while total_bytes < hard_ceiling:
            remaining = hard_ceiling - total_bytes
            chunk = await file.read(min(STREAM_CHUNK_BYTES, remaining))
            if not chunk:
                break
            chunks.append(chunk)
            total_bytes += len(chunk)
            if total_bytes > max_bytes:
                raise ApiError(
                    status_code=status.HTTP_413_CONTENT_TOO_LARGE,
                    code="AUDIO_FILE_TOO_LARGE",
                    detail=f"Audio upload exceeds maximum allowed size of {max_bytes} bytes.",
                )
    finally:
        await file.close()

    if total_bytes == 0:
        raise ApiError(
            status_code=status.HTTP_400_BAD_REQUEST,
            code="EMPTY_AUDIO_FILE",
            detail="Uploaded audio file must not be empty.",
        )

    return b"".join(chunks)


_PASSTHROUGH_AUDIO_ERROR_STATUSES = frozenset(
    {
        status.HTTP_400_BAD_REQUEST,
        status.HTTP_413_CONTENT_TOO_LARGE,
        status.HTTP_415_UNSUPPORTED_MEDIA_TYPE,
        status.HTTP_422_UNPROCESSABLE_CONTENT,
        status.HTTP_429_TOO_MANY_REQUESTS,
        status.HTTP_502_BAD_GATEWAY,
        status.HTTP_503_SERVICE_UNAVAILABLE,
        status.HTTP_504_GATEWAY_TIMEOUT,
    }
)


@router.post(
    "/audio/transcribe",
    response_model=AudioTranscriptionResponse,
    summary="Transcribe uploaded audio via wikime-ai",
)
async def transcribe_audio(
    request: Request,
    auth: KnowledgeAuthDep,
    cfg: SettingsDep,
    ai_client: AiClientDep,
    file: UploadFile = File(...),
    language: str | None = Form(default=None, max_length=32),
    prompt: str | None = Form(default=None, max_length=256),
):
    request_id = request.headers.get("x-request-id")
    audio_bytes = await _read_bounded_audio_upload(
        file,
        max_bytes=cfg.MAX_AUDIO_UPLOAD_BYTES,
    )
    detected_mime, default_ext = _detect_audio_media_type(audio_bytes)
    safe_filename = sanitize_filename(
        file.filename or f"audio{default_ext}",
        fallback_ext=default_ext,
    )
    cleaned_language = (
        language.strip() if isinstance(language, str) and language.strip() else None
    )
    cleaned_prompt = (
        prompt.strip() if isinstance(prompt, str) and prompt.strip() else None
    )

    try:
        raw = await ai_client.transcribe_audio(
            audio_bytes=audio_bytes,
            filename=safe_filename,
            content_type=detected_mime,
            language=cleaned_language,
            prompt=cleaned_prompt,
            request_id=request_id,
        )
    except AiServiceError as exc:
        logger.warning(
            "Audio transcription upstream failure user_id=%s request_id=%s status=%s code=%s",
            auth.user_id,
            request_id,
            exc.status_code,
            exc.code,
        )
        mapped_status = (
            exc.status_code
            if exc.status_code in _PASSTHROUGH_AUDIO_ERROR_STATUSES
            else status.HTTP_502_BAD_GATEWAY
        )
        raise ApiError(
            status_code=mapped_status,
            code=exc.code,
            detail=exc.detail,
        ) from exc

    raw_lang = raw.get("language")
    parsed_lang = (
        raw_lang.strip() if isinstance(raw_lang, str) and raw_lang.strip() else None
    )
    raw_duration = raw.get("duration_seconds")
    duration_seconds: float | None = None
    if raw_duration is not None and not isinstance(raw_duration, bool):
        try:
            parsed_duration = float(raw_duration)
            if math.isfinite(parsed_duration) and parsed_duration >= 0.0:
                duration_seconds = parsed_duration
        except (TypeError, ValueError):
            duration_seconds = None

    return AudioTranscriptionResponse(
        text=str(raw.get("text") or ""),
        language=parsed_lang,
        model=str(raw.get("model") or ""),
        duration_seconds=duration_seconds,
    )
