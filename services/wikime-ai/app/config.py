from __future__ import annotations

import hashlib
import uuid
from dataclasses import dataclass
from functools import lru_cache
from typing import TYPE_CHECKING, Literal

from pydantic import Field, field_validator, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

if TYPE_CHECKING:
    from wikime_db.embedding_fingerprint import EmbeddingFingerprint


@dataclass(frozen=True)
class ModelRoleConfig:
    """Decoupled model configuration across AI pipeline roles."""

    structure_model: str
    conflict_model: str
    answer_model: str
    embedding_model: str
    rerank_model: str
    embedding_dimension: int
    query_model: str = ""
    verify_model: str = ""
    asr_model: str = ""


@dataclass(frozen=True)
class RerankScoringConfig:
    """Immutable versioned reranker scoring and threshold configuration."""

    provider: str
    model: str
    model_version: str
    scoring_method: str
    threshold_version: str
    threshold: float
    candidate_cap: int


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
    REDIS_WAKE_ENABLED: bool = True
    KNOWLEDGE_DAILY_RECOVERY_HOUR_UTC: int = Field(default=3, ge=0, le=23)
    LITELLM_MODEL: str = "gpt-4o-mini"

    # Independent configurable NVIDIA NIM model roles
    STRUCTURE_MODEL: str = "nvidia/nemotron-3.5-super-vl-120b-a12b"
    CONFLICT_MODEL: str = "nvidia/nemotron-3.5-super-vl-120b-a12b"
    QUERY_MODEL: str = ""
    ANSWER_MODEL: str = "nvidia/nemotron-3.5-super-vl-120b-a12b"
    EVERYDAY_MODEL: str = "nvidia/nemotron-3.5-lightning-30b-a3b"
    REASONING_MODEL: str = "nvidia/nemotron-3.5-super-vl-120b-a12b"
    INTENT_CLASSIFIER_MODEL: str = "nvidia/nemotron-3.5-lightning-30b-a3b"
    VERIFY_MODEL: str = ""
    EMBEDDING_PROVIDER: Literal["nvidia-nim", "cloudflare", "modal-qwen3"] = "nvidia-nim"
    RERANK_PROVIDER: Literal["nvidia-nim", "cloudflare", "modal-qwen3"] = "nvidia-nim"
    EMBEDDING_MODEL: str = "nvidia/nemotron-3.5-embed-1b"
    RERANK_MODEL: str = "nvidia/nemotron-3.5-rerank-1b"
    RERANK_SCORE_FORMAT: Literal["auto", "logit", "probability"] = "logit"
    ASR_MODEL: str = "nvidia/nemotron-3-nano-omni-30b-a3b-reasoning"
    ASR_LANGUAGE: str = ""
    EMBEDDING_DIMENSION: int = Field(default=2048, ge=1)

    # Cloudflare Workers AI endpoints & auth (optional free-tier retrieval provider)
    CLOUDFLARE_API_BASE_URL: str = "https://api.cloudflare.com/client/v4"
    CLOUDFLARE_ACCOUNT_ID: str = ""
    CLOUDFLARE_API_TOKEN: str = ""
    CLOUDFLARE_REQUEST_TIMEOUT_SECONDS: float = Field(default=30.0, gt=0.0)

    # Modal self-hosted Qwen3 embedding & reranking endpoints
    EMBEDDING_API_BASE_URL: str = ""
    EMBEDDING_API_KEY: str = ""
    EMBEDDING_MODEL_VERSION: str = ""
    EMBEDDING_QUERY_INSTRUCTION: str = (
        "Given a search query, retrieve relevant passages that answer the query"
    )
    EMBEDDING_REQUEST_TIMEOUT_SECONDS: float = Field(default=150.0, gt=0.0)
    EMBEDDING_MAX_BATCH_SIZE: int = Field(default=32, ge=1, le=100)
    RERANK_API_BASE_URL: str = ""
    RERANK_API_KEY: str = ""
    RERANK_MODEL_VERSION: str = ""
    RERANK_QUERY_INSTRUCTION: str = (
        "Given a web search query, retrieve relevant passages that answer the query"
    )
    RERANK_REQUEST_TIMEOUT_SECONDS: float = Field(default=150.0, gt=0.0)
    RERANK_SCORING_METHOD: str = "yes_no_logit_diff_v1"
    RERANK_THRESHOLD_VERSION: str = "uncalibrated-v1"
    RERANK_PREWARM_ENABLED: bool = True
    RERANK_PREWARM_TIMEOUT_SECONDS: float = Field(default=90.0, gt=0.0)

    # NVIDIA NIM endpoints & auth
    NVIDIA_API_BASE_URL: str = "https://integrate.api.nvidia.com/v1"
    NVIDIA_RERANK_URL: str = (
        "https://ai.api.nvidia.com/v1/retrieval/nvidia/nemotron-3.5-rerank-1b/reranking"
    )
    NVIDIA_ASR_URL: str = "https://integrate.api.nvidia.com/v1/chat/completions"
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
    WORKER_MAX_CONCURRENT_PROVIDER_REQUESTS: int = Field(default=1, ge=1, le=64)
    WORKER_CONCURRENCY: int = Field(default=1, ge=1)
    MAX_ACTIVE_WORKER_TASKS: int = Field(default=1, ge=1, le=64)
    WORKER_JOB_DEADLINE_SECONDS: float = Field(default=300.0, gt=0.0)
    ENRICH_CONCURRENCY: int = Field(default=4, ge=1, le=16)
    ENRICH_MODEL: str = ""
    ENRICH_DEADLINE_BUFFER_SECONDS: float = Field(default=30.0, ge=0.0)
    KNOWLEDGE_WORKER_POLL_SECONDS: float = Field(default=2.0, ge=0.05)
    KNOWLEDGE_WORKER_IDLE_POLL_SECONDS: float = Field(default=360.0, ge=0.05)
    RERANK_RELEVANCE_THRESHOLD: float = Field(default=0.35, ge=0.0, le=1.0)
    MAX_EXTRACTED_CHARS: int = Field(default=200_000, ge=1, le=10_000_000)
    MAX_PDF_PAGES: int = Field(default=100, ge=1)
    MAX_AUDIO_UPLOAD_BYTES: int = Field(default=10 * 1024 * 1024, ge=1024)

    # Knowledge Accuracy v2 feature gating & budgets (server-controlled only)
    KNOWLEDGE_ACCURACY_V2_ENABLED: bool = False
    KNOWLEDGE_ACCURACY_V2_ALLOWED_WORKSPACES: str = ""
    KNOWLEDGE_FIRST_ENABLED: bool = True
    KNOWLEDGE_DETERMINISTIC_INGEST_ENABLED: bool = True
    ASSISTANT_PIPELINE_ENABLED: bool = False
    DOCLING_ENABLED: bool = False
    QUERY_PLANNER_MODE: Literal["off", "conditional"] = "conditional"
    RERANK_CANDIDATE_POOL_SIZE: int = Field(default=30, ge=1, le=200)
    MAX_EVIDENCE_SECTIONS: int = Field(default=8, ge=1, le=40)
    V2_TELEMETRY_ENABLED: bool = True
    V2_DIAGNOSTIC_LOGGING_ENABLED: bool = True
    ENABLE_SECTION_SUMMARIES: bool = False
    INTERRUPTED_BUILD_GRACE_SECONDS: float = Field(default=300.0, gt=0.0)
    ALLOW_FAKE_EMBEDDER: bool = False

    MAX_SOURCE_CHARS: int = Field(default=200_000, ge=1, le=10_000_000)
    CHUNK_TARGET_TOKENS: int = Field(default=400, ge=1, le=8_192)
    CHUNK_HARD_MAX_TOKENS: int = Field(default=600, ge=1, le=16_384)
    CHUNK_OVERLAP_TOKENS: int = Field(default=50, ge=0, le=4_096)
    MAX_SUBQUESTIONS: int = Field(default=3, ge=1, le=20)
    MAX_RETRIEVAL_VARIANTS: int = Field(default=4, ge=1, le=20)
    MAX_CORRECTIVE_ROUNDS: int = Field(default=1, ge=0, le=5)
    MAX_CORRECTIVE_QUERIES: int = Field(default=2, ge=1, le=20)
    DENSE_CANDIDATES_PER_VARIANT: int = Field(default=40, ge=1, le=500)
    LEXICAL_CANDIDATES_PER_VARIANT: int = Field(default=40, ge=1, le=500)
    IDENTIFIER_CANDIDATES_PER_VARIANT: int = Field(default=20, ge=1, le=500)
    SUMMARY_CANDIDATES_PER_VARIANT: int = Field(default=5, ge=1, le=100)
    CHILD_CANDIDATES_PER_SUMMARY: int = Field(default=8, ge=1, le=100)
    RRF_K: int = Field(default=60, ge=1, le=1_000)
    MAX_RERANK_CANDIDATES: int = Field(default=50, ge=1, le=1_000)
    MAX_EVIDENCE_PASSAGES: int = Field(default=12, ge=1, le=100)
    MAX_EVIDENCE_TOKENS: int = Field(default=10_000, ge=1, le=200_000)
    MAX_JSON_FORMAT_REPAIRS: int = Field(default=1, ge=0, le=5)
    MAX_ANSWER_SEMANTIC_REPAIRS: int = Field(default=1, ge=0, le=5)

    NVIDIA_REQUEST_TIMEOUT_SECONDS: float = Field(default=60.0, gt=0.0)
    NVIDIA_MAX_RETRIES: int = Field(default=3, ge=0, le=10)
    EXTRACTION_TIMEOUT_SECONDS: float = Field(default=30.0, gt=0.0)
    EXTRACTION_MEMORY_LIMIT_BYTES: int = Field(default=512 * 1024 * 1024, ge=64 * 1024 * 1024)

    @field_validator("KNOWLEDGE_ACCURACY_V2_ALLOWED_WORKSPACES", mode="after")
    @classmethod
    def _validate_accuracy_v2_allowed_workspaces(cls, value: str) -> str:
        _parse_workspace_uuid_allowlist(value)
        return value

    @model_validator(mode="after")
    def _validate_accuracy_v2_budgets(self) -> Settings:
        fields_set = self.model_fields_set
        if "MAX_SOURCE_CHARS" in fields_set and "MAX_EXTRACTED_CHARS" not in fields_set:
            self.MAX_EXTRACTED_CHARS = self.MAX_SOURCE_CHARS
        elif "MAX_EXTRACTED_CHARS" in fields_set and "MAX_SOURCE_CHARS" not in fields_set:
            self.MAX_SOURCE_CHARS = self.MAX_EXTRACTED_CHARS
        elif (
            "MAX_SOURCE_CHARS" in fields_set
            and "MAX_EXTRACTED_CHARS" in fields_set
            and self.MAX_SOURCE_CHARS != self.MAX_EXTRACTED_CHARS
        ):
            raise ValueError(
                "MAX_SOURCE_CHARS and MAX_EXTRACTED_CHARS must match when both are configured."
            )

        if self.CHUNK_TARGET_TOKENS > self.CHUNK_HARD_MAX_TOKENS:
            raise ValueError("CHUNK_TARGET_TOKENS must be <= CHUNK_HARD_MAX_TOKENS.")
        if self.CHUNK_OVERLAP_TOKENS >= self.CHUNK_TARGET_TOKENS:
            raise ValueError("CHUNK_OVERLAP_TOKENS must be < CHUNK_TARGET_TOKENS.")
        if self.MAX_EVIDENCE_PASSAGES > self.MAX_RERANK_CANDIDATES:
            raise ValueError("MAX_EVIDENCE_PASSAGES must be <= MAX_RERANK_CANDIDATES.")

        self.QUERY_MODEL = self.QUERY_MODEL.strip() or self.ANSWER_MODEL
        self.VERIFY_MODEL = self.VERIFY_MODEL.strip() or self.ANSWER_MODEL
        return self

    @property
    def resolved_query_model(self) -> str:
        return self.QUERY_MODEL.strip() or self.ANSWER_MODEL

    @property
    def resolved_verify_model(self) -> str:
        return self.VERIFY_MODEL.strip() or self.ANSWER_MODEL

    @property
    def knowledge_accuracy_v2_allowed_workspace_set(self) -> frozenset[uuid.UUID]:
        return _parse_workspace_uuid_allowlist(self.KNOWLEDGE_ACCURACY_V2_ALLOWED_WORKSPACES)

    def is_accuracy_v2_enabled_for_workspace(
        self, workspace_id: uuid.UUID | str | None
    ) -> bool:
        """Evaluate v2 master flag and server-controlled workspace UUID allowlist."""
        if not self.KNOWLEDGE_ACCURACY_V2_ENABLED:
            return False
        if workspace_id is None:
            return False
        if isinstance(workspace_id, uuid.UUID):
            parsed_workspace_id = workspace_id
        else:
            raw = str(workspace_id).strip()
            if not raw:
                return False
            try:
                parsed_workspace_id = uuid.UUID(raw)
            except ValueError:
                return False
        allowlist = self.knowledge_accuracy_v2_allowed_workspace_set
        if not allowlist:
            return True
        return parsed_workspace_id in allowlist

    def model_roles(self) -> ModelRoleConfig:
        """Return immutable role-to-model mapping for Dependency Inversion."""
        return ModelRoleConfig(
            structure_model=self.STRUCTURE_MODEL,
            conflict_model=self.CONFLICT_MODEL,
            answer_model=self.ANSWER_MODEL,
            embedding_model=self.EMBEDDING_MODEL,
            rerank_model=self.RERANK_MODEL,
            embedding_dimension=self.EMBEDDING_DIMENSION,
            query_model=self.resolved_query_model,
            verify_model=self.resolved_verify_model,
            asr_model=self.ASR_MODEL,
        )


