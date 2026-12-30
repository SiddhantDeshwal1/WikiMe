"""SSE stream proxy, event sanitization, and shielded completion/usage persistence."""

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
    _VERIFIED_DELIVERY_METADATA_KEYS,
    _build_done_payload,
    _clean_short_telemetry_str,
    _extract_non_empty_disclaimer,
    _extract_usage_dict,
    _format_sse,
    _normalize_clarification_payload,
    _parse_captured_usage,
    _sanitize_public_error_message,
    _sanitize_public_status_payload,
    _sanitize_save_proposal_payload,
    _sanitize_v2_diagnostics,
)

logger = logging.getLogger(__name__)


def build_chat_event_stream(
    *,
    request: Request,
    payload: ChatRequest,
    auth: AuthContext,
    cache: Any,
    ai_client: AiClientProtocol,
    pool: asyncpg.Pool,
    conv_repo: Any,
    usage_repo: Any,
    conv_id: uuid.UUID | None,
    assistant_msg_id: uuid.UUID | None,
    history: list[dict[str, Any]],
    query: str,
    request_id: str,
    resolved_effort: str,
    default_effective_model: str,
) -> AsyncIterator[str]:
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
        completion_persisted = False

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
                    if "token" in evt_data:
                        token_piece = str(evt_data["token"])
                    elif "content" in evt_data:
                        token_piece = str(evt_data["content"])
                    else:
                        token_piece = str(evt_data.get("text", ""))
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
                    elif not citations and isinstance(evt_data.get("citations"), list):
                        citations.extend(
                            c for c in evt_data["citations"] if isinstance(c, dict)
                        )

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
                    # Commit Turn 1 completion to DB BEFORE yielding terminal `done`
                    # so an immediate Turn 2 never races against finally: persistence.
                    if not payload.temporary and assistant_msg_id is not None and not completion_persisted:
                        pre_done_content = "".join(tokens)
                        if not pre_done_content:
                            if final_status == "no_answer":
                                pre_done_content = (
                                    no_answer_text or "Nothing found in your saved knowledge."
                                )
                            elif final_status == "failed":
                                pre_done_content = error_text
                            elif clarification_payload is not None:
                                pre_done_content = clarification_text
                                citations = []
                                final_status = "completed"
                            elif save_proposal_payload is not None:
                                pre_done_content = (
                                    save_proposal_text or "Proposed saving a memory."
                                )
                                final_status = "completed"
                        pre_done_meta = dict(retrieval_metadata)
                        pre_done_meta["delivery_status"] = (
                            "delivered" if final_status in {"completed", "no_answer", "failed"} else "interrupted"
                        )
                        pre_done_meta["generation_valid"] = (
                            final_status in {"completed", "no_answer"}
                        )
                        if captured_usage is not None:
                            if "usage_source" in captured_usage:
                                pre_done_meta.setdefault(
                                    "usage_source", captured_usage["usage_source"]
                                )
                            if "by_stage" in captured_usage:
                                pre_done_meta.setdefault(
                                    "by_stage", captured_usage["by_stage"]
                                )
                        await asyncio.shield(
                            _persist_completion(
                                content=pre_done_content,
                                final_status=final_status,
                                citations=citations,
                                retrieval_metadata=pre_done_meta,
                            )
                        )
                        completion_persisted = True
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

            if not payload.temporary and assistant_msg_id is not None and not completion_persisted:
                await asyncio.shield(
                    _persist_completion(
                        content=final_content,
                        final_status=final_status,
                        citations=citations,
                        retrieval_metadata=retrieval_metadata,
                    )
                )
                completion_persisted = True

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

    return _event_stream()
