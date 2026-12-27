"""Import job queries. Functions that take a user_id only ever see that user's jobs.

A job that is about to be changed is read with its row locked (FOR UPDATE) until the
transaction ends, so a fix button, an upload and the model's patch_rows on the same job run one
after the other and each sees what the one before it stored. populate_existing: a job already
in the session (the chat turn's session) is read again, not taken from memory.
"""

import uuid
from collections.abc import Sequence

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models import ImportJob


async def get_in_conversation(
    session: AsyncSession, user_id: uuid.UUID, conversation_id: uuid.UUID, job_id: uuid.UUID
) -> ImportJob | None:
    """The user's job, if it was made in this conversation (a tool reaches no other); locked."""
    stmt = (
        select(ImportJob)
        .where(
            ImportJob.id == job_id,
            ImportJob.user_id == user_id,
            ImportJob.conversation_id == conversation_id,
        )
        .with_for_update()
        .execution_options(populate_existing=True)
    )
    return await session.scalar(stmt)


async def get_owned(
    session: AsyncSession, user_id: uuid.UUID, job_id: uuid.UUID, *, lock: bool = False
) -> ImportJob | None:
    """The user's job, from any of their conversations; locked when it is to be changed."""
    stmt = select(ImportJob).where(ImportJob.id == job_id, ImportJob.user_id == user_id)
    if lock:
        stmt = stmt.with_for_update().execution_options(populate_existing=True)
    return await session.scalar(stmt)


async def of_conversation(
    session: AsyncSession,
    user_id: uuid.UUID,
    conversation_id: uuid.UUID,
    job_ids: Sequence[uuid.UUID],
) -> Sequence[ImportJob]:
    """These jobs of the user's conversation (the cards of its messages)."""
    stmt = select(ImportJob).where(
        ImportJob.id.in_(job_ids),
        ImportJob.user_id == user_id,
        ImportJob.conversation_id == conversation_id,
    )
    return (await session.scalars(stmt)).all()


async def with_notes(session: AsyncSession, conversation_id: uuid.UUID) -> Sequence[ImportJob]:
    """The conversation's jobs that carry notes for the model, oldest change first; locked, so
    a note added meanwhile is not lost when the notes are taken off."""
    stmt = (
        select(ImportJob)
        .where(
            ImportJob.conversation_id == conversation_id,
            ImportJob.validation.has_key("notes"),
        )
        .order_by(ImportJob.updated_at, ImportJob.id)
        .with_for_update()
        .execution_options(populate_existing=True)
    )
    return (await session.scalars(stmt)).all()