def _parse_workspace_uuid_allowlist(raw_value: str) -> frozenset[uuid.UUID]:
    parsed: list[uuid.UUID] = []
    for raw_item in raw_value.split(","):
        token = raw_item.strip()
        if not token:
            continue
        try:
            parsed.append(uuid.UUID(token))
        except ValueError as exc:
            raise ValueError(
                f"KNOWLEDGE_ACCURACY_V2_ALLOWED_WORKSPACES contains invalid UUID: {token!r}"
            ) from exc
    return frozenset(parsed)


@lru_cache
def get_settings() -> Settings:
    return Settings()


settings = get_settings()


def embedding_fingerprint_from_settings(
    cfg: Settings | None = None,
    *,
    provider: str | None = None,
    model: str | None = None,
    model_version: str | None = None,
    dimension: int | None = None,
    passage_input_type: str = "passage",
    query_input_type: str = "query",
    normalization: str = "l2",
) -> EmbeddingFingerprint:
    """Build an EmbeddingFingerprint from Settings with optional field overrides."""
    from wikime_db.embedding_fingerprint import EmbeddingFingerprint

    resolved_cfg = cfg if cfg is not None else settings
    resolved_provider = (provider or resolved_cfg.EMBEDDING_PROVIDER).strip()
    resolved_model = (model or resolved_cfg.EMBEDDING_MODEL).strip()
    if resolved_provider == "modal-qwen3":
        resolved_version = (
            (model_version or "").strip()
            or resolved_cfg.EMBEDDING_MODEL_VERSION.strip()
            or resolved_model
        )
        instr_hash = hashlib.sha256(
            resolved_cfg.EMBEDDING_QUERY_INSTRUCTION.strip().encode("utf-8")
        ).hexdigest()[:12]
        resolved_query_input_type = f"{query_input_type}:instr={instr_hash}"
    else:
        resolved_version = (model_version or resolved_model).strip()
        resolved_query_input_type = query_input_type
    resolved_dim = int(
        dimension if dimension is not None else resolved_cfg.EMBEDDING_DIMENSION
    )
    return EmbeddingFingerprint(
        provider=resolved_provider,
        model=resolved_model,
        model_version=resolved_version,
        dimension=resolved_dim,
        passage_input_type=passage_input_type,
        query_input_type=resolved_query_input_type,
        normalization=normalization,
    )


def rerank_scoring_config_from_settings(
    cfg: Settings | None = None,
) -> RerankScoringConfig:
    """Build immutable versioned rerank scoring configuration from Settings."""
    resolved_cfg = cfg if cfg is not None else settings
    resolved_model = resolved_cfg.RERANK_MODEL.strip()
    return RerankScoringConfig(
        provider=resolved_cfg.RERANK_PROVIDER.strip(),
        model=resolved_model,
        model_version=resolved_cfg.RERANK_MODEL_VERSION.strip() or resolved_model,
        scoring_method=resolved_cfg.RERANK_SCORING_METHOD.strip(),
        threshold_version=resolved_cfg.RERANK_THRESHOLD_VERSION.strip(),
        threshold=float(resolved_cfg.RERANK_RELEVANCE_THRESHOLD),
        candidate_cap=int(resolved_cfg.MAX_RERANK_CANDIDATES),
    )
