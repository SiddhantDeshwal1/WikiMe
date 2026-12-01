import json
from functools import lru_cache
from typing import Annotated, Any

from pydantic import Field, field_validator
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


def validate_runtime_settings(cfg: Settings) -> None:
    """Validate security-critical settings before serving traffic."""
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
        lowered = secret.lower()
        if lowered in _INSECURE_EXACT_SECRETS or any(
            marker in lowered for marker in _INSECURE_SECRET_MARKERS
        ):
            raise ValueError(
                "JWT_SECRET must not use an insecure default in production."
            )


@lru_cache
def get_settings() -> Settings:
    return Settings()


settings = get_settings()
