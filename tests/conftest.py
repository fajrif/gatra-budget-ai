import os
from collections.abc import AsyncIterator

import pytest
from sqlalchemy import make_url
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession

from app.core.config import Settings
from app.db.engine import create_engine, create_session_factory
from app.models import Base

# Tests must not depend on the developer's .env. Environment variables beat .env,
# so these values win during pytest even when .env holds other ones.
os.environ.setdefault("APP_ENV", "test")
os.environ.setdefault("JWT_SECRET", "test-secret")


@pytest.fixture
async def db_engine() -> AsyncIterator[AsyncEngine]:
    """An engine on the test database, with every table freshly created."""
    url = Settings().test_ai_database_url  # pyright: ignore[reportCallIssue]
    if url is None:
        pytest.skip("TEST_AI_DATABASE_URL is not set")
    raw_url = url.get_secret_value()
    # drop_all below deletes data: refuse anything that is not a *_test database.
    database = make_url(raw_url).database or ""
    if not database.endswith("_test"):
        pytest.fail(f"TEST_AI_DATABASE_URL must point at a *_test database, not {database!r}")

    engine = create_engine(raw_url, pool_size=1)
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.drop_all)
        await conn.run_sync(Base.metadata.create_all)
    yield engine
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.drop_all)
    await engine.dispose()


@pytest.fixture
async def db_session(db_engine: AsyncEngine) -> AsyncIterator[AsyncSession]:
    async with create_session_factory(db_engine)() as session:
        yield session
