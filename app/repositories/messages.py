"""Message queries."""

import uuid
from typing import cast

from anthropic.types.beta import BetaMessageParam
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models import Message


async def next_seq(session: AsyncSession, conversation_id: uuid.UUID) -> int:
    """Safe without a race because only one turn per conversation runs at a time (lock_turn)."""
    current = await session.scalar(
        select(func.max(Message.seq)).where(Message.conversation_id == conversation_id)
    )
    return (current or 0) + 1


async def api_history(session: AsyncSession, conversation_id: uuid.UUID) -> list[BetaMessageParam]:
    """The conversation as the Messages API takes it: every stored message, in order, exactly
    as stored. A message without content (stopped before any text) is left out: the API
    rejects empty content."""
    stored = await session.scalars(
        select(Message).where(Message.conversation_id == conversation_id).order_by(Message.seq)
    )
    # cast: the rows hold API messages, but their columns are plain str and JSON to pyright.
    return [
        cast(BetaMessageParam, {"role": m.role, "content": m.api_content})
        for m in stored
        if m.api_content
    ]
