"""Async engine and session factory for the gatra_budget_ai database."""

from sqlalchemy.ext.asyncio import (
    AsyncEngine,
    AsyncSession,
    async_sessionmaker,
    create_async_engine,
)


def create_engine(url: str, *, pool_size: int = 5) -> AsyncEngine:
    """One engine per process: it holds the connection pool."""
    return create_async_engine(url, pool_pre_ping=True, pool_size=pool_size, max_overflow=5)


def create_session_factory(engine: AsyncEngine) -> async_sessionmaker[AsyncSession]:
    # expire_on_commit=False: objects keep their loaded values after commit. With the default
    # (True) the next attribute access reloads from the database, which asyncio code cannot do
    # implicitly: it raises MissingGreenlet.
    return async_sessionmaker(engine, expire_on_commit=False)
