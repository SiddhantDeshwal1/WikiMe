"""Runtime settings for the Modal Qwen3 embedding and reranking service."""

from __future__ import annotations

from pathlib import Path

from pydantic import field_validator, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict


class InferenceSettings(BaseSettings):
    """Typed configuration loaded from environment variables."""

    model_config = SettingsConfigDict(
        env_prefix="",
        extra="ignore",
        case_sensitive=True,
    )

    EMBED_MODEL_ID: str = "Qwen/Qwen3-Embedding-8B"
    RERANK_MODEL_ID: str = "Qwen/Qwen3-Reranker-4B"

    MODEL_CACHE_ROOT: str = "/cache/models"
    EMBED_MODEL_DIR: str = "/cache/models/Qwen3-Embedding-8B"
    RERANK_MODEL_DIR: str = "/cache/models/Qwen3-Reranker-4B"
    DOWNLOAD_META_FILENAME: str = "download_meta.json"

    DEFAULT_EMBEDDING_DIMENSIONS: int = 1024
    MIN_EMBEDDING_DIMENSIONS: int = 32
    MAX_EMBEDDING_DIMENSIONS: int = 4096
    MAX_INPUT_LENGTH_TOKENS: int = 4096

    EMBED_MICRO_BATCH_SIZE: int = 8
    MAX_EMBED_CLIENT_BATCH_SIZE: int = 100
    MAX_EMBED_TOTAL_CHARS: int = 400_000

    RERANK_MICRO_BATCH_SIZE: int = 4
    MAX_RERANK_CANDIDATES: int = 50
    MAX_RERANK_TOTAL_CHARS: int = 400_000

    SCORING_METHOD: str = "yes_no_logit_diff_v1"
    DTYPE: str = "bfloat16"

    DEFAULT_EMBED_INSTRUCTION: str = (
        "Given a web search query, retrieve relevant passages that answer the query"
    )
    DEFAULT_RERANK_INSTRUCTION: str = (
        "Given a web search query, retrieve relevant passages that answer the query"
    )

    EMBEDDING_API_KEY: str = ""
    RERANK_API_KEY: str = ""
    MIN_API_KEY_LENGTH: int = 32

    @field_validator(
        "DEFAULT_EMBEDDING_DIMENSIONS",
        "MIN_EMBEDDING_DIMENSIONS",
        "MAX_EMBEDDING_DIMENSIONS",
        "MAX_INPUT_LENGTH_TOKENS",
        "EMBED_MICRO_BATCH_SIZE",
        "MAX_EMBED_CLIENT_BATCH_SIZE",
        "MAX_EMBED_TOTAL_CHARS",
        "RERANK_MICRO_BATCH_SIZE",
        "MAX_RERANK_CANDIDATES",
        "MAX_RERANK_TOTAL_CHARS",
        "MIN_API_KEY_LENGTH",
    )
    @classmethod
    def _must_be_positive(cls, value: int) -> int:
        if value <= 0:
            raise ValueError("must be greater than zero")
        return value

    @field_validator("DTYPE")
    @classmethod
    def _validate_dtype(cls, value: str) -> str:
        allowed = {"bfloat16", "float16", "float32"}
        normalized = value.strip().lower()
        if normalized not in allowed:
            raise ValueError(f"DTYPE must be one of {sorted(allowed)}")
        return normalized

    @model_validator(mode="after")
    def _validate_dimension_bounds(self) -> InferenceSettings:
        if self.MIN_EMBEDDING_DIMENSIONS > self.MAX_EMBEDDING_DIMENSIONS:
            raise ValueError("MIN_EMBEDDING_DIMENSIONS cannot exceed MAX_EMBEDDING_DIMENSIONS")
        if not (
            self.MIN_EMBEDDING_DIMENSIONS
            <= self.DEFAULT_EMBEDDING_DIMENSIONS
            <= self.MAX_EMBEDDING_DIMENSIONS
        ):
            raise ValueError(
                "DEFAULT_EMBEDDING_DIMENSIONS must fall within "
                "[MIN_EMBEDDING_DIMENSIONS, MAX_EMBEDDING_DIMENSIONS]"
            )
        return self

    def model_meta_path(self, model_dir: str | None = None) -> Path:
        base = Path(model_dir) if model_dir else Path(self.MODEL_CACHE_ROOT)
        return base / self.DOWNLOAD_META_FILENAME
