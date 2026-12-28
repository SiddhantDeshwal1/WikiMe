"""SSE formatting, telemetry, usage, diagnostic, and public payload sanitizers."""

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


def _parse_optional_uuid(raw: Any) -> uuid.UUID | None:
    if isinstance(raw, uuid.UUID):
        return raw
    if not raw or not isinstance(raw, str):
        return None
    try:
        return uuid.UUID(raw.strip())
    except ValueError:
        return None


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
