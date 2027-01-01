import json
import uuid
from functools import lru_cache
from typing import Annotated, Any

from pydantic import Field, field_validator, model_validator
from pydantic_settings import BaseSettings, NoDecode, SettingsConfigDict

_ALLOWED_JWT_ALGORITHMS = frozenset({"HS256", "HS384", "HS512"})
_INSECURE_SECRET_MARKERS = (
    "changeme",
    "change-me",
    "change_me",
    "dev-secret",
    "dev_secret",
    "insecure",
    "placeholder",
)
_INSECURE_EXACT_SECRETS = frozenset(
    {
        "secret",
        "default",
        "password",
        "wikime-secret",
        "wikime_secret",
        "replace-with-strong-random-secret",
    }
)


class Settings(BaseSettings):
    """Application runtime configuration loaded from environment variables."""

    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        extra="ignore",
        case_sensitive=False,
    )

    PORT: int = 8000
    ENVIRONMENT: str = "production"
    POSTGRES_URL: str = ""
    JWT_SECRET: str = ""
    JWT_ALGORITHM: str = "HS256"
    ACCESS_TOKEN_TTL_MINUTES: int = Field(default=15, ge=1)
    REFRESH_TOKEN_TTL_DAYS: int = Field(default=14, ge=1)
    REFRESH_COOKIE_NAME: str = "wikime_refresh"
    REFRESH_COOKIE_PATH: str = "/api/v1/auth"
    COOKIE_SECURE: bool = True
    CORS_ALLOWED_ORIGINS: Annotated[list[str], NoDecode] = Field(
        default_factory=lambda: ["https://wikime.dev"]
    )
    LOGIN_MAX_ATTEMPTS: int = Field(default=5, ge=1)
    LOGIN_LOCKOUT_MINUTES: int = Field(default=15, ge=1)

    PUBLIC_WEB_URL: str = "https://wikime.dev"
    OAUTH_STATE_COOKIE_NAME: str = "wikime_oauth_state"
    OAUTH_STATE_TTL_SECONDS: int = Field(default=600, ge=60)
    OAUTH_EXCHANGE_CODE_TTL_SECONDS: int = Field(default=60, ge=10)

    RESEND_ENABLED: bool = False
    RESEND_API_KEY: str = ""
    RESEND_FROM_EMAIL: str = "WikiMe <no-reply@wikime.dev>"
    RESEND_WELCOME_FROM_EMAIL: str = "WikiMe <welcome-no-reply@wikime.dev>"
    RESEND_WEBHOOK_ENABLED: bool = False
    RESEND_WEBHOOK_SECRET: str = ""
    RESEND_WEBHOOK_TOLERANCE_SECONDS: int = Field(default=300, ge=30)

    OUTBOX_WORKER_POLL_SECONDS: float = Field(default=5.0, ge=0.5)
    OUTBOX_WORKER_IDLE_POLL_SECONDS: float = Field(default=360.0, ge=0.5)
    OUTBOX_DAILY_RECOVERY_HOUR_UTC: int = Field(default=3, ge=0, le=23)
    OUTBOX_RECONCILIATION_AGE_HOURS: int = Field(default=24, ge=1)
    OUTBOX_WORKER_BATCH_SIZE: int = Field(default=20, ge=1, le=200)
    OUTBOX_WORKER_LEASE_SECONDS: int = Field(default=60, ge=15)
    OUTBOX_MAX_ATTEMPTS: int = Field(default=5, ge=1, le=20)
    OUTBOX_BASE_BACKOFF_SECONDS: int = Field(default=30, ge=5)
    OUTBOX_MAX_BACKOFF_SECONDS: int = Field(default=3600, ge=60)
    OUTBOX_IDEMPOTENCY_TTL_HOURS: int = Field(default=24, ge=1)
    OUTBOX_METRICS_LOG_INTERVAL_SECONDS: int = Field(default=60, ge=5)

    SIGNUP_OTP_TTL_SECONDS: int = Field(default=600, ge=60)
    SIGNUP_RESEND_COOLDOWN_SECONDS: int = Field(default=60, ge=1)
    SIGNUP_MAX_VERIFY_ATTEMPTS: int = Field(default=5, ge=1)
    SIGNUP_DAILY_EMAIL_CAP: int = Field(default=10, ge=1)
    SIGNUP_DAILY_IP_CAP: int = Field(default=25, ge=1)

    GOOGLE_OAUTH_ENABLED: bool = False
    GOOGLE_CLIENT_ID: str = ""
    GOOGLE_CLIENT_SECRET: str = ""
    GOOGLE_REDIRECT_URI: str = "https://wikime.dev/api/v1/auth/oauth/google/callback"

    GITHUB_OAUTH_ENABLED: bool = False
    GITHUB_CLIENT_ID: str = ""
    GITHUB_CLIENT_SECRET: str = ""
    GITHUB_REDIRECT_URI: str = "https://wikime.dev/api/v1/auth/oauth/github/callback"

    AI_SERVICE_URL: str = "http://wikime-ai:8080"
    AI_INTERNAL_TOKEN: str = ""
    AI_REQUEST_TIMEOUT_SECONDS: float = Field(default=180.0, ge=1.0)
    AI_STREAM_TIMEOUT_SECONDS: float = Field(default=210.0, ge=5.0)
    AI_AUDIO_TIMEOUT_SECONDS: float = Field(default=60.0, ge=1.0)

    QDRANT_URL: str = "http://qdrant:6333"
    QDRANT_API_KEY: str = ""
    QDRANT_COLLECTION_NAME: str = "wikime_memories_v1_2048"
    EMBEDDING_DIMENSION: int = Field(default=2048, ge=1)

    UPLOAD_STORAGE_ROOT: str = "/var/lib/wikime/uploads"
    KNOWLEDGE_RAG_ENABLED: bool = True
    KNOWLEDGE_RAG_ALLOWED_EMAILS: str = ""

    # Knowledge Accuracy v2 feature gating & budgets (server-controlled only)
    KNOWLEDGE_ACCURACY_V2_ENABLED: bool = False
    KNOWLEDGE_ACCURACY_V2_ALLOWED_WORKSPACES: str = ""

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
    MAX_RERANK_CANDIDATES: int = Field(default=80, ge=1, le=1_000)
    MAX_EVIDENCE_PASSAGES: int = Field(default=12, ge=1, le=100)
    MAX_EVIDENCE_TOKENS: int = Field(default=10_000, ge=1, le=200_000)
    MAX_JSON_FORMAT_REPAIRS: int = Field(default=1, ge=0, le=5)
    MAX_ANSWER_SEMANTIC_REPAIRS: int = Field(default=1, ge=0, le=5)

    MAX_UPLOAD_FILES: int = Field(default=5, ge=1)
    MAX_UPLOAD_FILE_BYTES: int = Field(default=10485760, ge=1)
    MAX_UPLOAD_TOTAL_BYTES: int = Field(default=26214400, ge=1)
    MAX_PDF_PAGES: int = Field(default=100, ge=1)
    MAX_AUDIO_UPLOAD_BYTES: int = Field(default=10 * 1024 * 1024, ge=1024)

    REDIS_URL: str = ""
    REDIS_ENABLED: bool = True
    REDIS_WAKE_ENABLED: bool = True
    REDIS_SOCKET_TIMEOUT_SECONDS: float = Field(default=0.25, gt=0.0)
    CACHE_AUTH_CONTEXT_TTL_SECONDS: int = Field(default=60, ge=1)
    CACHE_IDENTITIES_TTL_SECONDS: int = Field(default=300, ge=1)
    CACHE_TOKEN_USAGE_TTL_SECONDS: int = Field(default=120, ge=1)
    CACHE_CONVERSATIONS_TTL_SECONDS: int = Field(default=60, ge=1)

    TOKEN_LIMIT_5H: int = Field(default=50_000, ge=1)
    TOKEN_LIMIT_WEEKLY: int = Field(default=500_000, ge=1)

    @field_validator("CORS_ALLOWED_ORIGINS", mode="before")
    @classmethod
    def _parse_cors_origins(cls, value: Any) -> list[str]:
        if isinstance(value, list):
            return [str(item).strip() for item in value if str(item).strip()]
        if isinstance(value, str):
            raw = value.strip()
            if not raw:
                return []
            if raw.startswith("["):
                parsed = json.loads(raw)
                if not isinstance(parsed, list):
                    raise ValueError("CORS_ALLOWED_ORIGINS JSON value must be a list")
                return [str(item).strip() for item in parsed if str(item).strip()]
            return [origin.strip() for origin in raw.split(",") if origin.strip()]
        raise ValueError(
            "CORS_ALLOWED_ORIGINS must be a list or comma-separated string"
        )

    @property
    def is_production(self) -> bool:
        return self.ENVIRONMENT.strip().lower() == "production"

    @property
    def is_resend_configured(self) -> bool:
        return bool(
            (self.RESEND_ENABLED or not self.is_production)
            and self.RESEND_API_KEY.strip()
            and self.RESEND_FROM_EMAIL.strip()
            and self.RESEND_WELCOME_FROM_EMAIL.strip()
        )

    @property
    def is_google_configured(self) -> bool:
        return bool(
            (self.GOOGLE_OAUTH_ENABLED or not self.is_production)
            and self.GOOGLE_CLIENT_ID.strip()
            and self.GOOGLE_CLIENT_SECRET.strip()
            and self.GOOGLE_REDIRECT_URI.strip()
        )

    @property
    def is_github_configured(self) -> bool:
        return bool(
            (self.GITHUB_OAUTH_ENABLED or not self.is_production)
            and self.GITHUB_CLIENT_ID.strip()
            and self.GITHUB_CLIENT_SECRET.strip()
            and self.GITHUB_REDIRECT_URI.strip()
        )

    @field_validator("KNOWLEDGE_ACCURACY_V2_ALLOWED_WORKSPACES", mode="after")
    @classmethod
    def _validate_accuracy_v2_allowed_workspaces(cls, value: str) -> str:
        _parse_workspace_uuid_allowlist(value)
        return value

    @model_validator(mode="after")
    def _validate_accuracy_v2_budgets(self) -> "Settings":
        _validate_v2_budget_consistency(self)
        return self

    @property
    def knowledge_allowed_email_set(self) -> frozenset[str]:
        return frozenset(
            item.strip().lower()
            for item in self.KNOWLEDGE_RAG_ALLOWED_EMAILS.split(",")
            if item.strip()
        )

    def is_knowledge_enabled_for_email(self, email: str | None) -> bool:
        """Evaluate master flag and optional comma-separated email allowlist."""
        if not self.KNOWLEDGE_RAG_ENABLED:
            return False
        allowlist = self.knowledge_allowed_email_set
        if not allowlist:
            return True
        if not email:
            return False
        return email.strip().lower() in allowlist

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


