"""Audio upload media-type sniffing and bounded streaming reader."""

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
