"""Pydantic schemas for grounded RAG chat and conversation history endpoints."""

from __future__ import annotations

import re
import uuid
from datetime import date as dt_date
from datetime import datetime
from typing import Any, Literal

from fastapi import status
from pydantic import BaseModel, Field, field_validator

from app.auth.deps import ApiError
from app.knowledge.schemas import IngestDraftDTO

ModelProfileLiteral = Literal["everyday", "reasoning"]
EffortLiteral = Literal["low", "medium", "high"]

_HEX32_LOWER_RE = re.compile(r"^[0-9a-f]{32}$")
_UUID_HYPHEN_RE = re.compile(
    r"^[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}$"
)


def coerce_chat_uuid(raw: str | uuid.UUID) -> uuid.UUID:
    """Parse either a standard hyphenated UUID or 32-lowercase-hex chat_id."""
    if isinstance(raw, uuid.UUID):
        return raw
    cleaned = str(raw).strip()
    if _HEX32_LOWER_RE.fullmatch(cleaned):
        return uuid.UUID(hex=cleaned)
    if _UUID_HYPHEN_RE.fullmatch(cleaned):
        return uuid.UUID(cleaned)
    raise ValueError("Invalid conversation identifier.")


def parse_chat_ref(raw: str | uuid.UUID) -> uuid.UUID:
    """Parse a chat_ref or raise ApiError(422) for invalid strings."""
    try:
        return coerce_chat_uuid(raw)
    except (TypeError, ValueError) as exc:
        raise ApiError(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            code="INVALID_CHAT_ID",
            detail="Invalid conversation identifier.",
        ) from exc


class ChatHistoryTurnDTO(BaseModel):
    role: Literal["user", "assistant"]
    content: str
    retrieval_metadata: dict[str, Any] | None = None
    citations: list[dict[str, Any]] | None = None
    interaction_kind: str | None = None


class ChatRequest(BaseModel):
    conversation_id: uuid.UUID | None = None
    query: str
    client_request_id: str | None = Field(default=None, max_length=128)
    temporary: bool = False
    think_mode: bool = False
    model_profile: ModelProfileLiteral = "everyday"
    effort: EffortLiteral | None = None
    allow_general_knowledge: bool = False
    history: list[ChatHistoryTurnDTO] = Field(default_factory=list, max_length=20)

    @field_validator("conversation_id", mode="before")
    @classmethod
    def _validate_conversation_id(cls, value: Any) -> uuid.UUID | None:
        if value is None:
            return None
        if not isinstance(value, (str, uuid.UUID)):
            raise TypeError("Invalid conversation identifier.")
        return coerce_chat_uuid(value)


class ModelProfileCapabilityDTO(BaseModel):
    id: ModelProfileLiteral
    label: str
    default_effort: EffortLiteral
    supported_efforts: list[EffortLiteral]
    enabled: bool = True


class UploadCapabilitiesDTO(BaseModel):
    max_files: int
    max_file_bytes: int
    max_total_bytes: int
    max_extracted_chars: int
    max_pdf_pages: int = 100
    allowed_extensions: list[str]
    allowed_filenames: list[str]
    mime_hints: dict[str, str]


class ChatCapabilitiesResponse(BaseModel):
    default_model_profile: ModelProfileLiteral = "everyday"
    default_effort: EffortLiteral = "low"
    model_profiles: dict[ModelProfileLiteral, ModelProfileCapabilityDTO]
    efforts: list[EffortLiteral] = Field(default_factory=lambda: ["low", "medium", "high"])
    upload: UploadCapabilitiesDTO


class ChatMessageDTO(BaseModel):
    id: uuid.UUID
    role: str
    content: str
    status: str = "completed"
    timestamp: datetime
    created_at: datetime
    client_request_id: str | None = None
    citations: list[dict[str, Any]] = Field(default_factory=list)
    retrieval_metadata: dict[str, Any] = Field(default_factory=dict)


class ConversationDTO(BaseModel):
    id: uuid.UUID
    chat_id: str
    title: str
    last_message_at: datetime | None = None
    created_at: datetime
    updated_at: datetime
    timestamp: datetime


class ConversationListResponse(BaseModel):
    items: list[ConversationDTO] = Field(default_factory=list)


class ConversationDetailDTO(ConversationDTO):
    messages: list[ChatMessageDTO] = Field(default_factory=list)
    ingests: list[IngestDraftDTO] = Field(default_factory=list)


class DeleteConversationResponse(BaseModel):
    id: uuid.UUID
    status: str = "DELETED"


class DailyTokenUsageItemDTO(BaseModel):
    date: dt_date
    count: int
    prompt_tokens: int
    completion_tokens: int
    request_count: int


class TokenLimitWindowDTO(BaseModel):
    limit: int
    used: int
    remaining: int
    window_seconds: int
    reset_at: datetime
    percent_remaining: float


class TokenUsageResponseDTO(BaseModel):
    period_days: int
    start_date: dt_date
    end_date: dt_date
    total_tokens: int
    prompt_tokens: int
    completion_tokens: int
    total_requests: int
    active_days: int
    today_tokens: int
    last_30_days_tokens: int
    days: list[DailyTokenUsageItemDTO] = Field(default_factory=list)
    five_hour_limit: TokenLimitWindowDTO | None = None
    weekly_limit: TokenLimitWindowDTO | None = None


class AudioTranscriptionResponse(BaseModel):
    text: str
    language: str | None = None
    model: str = ""
    duration_seconds: float | None = None
