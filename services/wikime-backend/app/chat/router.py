"""FastAPI SSE chat proxy and conversation history endpoints (thin routing facade)."""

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

from app.chat.audio import (
    _PASSTHROUGH_AUDIO_ERROR_STATUSES,
    _detect_audio_media_type,
    _read_bounded_audio_upload,
)
from app.chat.citations import _sanitize_message_citations
from app.chat.replay import _replay_existing_response_sse
from app.chat.stream_proxy import build_chat_event_stream
from app.chat.telemetry import (
    _MODEL_BY_PROFILE,
    _extract_usage_dict,
    _format_sse,
)
from app.chat.turn_setup import prepare_chat_turn

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/api/v1", tags=["chat"])

DbConnDep = Annotated[asyncpg.Connection, Depends(get_conn)]
AiClientDep = Annotated[AiClientProtocol, Depends(get_ai_client)]
SettingsDep = Annotated[Settings, Depends(get_settings)]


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
    query = payload.query.strip()
    if not query:
        raise ApiError(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            code="EMPTY_QUERY",
            detail="Query cannot be empty.",
        )

    request_id = (
        request.headers.get("x-request-id")
        or payload.client_request_id
        or request.headers.get("idempotency-key")
        or str(uuid.uuid4())
    )[:128]
    resolved_effort = (
        payload.effort
        if payload.effort is not None
        else ("high" if payload.think_mode else "low")
    )
    default_effective_model = _MODEL_BY_PROFILE[payload.model_profile]

    # Resolve via module globals so test monkeypatches on app.chat.router continue to apply.
    conv_repo = ConversationRepository()
    usage_repo = TokenUsageRepository()
    idempotency_repo = IdempotencyRepository()
    pool = get_db_pool()

    conv_id, assistant_msg_id, history, replay_response = await prepare_chat_turn(
        request=request,
        payload=payload,
        auth=auth,
        cache=cache,
        pool=pool,
        conv_repo=conv_repo,
        idempotency_repo=idempotency_repo,
        query=query,
        request_id=request_id,
        resolved_effort=resolved_effort,
        default_effective_model=default_effective_model,
    )
    if replay_response is not None:
        return replay_response

    event_stream = build_chat_event_stream(
        request=request,
        payload=payload,
        auth=auth,
        cache=cache,
        ai_client=ai_client,
        pool=pool,
        conv_repo=conv_repo,
        usage_repo=usage_repo,
        conv_id=conv_id,
        assistant_msg_id=assistant_msg_id,
        history=history,
        query=query,
        request_id=request_id,
        resolved_effort=resolved_effort,
        default_effective_model=default_effective_model,
    )
    return StreamingResponse(
        event_stream,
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
