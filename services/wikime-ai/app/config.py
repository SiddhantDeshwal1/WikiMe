from dataclasses import dataclass
from functools import lru_cache

from pydantic import Field
from pydantic_settings import BaseSettings, SettingsConfigDict


@dataclass(frozen=True)
class ModelRoleConfig:
    """Decoupled model configuration across AI pipeline roles."""

    structure_model: str
    conflict_model: str
    answer_model: str
    embedding_model: str
    rerank_model: str
    embedding_dimension: int


class Settings(BaseSettings):
    """Runtime settings for wikime-ai loaded from environment variables."""

    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        extra="ignore",
        case_sensitive=False,
    )

    PORT: int = 8080
    REDIS_URL: str = "redis://redis:6379/0"
    LITELLM_MODEL: str = "gpt-4o-mini"

    # Independent configurable NVIDIA NIM model roles
    STRUCTURE_MODEL: str = "nvidia/nemotron-3.5-super-vl-120b-a12b"
    CONFLICT_MODEL: str = "nvidia/nemotron-3.5-super-vl-120b-a12b"
    ANSWER_MODEL: str = "nvidia/nemotron-3.5-super-vl-120b-a12b"
    EMBEDDING_MODEL: str = "nvidia/nemotron-3.5-embed-1b"
    RERANK_MODEL: str = "nvidia/nemotron-3.5-rerank-1b"
    EMBEDDING_DIMENSION: int = Field(default=2048, ge=1)

    # NVIDIA NIM endpoints & auth
    NVIDIA_API_BASE_URL: str = "https://integrate.api.nvidia.com/v1"
    NVIDIA_RERANK_URL: str = (
        "https://ai.api.nvidia.com/v1/retrieval/nvidia/nemotron-3.5-rerank-1b/reranking"
    )
    NVIDIA_API_KEY: str = ""
    AI_INTERNAL_TOKEN: str = ""
    AI_ENABLED: bool = True

    # Vector & relational storage
    QDRANT_ENABLED: bool = True
    QDRANT_URL: str = "http://qdrant:6333"
    QDRANT_API_KEY: str = ""
    QDRANT_COLLECTION_NAME: str = "wikime_memories_v1_2048"
    POSTGRES_URL: str = ""
    UPLOAD_STORAGE_ROOT: str = "/var/lib/wikime/uploads"

    # Concurrency, timeouts & threshold budgets
    AI_MAX_CONCURRENT_PROVIDER_REQUESTS: int = Field(default=2, ge=1)
    WORKER_CONCURRENCY: int = Field(default=1, ge=1)
    KNOWLEDGE_WORKER_POLL_SECONDS: float = Field(default=2.0, ge=0.05)
    KNOWLEDGE_WORKER_IDLE_POLL_SECONDS: float = Field(default=360.0, ge=0.05)
    RERANK_RELEVANCE_THRESHOLD: float = Field(default=0.35, ge=0.0, le=1.0)
    MAX_EXTRACTED_CHARS: int = Field(default=200_000, ge=1)
    MAX_PDF_PAGES: int = Field(default=100, ge=1)

    NVIDIA_REQUEST_TIMEOUT_SECONDS: float = Field(default=60.0, gt=0.0)
    NVIDIA_MAX_RETRIES: int = Field(default=3, ge=0, le=10)
    EXTRACTION_TIMEOUT_SECONDS: float = Field(default=30.0, gt=0.0)
    EXTRACTION_MEMORY_LIMIT_BYTES: int = Field(default=512 * 1024 * 1024, ge=64 * 1024 * 1024)

    def model_roles(self) -> ModelRoleConfig:
        """Return immutable role-to-model mapping for Dependency Inversion."""
        return ModelRoleConfig(
            structure_model=self.STRUCTURE_MODEL,
            conflict_model=self.CONFLICT_MODEL,
            answer_model=self.ANSWER_MODEL,
            embedding_model=self.EMBEDDING_MODEL,
            rerank_model=self.RERANK_MODEL,
            embedding_dimension=self.EMBEDDING_DIMENSION,
        )


@lru_cache
def get_settings() -> Settings:
    return Settings()


settings = get_settings()
