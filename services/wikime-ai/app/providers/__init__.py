"""Provider-neutral runtime factory wiring chat, embedding, and rerank adapters."""

from __future__ import annotations

from collections.abc import AsyncIterator, Sequence
from types import TracebackType
from typing import Any, Literal, Self, TypeVar

from pydantic import BaseModel

from app.config import Settings
from app.nvidia import NvidiaModelProvider
from app.nvidia.protocols import EmbeddingModel, RerankModel
from app.nvidia.schemas import AudioTranscriptionResult, RerankResult
from app.providers.cloudflare import (
    CloudflareEmbeddingAdapter,
    CloudflareHttpClient,
    CloudflareRerankAdapter,
)

TModel = TypeVar("TModel", bound=BaseModel)


class CompositeModelProvider:
    """Delegates chat/transcribe to NvidiaModelProvider and retrieval to configured adapters."""

    def __init__(
        self,
        base_provider: NvidiaModelProvider,
        *,
        embedding_adapter: EmbeddingModel | None = None,
        rerank_adapter: RerankModel | None = None,
        closables: Sequence[Any] = (),
    ) -> None:
        self._base = base_provider
        self._embedding = embedding_adapter or base_provider
        self._rerank = rerank_adapter or base_provider
        self._closables = list(closables)

    @property
    def score_format(self) -> str:
        return str(getattr(self._rerank, "score_format", "logit"))

    async def __aenter__(self) -> Self:
        await self._base.__aenter__()
        for obj in self._closables:
            if hasattr(obj, "__aenter__"):
                await obj.__aenter__()
        return self

    async def __aexit__(
        self,
        exc_type: type[BaseException] | None,
        exc: BaseException | None,
        tb: TracebackType | None,
    ) -> None:
        for obj in reversed(self._closables):
            if hasattr(obj, "aclose"):
                await obj.aclose()
        await self._base.__aexit__(exc_type, exc, tb)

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
        return await self._base.generate_structured(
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
        enable_thinking: bool | None = False,
        reasoning_effort: str | None = None,
    ) -> AsyncIterator[str]:
        return self._base.stream_chat(
            messages=messages,
            model=model,
            temperature=temperature,
            max_tokens=max_tokens,
            enable_thinking=enable_thinking,
            reasoning_effort=reasoning_effort,
        )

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
        return await self._base.transcribe_audio(
            audio_bytes,
            filename=filename,
            content_type=content_type,
            language=language,
            prompt=prompt,
            model=model,
        )

    async def embed_texts(
        self,
        texts: Sequence[str],
        *,
        input_type: Literal["passage", "query"],
        model: str | None = None,
    ) -> list[list[float]]:
        return await self._embedding.embed_texts(texts, input_type=input_type, model=model)

    async def rerank_passages(
        self,
        query: str,
        passages: Sequence[str],
        *,
        model: str | None = None,
        top_n: int | None = None,
    ) -> list[RerankResult]:
        return await self._rerank.rerank_passages(query, passages, model=model, top_n=top_n)


def build_model_provider(cfg: Settings) -> NvidiaModelProvider | CompositeModelProvider:
    """Build runtime model provider honoring EMBEDDING_PROVIDER and RERANK_PROVIDER."""
    base = NvidiaModelProvider.from_settings(cfg)
    embed_provider = cfg.EMBEDDING_PROVIDER
    rerank_provider = cfg.RERANK_PROVIDER

    if embed_provider == "nvidia-nim" and rerank_provider == "nvidia-nim":
        return base

    cf_client: CloudflareHttpClient | None = None
    closables: list[Any] = []
    if embed_provider == "cloudflare" or rerank_provider == "cloudflare":
        cf_client = CloudflareHttpClient(
            account_id=cfg.CLOUDFLARE_ACCOUNT_ID,
            api_token=cfg.CLOUDFLARE_API_TOKEN,
            base_url=cfg.CLOUDFLARE_API_BASE_URL,
            timeout_seconds=cfg.CLOUDFLARE_REQUEST_TIMEOUT_SECONDS,
        )
        closables.append(cf_client)

    embedding_adapter: EmbeddingModel | None = None
    if embed_provider == "cloudflare":
        assert cf_client is not None
        embedding_adapter = CloudflareEmbeddingAdapter(
            cf_client,
            default_model=cfg.EMBEDDING_MODEL,
            expected_dimension=cfg.EMBEDDING_DIMENSION,
        )

    rerank_adapter: RerankModel | None = None
    if rerank_provider == "cloudflare":
        assert cf_client is not None
        rerank_adapter = CloudflareRerankAdapter(
            cf_client,
            default_model=cfg.RERANK_MODEL,
        )

    return CompositeModelProvider(
        base,
        embedding_adapter=embedding_adapter,
        rerank_adapter=rerank_adapter,
        closables=closables,
    )


__all__ = [
    "CloudflareEmbeddingAdapter",
    "CloudflareHttpClient",
    "CloudflareRerankAdapter",
    "CompositeModelProvider",
    "build_model_provider",
]
