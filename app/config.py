"""Application settings, loaded from environment variables (or a .env file)."""
from functools import lru_cache

from pydantic import field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", extra="ignore")

    app_name: str = "InsightPilot – AI Business Analytics Agent"
    environment: str = "development"

    database_url: str = "postgresql+psycopg://bi:bi@localhost:5432/bi"
    redis_url: str = "redis://localhost:6379/0"

    # LLM: gemini | openai | anthropic | offline
    llm_provider: str = "gemini"
    llm_model: str = "gemini-3.8-flash"
    llm_temperature: float = 0.0
    llm_timeout_s: float = 30.0
    llm_max_retries: int = 1
    google_api_key: str | None = None
    openai_api_key: str | None = None
    anthropic_api_key: str | None = None

    embedding_model: str = "gemini-embedding-001"
    embedding_dim: int = 768

    cache_ttl_seconds: int = 900
    session_ttl_seconds: int = 60 * 60 * 24
    sql_row_limit: int = 500
    sql_timeout_ms: int = 8000
    max_sql_attempts: int = 3
    rag_top_k: int = 4

    # Optional shared secret for write endpoints (document upload). Empty = open.
    api_key: str | None = None
    ask_rate_limit_per_minute: int = 20
    cors_origins: str = "*"
    seed_on_startup: bool = True

    @field_validator("database_url")
    @classmethod
    def _normalise_db_url(cls, v: str) -> str:
        # PaaS providers hand out postgres:// URLs; SQLAlchemy needs the driver name.
        if v.startswith("postgres://"):
            v = "postgresql://" + v[len("postgres://"):]
        if v.startswith("postgresql://"):
            v = "postgresql+psycopg://" + v[len("postgresql://"):]
        return v

    @property
    def llm_enabled(self) -> bool:
        p = self.llm_provider.lower()
        return (
            (p == "gemini" and bool(self.google_api_key))
            or (p == "openai" and bool(self.openai_api_key))
            or (p == "anthropic" and bool(self.anthropic_api_key))
        )


@lru_cache
def get_settings() -> Settings:
    return Settings()
