"""NVIDIA NIM model adapters, protocols, and composite provider."""

from __future__ import annotations

from collections.abc import AsyncIterator, Callable, Sequence
from typing import Any, Literal, TypeVar

from pydantic import BaseModel

from app.config import ModelRoleConfig, Settings
from app.config import settings as default_settings
from app.nvidia.chat import (
    DEFAULT_MAX_STRUCTURED_RESPONSE_CHARS,
    NvidiaChatAdapter,
    parse_bounded_json_response,
    strip_thinking_and_fences,
)
from app.nvidia.client import NvidiaHttpClient, parse_retry_after
from app.nvidia.embeddings import NvidiaEmbeddingAdapter
from app.nvidia.protocols import ChatModel, EmbeddingModel, ModelProvider, RerankModel
from app.nvidia.rerank import NvidiaRerankAdapter
from app.nvidia.schemas import (
    ChatMessage,
    ChatUsage,
    NvidiaAuthError,
    NvidiaProviderError,
    NvidiaRateLimitError,
    NvidiaUpstreamError,
    ProviderReadinessProbeResult,
    RerankResult,
    StructuredDocumentExtraction,
    StructuredOutputError,
    StructuredTruncationError,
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
        roles: ModelRoleConfig | None = None,
        query_model: str | None = None,
        verify_model: str | None = None,
    ) -> None:
        self.client = client
        self.chat = chat
        self.embeddings = embeddings
        self.rerank = rerank
        self.roles = roles
        self.query_model = (
            query_model
            or (roles.query_model if roles is not None else "")
            or chat._default_model
        )
        self.verify_model = (
            verify_model
            or (roles.verify_model if roles is not None else "")
            or chat._default_model
        )

    @property
    def last_structured_usage(self) -> dict[str, int] | None:
        return self.chat.last_structured_usage

    @property
    def last_chat_usage(self) -> dict[str, int] | None:
        return self.chat.last_usage

    @property
    def chat_usage_by_model(self) -> dict[str, ChatUsage]:
        return self.chat.usage_by_model

    @classmethod
    def from_settings(cls, cfg: Settings | None = None) -> NvidiaModelProvider:
        s = cfg or default_settings
        roles = s.model_roles()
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
                score_format=s.RERANK_SCORE_FORMAT,
            ),
            roles=roles,
            query_model=roles.query_model,
            verify_model=roles.verify_model,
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
        usage_callback: Callable[[dict[str, int]], None] | None = None,
    ) -> TModel:
        return await self.chat.generate_structured(
            messages=messages,
            response_model=response_model,
            model=model,
            temperature=temperature,
            max_tokens=max_tokens,
            json_schema_name=json_schema_name,
            usage_callback=usage_callback,
        )

    def stream_chat(
        self,
        *,
        messages: Sequence[dict[str, Any]],
        model: str | None = None,
        temperature: float = 0.2,
        max_tokens: int | None = None,
        enable_thinking: bool = False,
        include_usage: bool = True,
        usage_callback: Callable[[dict[str, int]], None] | None = None,
    ) -> AsyncIterator[str]:
        return self.chat.stream_chat(
            messages=messages,
            model=model,
            temperature=temperature,
            max_tokens=max_tokens,
            enable_thinking=enable_thinking,
            include_usage=include_usage,
            usage_callback=usage_callback,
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
    "ChatUsage",
    "DEFAULT_MAX_STRUCTURED_RESPONSE_CHARS",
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
    "StructuredTruncationError",
    "parse_bounded_json_response",
    "parse_retry_after",
    "sigmoid",
    "strip_thinking_and_fences",
]
