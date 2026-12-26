"""File queries. Functions that take a user_id only ever see that user's files."""

import uuid
from collections.abc import Sequence

from sqlalchemy import func, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.models import StoredFile


async def get_usable(
    session: AsyncSession, user_id: uuid.UUID, file_id: uuid.UUID
) -> StoredFile | None:
    """The user's file, unless it has expired (its bytes may already be gone)."""
    stmt = select(StoredFile).where(
        StoredFile.id == file_id,
        StoredFile.user_id == user_id,
        StoredFile.expires_at > func.now(),
    )
    return await session.scalar(stmt)


async def attach(
    session: AsyncSession,
    user_id: uuid.UUID,
    conversation_id: uuid.UUID,
    file_ids: Sequence[uuid.UUID],
) -> list[StoredFile] | None:
    """Attach the user's uploaded files to the conversation, in the order given; None (and
    nothing attached once the caller rolls back) if any of them is not the user's, has
    expired, or already belongs to another conversation.

    One UPDATE, so two conversations claiming the same new file cannot both get it.
    """
    wanted = list(dict.fromkeys(file_ids))
    if not wanted:
        return []
    stmt = (
        update(StoredFile)
        .where(
            StoredFile.id.in_(wanted),
            StoredFile.user_id == user_id,
            StoredFile.kind == "source",
            StoredFile.expires_at > func.now(),
            StoredFile.conversation_id.is_(None) | (StoredFile.conversation_id == conversation_id),
        )
        .values(conversation_id=conversation_id)
        .returning(StoredFile)
        .execution_options(synchronize_session=False)
    )
    attached = {stored.id: stored for stored in await session.scalars(stmt)}
    if len(attached) != len(wanted):
        return None
    return [attached[file_id] for file_id in wanted]


async def paths_of_conversation(session: AsyncSession, conversation_id: uuid.UUID) -> list[str]:
    stmt = select(StoredFile.storage_path).where(StoredFile.conversation_id == conversation_id)
    return list(await session.scalars(stmt))


async def of_conversation(
    session: AsyncSession, user_id: uuid.UUID, conversation_id: uuid.UUID
) -> list[StoredFile]:
    """The files the user attached to the conversation that have not expired."""
    stmt = select(StoredFile).where(
        StoredFile.conversation_id == conversation_id,
        StoredFile.user_id == user_id,
        StoredFile.kind == "source",
        StoredFile.expires_at > func.now(),
    )
    return list(await session.scalars(stmt))
