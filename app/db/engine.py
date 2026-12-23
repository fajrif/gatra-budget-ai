"""Async engine, session factory and the FastAPI dependencies for the gatra_budget_ai database."""

from collections.abc import AsyncIterator
from typing import Annotated

from fastapi import Depends
from sqlalchemy.ext.asyncio import (
    AsyncEngine,
    AsyncSession,
    async_sessionmaker,
    create_async_engine,
)

from app.core.config import Settings, get_settings


def create_engine(url: str, *, pool_size: int = 5) -> AsyncEngine:
    """One engine per process: it holds the connection pool."""
    return create_async_engine(url, pool_pre_ping=True, pool_size=pool_size, max_overflow=5)


def create_session_factory(engine: AsyncEngine) -> async_sessionmaker[AsyncSession]:
    # expire_on_commit=False: objects keep their loaded values after commit. With the default
    # (True) the next attribute access reloads from the database, which asyncio code cannot do
    # implicitly: it raises MissingGreenlet.
    return async_sessionmaker(engine, expire_on_commit=False)


async def get_session_factory(
    settings: Annotated[Settings, Depends(get_settings, scope="lifespan")],
) -> AsyncIterator[async_sessionmaker[AsyncSession]]:
    """Lifespan scope: one engine (pool) from startup to shutdown, shared by every request."""
    engine = create_engine(settings.ai_database_url.get_secret_value())
    try:
        yield create_session_factory(engine)
    finally:
        await engine.dispose()


SessionFactoryDep = Annotated[
    async_sessionmaker[AsyncSession], Depends(get_session_factory, scope="lifespan")
]


async def get_session(factory: SessionFactoryDep) -> AsyncIterator[AsyncSession]:
    """Request scope (the default): one session per request, closed after the response."""
    async with factory() as session:
        yield session


SessionDep = Annotated[AsyncSession, Depends(get_session)]