def _validate_v2_budget_consistency(cfg: Settings) -> None:
    if cfg.CHUNK_TARGET_TOKENS > cfg.CHUNK_HARD_MAX_TOKENS:
        raise ValueError("CHUNK_TARGET_TOKENS must be <= CHUNK_HARD_MAX_TOKENS.")
    if cfg.CHUNK_OVERLAP_TOKENS >= cfg.CHUNK_TARGET_TOKENS:
        raise ValueError("CHUNK_OVERLAP_TOKENS must be < CHUNK_TARGET_TOKENS.")
    if cfg.MAX_EVIDENCE_PASSAGES > cfg.MAX_RERANK_CANDIDATES:
        raise ValueError("MAX_EVIDENCE_PASSAGES must be <= MAX_RERANK_CANDIDATES.")


def _is_insecure_or_placeholder(value: str) -> bool:
    lowered = value.strip().lower()
    return lowered in _INSECURE_EXACT_SECRETS or any(
        marker in lowered for marker in _INSECURE_SECRET_MARKERS
    )


def validate_runtime_settings(cfg: Settings) -> None:
    """Validate security-critical settings before serving traffic."""
    _parse_workspace_uuid_allowlist(cfg.KNOWLEDGE_ACCURACY_V2_ALLOWED_WORKSPACES)
    _validate_v2_budget_consistency(cfg)

    if cfg.JWT_ALGORITHM not in _ALLOWED_JWT_ALGORITHMS:
        raise ValueError(
            f"Unsupported JWT_ALGORITHM '{cfg.JWT_ALGORITHM}'. "
            f"Allowed: {sorted(_ALLOWED_JWT_ALGORITHMS)}"
        )

    if cfg.is_production:
        if not cfg.POSTGRES_URL.strip():
            raise ValueError("POSTGRES_URL must be configured in production.")

        secret = cfg.JWT_SECRET.strip()
        if len(secret) < 32:
            raise ValueError(
                "JWT_SECRET must be at least 32 characters in production."
            )
        if _is_insecure_or_placeholder(secret):
            raise ValueError(
                "JWT_SECRET must not use an insecure default in production."
            )

        if not cfg.PUBLIC_WEB_URL.strip().startswith("https://"):
            raise ValueError("PUBLIC_WEB_URL must start with 'https://' in production.")

        if cfg.RESEND_ENABLED:
            resend_api_key = cfg.RESEND_API_KEY.strip()
            if not resend_api_key or _is_insecure_or_placeholder(resend_api_key):
                raise ValueError(
                    "RESEND_API_KEY must be configured without placeholder values "
                    "when RESEND_ENABLED is true in production."
                )
            resend_from = cfg.RESEND_FROM_EMAIL.strip()
            if not resend_from or "@" not in resend_from:
                raise ValueError(
                    "RESEND_FROM_EMAIL must contain a valid '@' email address "
                    "when RESEND_ENABLED is true in production."
                )
            resend_welcome_from = cfg.RESEND_WELCOME_FROM_EMAIL.strip()
            if not resend_welcome_from or "@" not in resend_welcome_from:
                raise ValueError(
                    "RESEND_WELCOME_FROM_EMAIL must contain a valid '@' email address "
                    "when RESEND_ENABLED is true in production."
                )

        google_id = cfg.GOOGLE_CLIENT_ID.strip()
        google_secret = cfg.GOOGLE_CLIENT_SECRET.strip()
        google_redirect = cfg.GOOGLE_REDIRECT_URI.strip()
        if cfg.GOOGLE_OAUTH_ENABLED or (bool(google_id) != bool(google_secret)):
            if not google_id or _is_insecure_or_placeholder(google_id):
                raise ValueError(
                    "GOOGLE_CLIENT_ID must be configured without placeholder values "
                    "in production when Google OAuth is enabled."
                )
            if not google_secret or _is_insecure_or_placeholder(google_secret):
                raise ValueError(
                    "GOOGLE_CLIENT_SECRET must be configured without placeholder values "
                    "in production when Google OAuth is enabled."
                )
            if (
                not google_redirect
                or _is_insecure_or_placeholder(google_redirect)
                or not google_redirect.startswith("https://")
            ):
                raise ValueError(
                    "GOOGLE_REDIRECT_URI must start with 'https://' and not contain "
                    "placeholder values in production when Google OAuth is enabled."
                )

        github_id = cfg.GITHUB_CLIENT_ID.strip()
        github_secret = cfg.GITHUB_CLIENT_SECRET.strip()
        github_redirect = cfg.GITHUB_REDIRECT_URI.strip()
        if cfg.GITHUB_OAUTH_ENABLED or (bool(github_id) != bool(github_secret)):
            if not github_id or _is_insecure_or_placeholder(github_id):
                raise ValueError(
                    "GITHUB_CLIENT_ID must be configured without placeholder values "
                    "in production when GitHub OAuth is enabled."
                )
            if not github_secret or _is_insecure_or_placeholder(github_secret):
                raise ValueError(
                    "GITHUB_CLIENT_SECRET must be configured without placeholder values "
                    "in production when GitHub OAuth is enabled."
                )
            if (
                not github_redirect
                or _is_insecure_or_placeholder(github_redirect)
                or not github_redirect.startswith("https://")
            ):
                raise ValueError(
                    "GITHUB_REDIRECT_URI must start with 'https://' and not contain "
                    "placeholder values in production when GitHub OAuth is enabled."
                )


@lru_cache
def get_settings() -> Settings:
    return Settings()


settings = get_settings()
