"""Domain schemas, configuration DTOs, and exceptions for NVIDIA NIM adapters."""

from __future__ import annotations

import math
from typing import Literal

from pydantic import BaseModel, Field


def sigmoid(logit: float) -> float:
    """Compute numerically stable logistic sigmoid mapped to [0.0, 1.0]."""
    if logit >= 0.0:
        z = math.exp(-logit)
        return min(1.0, max(0.0, 1.0 / (1.0 + z)))
    z = math.exp(logit)
    return min(1.0, max(0.0, z / (1.0 + z)))


class NvidiaProviderError(Exception):
    """Base exception for NVIDIA NIM provider errors."""

    def __init__(
        self,
        message: str,
        *,
        status_code: int | None = None,
        retryable: bool = False,
        code: str = "NVIDIA_PROVIDER_ERROR",
    ) -> None:
        super().__init__(message)
        self.message = message
        self.status_code = status_code
        self.retryable = retryable
        self.code = code


class NvidiaAuthError(NvidiaProviderError):
    """Raised when NVIDIA API key is missing, invalid, or unauthorized."""

    def __init__(self, message: str, *, status_code: int | None = None) -> None:
        super().__init__(
            message,
            status_code=status_code,
            retryable=False,
            code="NVIDIA_AUTH_ERROR",
        )


class NvidiaRateLimitError(NvidiaProviderError):
    """Raised when NVIDIA API returns HTTP 429 after retry budget exhaustion."""

    def __init__(
        self,
        message: str,
        *,
        status_code: int = 429,
        retry_after_seconds: float | None = None,
    ) -> None:
        super().__init__(
            message,
            status_code=status_code,
            retryable=True,
            code="NVIDIA_RATE_LIMIT",
        )
        self.retry_after_seconds = retry_after_seconds


class NvidiaUpstreamError(NvidiaProviderError):
    """Raised on transient 5xx, timeout, transport, or malformed upstream payloads."""

    def __init__(
        self,
        message: str,
        *,
        status_code: int | None = None,
        retryable: bool = True,
        code: str = "NVIDIA_UPSTREAM_ERROR",
    ) -> None:
        super().__init__(
            message,
            status_code=status_code,
            retryable=retryable,
            code=code,
        )


class StructuredOutputError(NvidiaProviderError):
    """Raised when structured JSON generation fails schema validation after repair."""

    def __init__(
        self,
        message: str,
        *,
        retryable: bool = True,
        code: str = "STRUCTURED_OUTPUT_ERROR",
        validation_detail: str | None = None,
    ) -> None:
        super().__init__(
            message,
            status_code=None,
            retryable=retryable,
            code=code,
        )
        self.validation_detail = validation_detail


class StructuredTruncationError(StructuredOutputError):
    """Raised when structured JSON generation is truncated (finish_reason == 'length')."""

    def __init__(
        self,
        message: str = "NVIDIA chat completion truncated structured output (finish_reason='length').",
        *,
        retryable: bool = False,
        validation_detail: str | None = None,
    ) -> None:
        super().__init__(
            message,
            retryable=retryable,
            code="STRUCTURED_OUTPUT_TRUNCATED",
            validation_detail=validation_detail,
        )


class ChatUsage(BaseModel):
    """Normalized token usage counters for structured and streamed chat calls."""

    prompt_tokens: int = Field(default=0, ge=0)
    completion_tokens: int = Field(default=0, ge=0)
    total_tokens: int = Field(default=0, ge=0)


class ChatMessage(BaseModel):
    """Normalized chat message payload."""

    role: Literal["system", "user", "assistant"]
    content: str


class RerankResult(BaseModel):
    """Reranked passage preserving raw score (logit or probability) and [0, 1] score."""

    index: int = Field(..., ge=0)
    text: str
    raw_score: float
    score: float = Field(..., ge=0.0, le=1.0)
    raw_score_kind: Literal["logit", "probability"] = "logit"


class StructuredDocumentExtraction(BaseModel):
    """Structured memory summary extracted from uploaded documents or notes."""

    title: str = Field(..., min_length=1, max_length=255)
    summary: str = Field(..., min_length=1)
    topics: list[str] = Field(default_factory=list)
    entities: list[str] = Field(default_factory=list)
    claims: list[str] = Field(default_factory=list)


class ProviderReadinessProbeResult(BaseModel):
    """Outcome of a single model-role readiness probe."""

    role: str
    model: str
    ok: bool
    latency_ms: float = Field(..., ge=0.0)
    detail: str | None = None
    error: str | None = None


class AudioTranscriptionResult(BaseModel):
    """Normalized ASR transcription result returned by NVIDIA NIM."""

    text: str
    language: str | None = None
    model: str = ""
    duration_seconds: float | None = None
