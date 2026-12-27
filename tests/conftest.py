import os
from collections.abc import AsyncIterator, Iterator
from pathlib import Path

import httpx2
import pytest
from alembic import command
from alembic.config import Config
from anthropic import AsyncAnthropic
from asgi_lifespan import LifespanManager
from fastapi.testclient import TestClient
from pydantic import SecretStr
from sqlalchemy import make_url, text
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession

from app.clients.backend import BackendClient, get_backend_client
from app.core.config import Settings, get_settings
from app.db.engine import create_engine, create_session_factory
from app.db.readonly import ReadOnlyDB, get_readonly_db
from app.llm.client import get_anthropic
from app.models import Base
from tests.auth import SECRET, bearer, make_token
from tests.fake_backend import FakeBackend
from tests.fake_claude import FakeClaude
from tests.fake_readonly import FakeReadOnlyDB
from tests.import_setup import conversation, ctx, source  # noqa: F401 (fixtures)

# Tests must not depend on the developer's .env. Environment variables beat .env,
# so these values win during pytest even when .env holds other ones.
os.environ.setdefault("APP_ENV", "test")
os.environ.setdefault("JWT_SECRET", "test-secret")
os.environ.setdefault("LLM_MODEL", "claude-haiku-5-5")
os.environ.setdefault("LLM_EFFORT", "low")
# No retention sweeps in the background of a test; tests/test_retention.py runs them itself.
os.environ.setdefault("AI_RETENTION_INTERVAL_HOURS", "0")

ALEMBIC_INI = Path(__file__).resolve().parent.parent / "alembic.ini"
TABLES = ", ".join(table.name for table in Base.metadata.sorted_tables)


@pytest.fixture
def client() -> Iterator[TestClient]:
    """The real app, with the test secret. `with` runs startup and shutdown (lifespan)."""
    # Imported here, not at the top: app.main calls get_settings() on import, which must
    # happen after the os.environ defaults above, or the cached Settings come from .env.
    from app.main import app

    app.dependency_overrides[get_settings] = lambda: Settings(jwt_secret=SecretStr(SECRET))
    with TestClient(app) as client:
        yield client
    app.dependency_overrides.clear()


@pytest.fixture(scope="session")
def test_database_url() -> str:
    url = Settings().test_ai_database_url  # pyright: ignore[reportCallIssue]
    if url is None:
        pytest.skip("TEST_AI_DATABASE_URL is not set")
    raw_url = url.get_secret_value()
    # The fixtures below delete data: refuse anything that is not a *_test database.
    database = make_url(raw_url).database or ""
    if not database.endswith("_test"):
        pytest.fail(f"TEST_AI_DATABASE_URL must point at a *_test database, not {database!r}")
    return raw_url


@pytest.fixture(scope="session")
def alembic_config(test_database_url: str) -> Config:
    """Alembic aimed at the test database, migrated from empty to head once per run."""
    config = Config(ALEMBIC_INI)
    config.set_main_option("sqlalchemy.url", test_database_url.replace("%", "%%"))
    # A sync fixture on purpose: env.py calls asyncio.run(), which cannot run inside
    # the event loop of an async test or fixture.
    command.downgrade(config, "base")
    command.upgrade(config, "head")
    return config


@pytest.fixture
async def db_engine(test_database_url: str, alembic_config: Config) -> AsyncIterator[AsyncEngine]:
    """An engine on the migrated test database; every table is emptied after the test."""
    engine = create_engine(test_database_url, pool_size=1)
    yield engine
    async with engine.begin() as conn:
        await conn.execute(text(f"TRUNCATE {TABLES} CASCADE"))
    await engine.dispose()


@pytest.fixture
async def db_session(db_engine: AsyncEngine) -> AsyncIterator[AsyncSession]:
    async with create_session_factory(db_engine)() as session:
        yield session


@pytest.fixture
async def api(
    test_database_url: str,
    db_engine: AsyncEngine,
    fake_claude: FakeClaude,
    fake_backend: FakeBackend,
    fake_readonly: FakeReadOnlyDB,
    data_dir: Path,
) -> AsyncIterator[httpx2.AsyncClient]:
    """... (docstring as before) ... Claude is fake_claude: a test queues its answers there."""
    from app.main import app

    async def fake_anthropic() -> AsyncIterator[AsyncAnthropic]:
        async with fake_claude.client() as client:
            yield client

    async def fake_backend_client() -> AsyncIterator[BackendClient]:
        async with fake_backend.client() as http:
            yield BackendClient(http)

    async def fake_readonly_db() -> AsyncIterator[ReadOnlyDB | None]:
        yield fake_readonly

    app.dependency_overrides[get_settings] = lambda: Settings(
        jwt_secret=SecretStr(SECRET),
        ai_database_url=SecretStr(test_database_url),
        ai_data_dir=data_dir,
    )
    app.dependency_overrides[get_anthropic] = fake_anthropic
    app.dependency_overrides[get_backend_client] = fake_backend_client
    app.dependency_overrides[get_readonly_db] = fake_readonly_db
    # ... LifespanManager and AsyncClient unchanged ...
    async with LifespanManager(app) as manager:
        async with httpx2.AsyncClient(
            transport=httpx2.ASGITransport(app=manager.app),
            base_url="http://test",
            headers=bearer(make_token()),
        ) as client:
            yield client
    app.dependency_overrides.clear()


@pytest.fixture
def fake_claude() -> FakeClaude:
    return FakeClaude()


@pytest.fixture
def fake_backend() -> FakeBackend:
    return FakeBackend()


@pytest.fixture
def fake_readonly() -> FakeReadOnlyDB:
    return FakeReadOnlyDB()


@pytest.fixture
def data_dir(tmp_path: Path) -> Path:
    """AI_DATA_DIR of the api fixture: uploaded files land here."""
    return tmp_path / "data"
