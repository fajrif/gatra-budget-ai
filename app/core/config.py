from functools import lru_cache
from pathlib import Path
from typing import Literal

from pydantic import SecretStr
from pydantic_settings import BaseSettings, SettingsConfigDict

Effort = Literal["low", "medium", "high", "xhigh", "max"]


class Settings(BaseSettings):
    app_env: str = "local"
    app_name: str = "gatra-budget-ai"
    log_level: str = "INFO"

    # Anthropic. Empty key: the SDK resolves credentials itself (e.g. `ant auth login`).
    anthropic_api_key: SecretStr | None = None
    llm_model: str = "claude-opus-5-5"
    llm_effort_chat: Effort = "medium"
    llm_effort_mapping: Effort = "high"
    llm_max_tokens: int = 16000
    llm_max_rounds: int = 15
    llm_timeout_seconds: float = 600
    # Server-side refusal fallback (beta server-side-fallback-2026-07-01, fallbacks="default").
    llm_fallbacks_enabled: bool = True

    # Auth: must equal the backend's JWT_SECRET (HS256).
    jwt_secret: SecretStr = SecretStr("")

    # Go backend, called with the user's own token.
    backend_base_url: str = "http://localhost:8080"
    backend_timeout_seconds: float = 30

    # gatra_budget_ai (role gatra_agent, read/write, Alembic).
    ai_database_url: str = "postgresql+psycopg://gatra_agent@localhost:5432/gatra_budget_ai"
    # Transaction database through the ai_ro views (role gatra_agent_ro). Admin SQL tool only.
    ai_readonly_database_url: str | None = None

    ai_data_dir: Path = Path("data")
    ai_max_upload_mb: int = 10
    # Tokens (input + output + cache writes) per user per day; 0 disables the quota.
    ai_daily_token_limit: int = 2_000_000
    # A turn that has not finished after this long is considered abandoned.
    ai_turn_timeout_minutes: int = 15

    retention_conversation_days: int = 180
    retention_file_days: int = 7
    retention_interval_minutes: int = 360

    model_config = SettingsConfigDict(env_file=".env", env_file_encoding="utf-8", extra="ignore")

    @property
    def max_upload_bytes(self) -> int:
        return self.ai_max_upload_mb * 1024 * 1024


@lru_cache
def get_settings() -> Settings:
    return Settings()


settings = get_settings()
