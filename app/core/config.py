from functools import lru_cache
from pathlib import Path
from typing import Annotated, Literal

from fastapi import Depends
from pydantic import Field, SecretStr, field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

LogLevel = Literal["DEBUG", "INFO", "WARNING", "ERROR", "CRITICAL"]
Effort = Literal["low", "medium", "high", "xhigh", "max"]


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=".env", env_file_encoding="utf-8", env_ignore_empty=True, extra="ignore"
    )

    # App
    app_env: Literal["local", "test", "production"] = "local"
    app_name: str = "gatra-budget-ai"
    log_level: LogLevel = "INFO"

    # Anthropic. None: the SDK resolves credentials itself (Segmen 10).
    anthropic_api_key: SecretStr | None = None
    llm_model: str = "claude-haiku-5-5"
    llm_effort: Effort = "low"

    # Auth: must equal the backend's JWT_SECRET (HS256). Required, no default.
    jwt_secret: SecretStr = Field(min_length=1)

    # Go backend, called with the user's own token.
    backend_base_url: str = "http://localhost:8080"
    backend_timeout_seconds: float = Field(default=30, gt=0)

    # Databases. SecretStr because the URLs carry passwords.
    ai_database_url: SecretStr = SecretStr(
        "postgresql+psycopg://gatra_agent@localhost:5432/gatra_budget_ai"
    )
    ai_readonly_database_url: SecretStr | None = None
    test_ai_database_url: SecretStr | None = None

    # Uploaded files.
    ai_data_dir: Path = Path("data")
    ai_max_upload_mb: int = Field(default=10, gt=0)
    ai_file_ttl_days: int = Field(default=7, gt=0)  # then the file can no longer be used

    # Tokens one user may use per day (WIB): input, cache writes and output; cache reads are
    # not counted. 0: no limit.
    ai_daily_token_limit: int = Field(default=1_000_000, ge=0)
    # Retention: conversations idle this long are deleted, with their files and jobs.
    ai_chat_retention_days: int = Field(default=180, gt=0)
    # How often the retention task runs; the first run is one interval after startup.
    # 0: it does not run (then run `python -m app.retention` some other way).
    ai_retention_interval_hours: float = Field(default=24, ge=0)

    @field_validator("log_level", mode="before")
    @classmethod
    def _uppercase_log_level(cls, value: object) -> object:
        return value.upper() if isinstance(value, str) else value

    @property
    def max_upload_bytes(self) -> int:
        return self.ai_max_upload_mb * 1024 * 1024


@lru_cache
def get_settings() -> Settings:
    # Pyright only sees the class fields, not that pydantic-settings fills jwt_secret
    # from the environment, so it reports the missing argument. The check runs at startup.
    return Settings()  # pyright: ignore[reportCallIssue]


SettingsDep = Annotated[Settings, Depends(get_settings)]
