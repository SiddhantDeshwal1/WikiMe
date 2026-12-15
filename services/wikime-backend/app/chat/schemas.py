"""Pydantic schemas for grounded RAG chat and conversation history endpoints."""

from __future__ import annotations

import uuid
from datetime import date as dt_date
from datetime import datetime
from typing import Any, Literal

from pydantic import BaseModel, Field


class ChatHistoryTurnDTO(BaseModel):
    role: Literal["user", "assistant"]
    content: str
    retrieval_metadata: dict[str, Any] | None = None


class ChatRequest(BaseModel):
    conversation_id: uuid.UUID | None = None
    query: str
    client_request_id: str | None = Field(default=None, max_length=128)
    temporary: bool = False
    think_mode: bool = False
    model_profile: Literal["everyday", "reasoning"] = "everyday"
    effort: Literal["low", "medium", "high"] | None = None
    history: list[ChatHistoryTurnDTO] = Field(default_factory=list, max_length=20)


class ChatMessageDTO(BaseModel):
    id: uuid.UUID
    role: str
    content: str
    status: str = "completed"
    timestamp: datetime
    created_at: datetime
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
