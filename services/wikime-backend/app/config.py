from functools import lru_cache
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        extra="ignore",
        case_sensitive=False,
    )

    PORT: int = 8000
    POSTGRES_URL: str = "postgresql://wikime_dev:wikime_dev_secret@postgres:5432/wikime"
    REDIS_URL: str = "redis://redis:6379/0"
    QDRANT_URL: str = "http://qdrant:6333"
    AI_SERVICE_URL: str = "http://wikime-ai:8080"


@lru_cache()
def get_settings() -> Settings:
    return Settings()


settings = get_settings()
