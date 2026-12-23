from pathlib import Path

import pytest
from pydantic import SecretStr, ValidationError

from app.core.config import Settings, get_settings


@pytest.fixture(autouse=True)
def empty_cwd(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """Run every test in an empty folder: env_file=".env" is relative, so no .env is found."""
    monkeypatch.chdir(tmp_path)
    return tmp_path


def load_settings() -> Settings:
    """A fresh Settings from the environment (get_settings() would return the cached one)."""
    return Settings()  # pyright: ignore[reportCallIssue]


def test_defaults() -> None:
    s = load_settings()
    assert s.app_name == "gatra-budget-ai"
    assert s.log_level == "INFO"
    assert s.anthropic_api_key is None
    assert s.max_upload_bytes == 10 * 1024 * 1024


def test_env_var_overrides_default(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("APP_NAME", "from-env")
    assert load_settings().app_name == "from-env"


def test_init_argument_beats_env_var(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("APP_NAME", "from-env")
    s = Settings(app_name="from-init", jwt_secret=SecretStr("test-secret"))
    assert s.app_name == "from-init"


def test_log_level_is_case_insensitive(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("LOG_LEVEL", "debug")
    assert load_settings().log_level == "DEBUG"


def test_invalid_log_level_is_rejected(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("LOG_LEVEL", "verbose")
    with pytest.raises(ValidationError):
        load_settings()


def test_jwt_secret_is_required(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("JWT_SECRET", raising=False)
    with pytest.raises(ValidationError) as exc:
        load_settings()
    assert [e["loc"] for e in exc.value.errors()] == [("jwt_secret",)]


def test_env_file_is_read_and_empty_values_are_ignored(empty_cwd: Path) -> None:
    (empty_cwd / ".env").write_text("ANTHROPIC_API_KEY=\nAPP_NAME=from-file\n")
    s = load_settings()
    assert s.anthropic_api_key is None
    assert s.app_name == "from-file"


def test_secrets_are_masked(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("JWT_SECRET", "super-secret")
    s = load_settings()
    assert "super-secret" not in repr(s)
    assert s.jwt_secret.get_secret_value() == "super-secret"


def test_get_settings_returns_one_cached_object() -> None:
    assert get_settings() is get_settings()
