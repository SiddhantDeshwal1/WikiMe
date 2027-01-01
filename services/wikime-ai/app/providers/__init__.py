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
from app.providers.modal_qwen3 import (
    ModalEmbeddingAdapter,
    ModalQwen3HttpClient,
    ModalRerankAdapter,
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
        rerank_enabled: bool = True,
        closables: Sequence[Any] = (),
    ) -> None:
        self._base = base_provider
        self._embedding = embedding_adapter or base_provider
        self._rerank: RerankModel | None = (
            (rerank_adapter or base_provider) if rerank_enabled else None
        )
        self._closables = list(closables)

    @property
    def score_format(self) -> str:
        if self._rerank is None:
            return "disabled"
        return str(getattr(self._rerank, "score_format", "logit"))

    async def __aenter__(self) -> Self:
        await self._base.__aenter__()
        for obj in self._closables:
            if hasattr(obj, "__aenter__"):
                await obj.__aenter__()
        return self

    async def aclose(self) -> None:
        """Close attached retrieval HTTP clients and the base NVIDIA provider."""
        for obj in reversed(self._closables):
            if hasattr(obj, "aclose"):
                await obj.aclose()
        await self._base.aclose()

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
        if self._rerank is None:
            raise RuntimeError(
                "Reranker is disabled on this CompositeModelProvider instance."
            )
        return await self._rerank.rerank_passages(query, passages, model=model, top_n=top_n)

    async def prewarm_reranker(self, *, timeout_seconds: float | None = None) -> bool:
        """Delegate non-blocking warm-up to the active rerank adapter when supported."""
        if self._rerank is None:
            return False
        prewarm_fn = getattr(self._rerank, "prewarm", None)
        if not callable(prewarm_fn):
            return False
        if timeout_seconds is None:
            return bool(await prewarm_fn())
        return bool(await prewarm_fn(timeout_seconds=timeout_seconds))

    async def prewarm(self, *, timeout_seconds: float | None = None) -> bool:
        """Rerank adapter-compatible alias so retrievers using CompositeModelProvider prewarm."""
        return await self.prewarm_reranker(timeout_seconds=timeout_seconds)


def build_model_provider(
    cfg: Settings,
    *,
    include_reranker: bool = True,
) -> NvidiaModelProvider | CompositeModelProvider:
    """Build runtime model provider honoring EMBEDDING_PROVIDER and RERANK_PROVIDER.

    Background workers that only embed and call LLMs pass ``include_reranker=False``
    so least-privilege deployments do not require ``RERANK_API_KEY`` or rerank
    provider credentials outside ``wikime-ai``.
    """
    base = NvidiaModelProvider.from_settings(cfg)
    embed_provider = cfg.EMBEDDING_PROVIDER
    rerank_provider = cfg.RERANK_PROVIDER

    if include_reranker and embed_provider == "nvidia-nim" and rerank_provider == "nvidia-nim":
        return base

    cf_client: CloudflareHttpClient | None = None
    closables: list[Any] = []
    if embed_provider == "cloudflare" or (include_reranker and rerank_provider == "cloudflare"):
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
    elif embed_provider == "modal-qwen3":
        modal_embed_client = ModalQwen3HttpClient(
            base_url=cfg.EMBEDDING_API_BASE_URL,
            api_key=cfg.EMBEDDING_API_KEY,
            timeout_seconds=cfg.EMBEDDING_REQUEST_TIMEOUT_SECONDS,
        )
        closables.append(modal_embed_client)
        embedding_adapter = ModalEmbeddingAdapter(
            modal_embed_client,
            default_model=cfg.EMBEDDING_MODEL,
            expected_dimension=cfg.EMBEDDING_DIMENSION,
            batch_size=cfg.EMBEDDING_MAX_BATCH_SIZE,
            query_instruction=cfg.EMBEDDING_QUERY_INSTRUCTION,
        )

    rerank_adapter: RerankModel | None = None
    if include_reranker:
        if rerank_provider == "cloudflare":
            assert cf_client is not None
            rerank_adapter = CloudflareRerankAdapter(
                cf_client,
                default_model=cfg.RERANK_MODEL,
            )
        elif rerank_provider == "modal-qwen3":
            modal_rerank_client = ModalQwen3HttpClient(
                base_url=cfg.RERANK_API_BASE_URL,
                api_key=cfg.RERANK_API_KEY,
                timeout_seconds=cfg.RERANK_REQUEST_TIMEOUT_SECONDS,
            )
            closables.append(modal_rerank_client)
            rerank_adapter = ModalRerankAdapter(
                modal_rerank_client,
                default_model=cfg.RERANK_MODEL,
                max_candidates=min(
                    cfg.MAX_RERANK_CANDIDATES,
                    ModalRerankAdapter.DEFAULT_MAX_CANDIDATES,
                ),
                query_instruction=cfg.RERANK_QUERY_INSTRUCTION,
                prewarm_timeout_seconds=cfg.RERANK_PREWARM_TIMEOUT_SECONDS,
            )

    return CompositeModelProvider(
        base,
        embedding_adapter=embedding_adapter,
        rerank_adapter=rerank_adapter,
        rerank_enabled=include_reranker,
        closables=closables,
    )


__all__ = [
    "CloudflareEmbeddingAdapter",
    "CloudflareHttpClient",
    "CloudflareRerankAdapter",
    "CompositeModelProvider",
    "ModalEmbeddingAdapter",
    "ModalQwen3HttpClient",
    "ModalRerankAdapter",
    "build_model_provider",
]
