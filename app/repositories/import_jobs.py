"""Import job queries. Functions that take a user_id only ever see that user's jobs."""

import uuid

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models import ImportJob


async def get_in_conversation(
    session: AsyncSession, user_id: uuid.UUID, conversation_id: uuid.UUID, job_id: uuid.UUID
) -> ImportJob | None:
    """The user's job, if it was made in this conversation (a tool reaches no other)."""
    stmt = select(ImportJob).where(
        ImportJob.id == job_id,
        ImportJob.user_id == user_id,
        ImportJob.conversation_id == conversation_id,
    )
    return await session.scalar(stmt)
