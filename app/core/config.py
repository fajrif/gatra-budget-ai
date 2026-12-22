from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    app_env: str = "local"
    app_name: str = "gatra-budget-ai"
    log_level: str = "INFO"

    llm_provider: str = "openai"
    llm_api_key: str = ""
    llm_model: str = "gpt-4o-mini"
    llm_base_url: str = ""
    llm_fallback_model: str = "gpt-4o-mini"
    llm_timeout_seconds: int = 30
    llm_max_output_tokens: int = 800

    database_url: str = "postgresql+psycopg://agent:agent@localhost:5432/gatra_budget_db"
    redis_url: str = "redis://localhost:6379/0"

    model_config = SettingsConfigDict(env_file=".env", env_file_encoding="utf-8", extra="ignore")


settings = Settings()
