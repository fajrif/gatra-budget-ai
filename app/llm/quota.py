"""The daily token quota per user (AI_DAILY_TOKEN_LIMIT), checked before Claude is asked.

It is checked when a chat turn or a sample mapping starts, never in the middle: a turn that
starts under the limit finishes, even if it ends above it. The day is WIB, so the quota is
back at 00.00 WIB.
"""

import uuid

from fastapi import HTTPException, status
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.clock import today_wib
from app.core.config import Settings
from app.repositories import token_usage

QUOTA_USED = (
    "Kuota AI harian Anda ({limit} token) sudah habis. Kuota terisi lagi besok pukul 00.00 WIB."
)


async def check(session: AsyncSession, settings: Settings, user_id: uuid.UUID) -> None:
    """Raise 429 when the user has used up today's tokens."""
    limit = settings.ai_daily_token_limit
    if limit and await token_usage.counted_on(session, user_id, today_wib()) >= limit:
        shown = f"{limit:,}".replace(",", ".")
        raise HTTPException(
            status.HTTP_429_TOO_MANY_REQUESTS, detail=QUOTA_USED.format(limit=shown)
        )
