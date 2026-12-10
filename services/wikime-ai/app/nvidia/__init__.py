"""NVIDIA NIM model adapters, protocols, and composite provider."""

from __future__ import annotations

from collections.abc import AsyncIterator, Sequence
from typing import Any, Literal, TypeVar

from pydantic import BaseModel

from app.config import Settings
from app.config import settings as default_settings
from app.nvidia.chat import NvidiaChatAdapter, strip_thinking_and_fences
from app.nvidia.client import NvidiaHttpClient, parse_retry_after
from app.nvidia.embeddings import NvidiaEmbeddingAdapter
from app.nvidia.protocols import ChatModel, EmbeddingModel, ModelProvider, RerankModel
from app.nvidia.rerank import NvidiaRerankAdapter
from app.nvidia.schemas import (
    ChatMessage,
    NvidiaAuthError,
    NvidiaProviderError,
    NvidiaRateLimitError,
    NvidiaUpstreamError,
    ProviderReadinessProbeResult,
    RerankResult,
    StructuredDocumentExtraction,
    StructuredOutputError,
    sigmoid,
)

TModel = TypeVar("TModel", bound=BaseModel)


class NvidiaModelProvider:
    """Composite ModelProvider delegating to chat, embedding, and rerank adapters."""

    def __init__(
        self,
        *,
        client: NvidiaHttpClient,
        chat: NvidiaChatAdapter,
        embeddings: NvidiaEmbeddingAdapter,
        rerank: NvidiaRerankAdapter,
    ) -> None:
        self.client = client
        self.chat = chat
        self.embeddings = embeddings
        self.rerank = rerank

    @classmethod
    def from_settings(cls, cfg: Settings | None = None) -> NvidiaModelProvider:
        s = cfg or default_settings
        client = NvidiaHttpClient(
            api_key=s.NVIDIA_API_KEY,
            base_url=s.NVIDIA_API_BASE_URL,
            max_concurrent_requests=s.AI_MAX_CONCURRENT_PROVIDER_REQUESTS,
            max_retries=s.NVIDIA_MAX_RETRIES,
            timeout_seconds=s.NVIDIA_REQUEST_TIMEOUT_SECONDS,
        )
        return cls(
            client=client,
            chat=NvidiaChatAdapter(client, default_model=s.STRUCTURE_MODEL),
            embeddings=NvidiaEmbeddingAdapter(
                client,
                default_model=s.EMBEDDING_MODEL,
                expected_dimension=s.EMBEDDING_DIMENSION,
            ),
            rerank=NvidiaRerankAdapter(
                client,
                rerank_url=s.NVIDIA_RERANK_URL,
                default_model=s.RERANK_MODEL,
            ),
        )

    async def __aenter__(self) -> NvidiaModelProvider:
        await self.client.__aenter__()
        return self

    async def __aexit__(self, exc_type: Any, exc: Any, tb: Any) -> None:
        await self.client.__aexit__(exc_type, exc, tb)

    async def aclose(self) -> None:
        await self.client.aclose()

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
        return await self.chat.generate_structured(
            messages=messages,
            response_model=response_model,
            model=model,
            temperature=temperature,
            max_tokens=max_tokens,
            json_schema_name=json_schema_name,
        )

    def stream_chat(
        self,
        *,
        messages: Sequence[dict[str, Any]],
        model: str | None = None,
        temperature: float = 0.2,
        max_tokens: int | None = None,
        enable_thinking: bool = False,
    ) -> AsyncIterator[str]:
        return self.chat.stream_chat(
            messages=messages,
            model=model,
            temperature=temperature,
            max_tokens=max_tokens,
            enable_thinking=enable_thinking,
        )

    async def embed_texts(
        self,
        texts: Sequence[str],
        *,
        input_type: Literal["passage", "query"],
        model: str | None = None,
    ) -> list[list[float]]:
        return await self.embeddings.embed_texts(
            texts,
            input_type=input_type,
            model=model,
        )

    async def rerank_passages(
        self,
        query: str,
        passages: Sequence[str],
        *,
        model: str | None = None,
        top_n: int | None = None,
    ) -> list[RerankResult]:
        return await self.rerank.rerank_passages(
            query,
            passages,
            model=model,
            top_n=top_n,
        )


__all__ = [
    "ChatMessage",
    "ChatModel",
    "EmbeddingModel",
    "ModelProvider",
    "NvidiaAuthError",
    "NvidiaChatAdapter",
    "NvidiaEmbeddingAdapter",
    "NvidiaHttpClient",
    "NvidiaModelProvider",
    "NvidiaProviderError",
    "NvidiaRateLimitError",
    "NvidiaRerankAdapter",
    "NvidiaUpstreamError",
    "ProviderReadinessProbeResult",
    "RerankModel",
    "RerankResult",
    "StructuredDocumentExtraction",
    "StructuredOutputError",
    "parse_retry_after",
    "sigmoid",
    "strip_thinking_and_fences",
]
