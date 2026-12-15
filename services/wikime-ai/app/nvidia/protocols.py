"""Dependency-Inversion Protocols for NVIDIA model adapters."""

from __future__ import annotations

from collections.abc import AsyncIterator, Awaitable, Callable, Sequence
from datetime import datetime
from typing import (
    Any,
    Literal,
    Protocol,
    TypeVar,
)

from pydantic import BaseModel

from app.nvidia.schemas import AudioTranscriptionResult, RerankResult

TModel = TypeVar("TModel", bound=BaseModel)

SleepFn = Callable[[float], Awaitable[None]]
NowFn = Callable[[], datetime]
JitterFn = Callable[[float], float]


class ChatModel(Protocol):
    """Narrow interface for structured JSON generation and token streaming."""

    async def generate_structured(
        self,
        *,
        messages: Sequence[dict[str, Any]],
        response_model: type[TModel],
        model: str | None = None,
        temperature: float = 0.0,
        max_tokens: int | None = None,
        json_schema_name: str | None = None,
    ) -> TModel:
        ...

    def stream_chat(
        self,
        *,
        messages: Sequence[dict[str, Any]],
        model: str | None = None,
        temperature: float = 0.2,
        max_tokens: int | None = None,
        enable_thinking: bool | None = False,
        reasoning_effort: str | None = None,
    ) -> AsyncIterator[str]:
        ...


class EmbeddingModel(Protocol):
    """Narrow interface for passage and query vector embeddings."""

    async def embed_texts(
        self,
        texts: Sequence[str],
        *,
        input_type: Literal["passage", "query"],
        model: str | None = None,
    ) -> list[list[float]]:
        ...


class RerankModel(Protocol):
    """Narrow interface for passage reranking against a query."""

    async def rerank_passages(
        self,
        query: str,
        passages: Sequence[str],
        *,
        model: str | None = None,
        top_n: int | None = None,
    ) -> list[RerankResult]:
        ...


class TranscribeModel(Protocol):
    """Narrow interface for audio speech-to-text transcription."""

    async def transcribe_audio(
        self,
        audio_bytes: bytes,
        *,
        filename: str,
        content_type: str,
        language: str | None = None,
        prompt: str | None = None,
        model: str | None = None,
    ) -> AudioTranscriptionResult:
        ...


class ModelProvider(ChatModel, EmbeddingModel, RerankModel, Protocol):
    """Composite provider protocol combining chat, embedding, and rerank capabilities."""

