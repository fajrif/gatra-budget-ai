"""Daily token totals per user (table token_usage), for the quota."""

import uuid
from datetime import date

from sqlalchemy import func, select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.clock import today_wib
from app.llm.usage import Usage
from app.models import TokenUsage

COUNTS = (
    "requests",
    "input_tokens",
    "cache_creation_input_tokens",
    "cache_read_input_tokens",
    "output_tokens",
)


async def add(
    session: AsyncSession, user_id: uuid.UUID, usage: Usage, day: date | None = None
) -> None:
    """Add to the user's total of the day (today, WIB). The caller commits."""
    if usage.requests == 0:
        return
    stmt = insert(TokenUsage).values(user_id=user_id, day=day or today_wib(), **usage.as_dict())
    # One statement, so two turns ending at once both count.
    stmt = stmt.on_conflict_do_update(
        index_elements=[TokenUsage.user_id, TokenUsage.day],
        set_={name: getattr(TokenUsage, name) + stmt.excluded[name] for name in COUNTS}
        | {"updated_at": func.now()},
    )
    await session.execute(stmt)


async def counted_on(session: AsyncSession, user_id: uuid.UUID, day: date) -> int:
    """The tokens the quota counts (Usage.counted) on that day."""
    stmt = select(
        TokenUsage.input_tokens + TokenUsage.cache_creation_input_tokens + TokenUsage.output_tokens
    ).where(TokenUsage.user_id == user_id, TokenUsage.day == day)
    return await session.scalar(stmt) or 0


async def since(session: AsyncSession, user_id: uuid.UUID, first: date) -> list[TokenUsage]:
    """The user's days from `first` on, newest first."""
    stmt = (
        select(TokenUsage)
        .where(TokenUsage.user_id == user_id, TokenUsage.day >= first)
        .order_by(TokenUsage.day.desc())
    )
    return list(await session.scalars(stmt))
