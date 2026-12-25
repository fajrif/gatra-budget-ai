"""Conversation queries. Functions that take a user_id only ever see that user's rows."""

import uuid
from datetime import timedelta
from typing import Any

from sqlalchemy import ScalarSelect, func, null, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.models import Conversation, Message, StoredFile
from app.schemas.conversation import ConversationHit, ConversationOut

# Messages with a display are the ones the user sees: what they typed and the assistant's
# answers. Tool calls and tool results have none and stay hidden.
SHOWN = Message.display.is_not(None)


# Correlated subqueries: inside a select() of Conversation they run once per conversation row.
def _message_count() -> ScalarSelect[int]:
    return (
        select(func.count())
        .where(Message.conversation_id == Conversation.id, SHOWN)
        .scalar_subquery()
    )


def _source_filename() -> ScalarSelect[str]:
    return (
        select(StoredFile.filename)
        .where(StoredFile.conversation_id == Conversation.id, StoredFile.kind == "source")
        .order_by(StoredFile.created_at)
        .limit(1)
        .scalar_subquery()
    )


def _first_match(q: str) -> ScalarSelect[str]:
    # icontains(autoescape=True): case-insensitive LIKE, and a typed % or _ is plain text.
    return (
        select(Message.search_text)
        .where(
            Message.conversation_id == Conversation.id,
            Message.search_text.icontains(q, autoescape=True),
        )
        .order_by(Message.seq)
        .limit(1)
        .scalar_subquery()
    )


def snippet_around(text: str, q: str) -> str:
    """About 40 characters before the match and 70 after, like the frontend mock."""
    index = text.lower().find(q.lower())
    start = max(0, index - 40)
    end = min(len(text), index + len(q) + 70)
    return f"{'…' if start > 0 else ''}{text[start:end].strip()}{'…' if end < len(text) else ''}"


async def list_for_user(
    session: AsyncSession, user_id: uuid.UUID, q: str | None = None
) -> list[ConversationHit]:
    """The user's conversations, most recently active first; with q, only those matching it."""
    q = (q or "").strip()
    match = _first_match(q) if q else null()
    stmt = (
        select(Conversation, _message_count(), _source_filename(), match)
        .where(Conversation.user_id == user_id)
        .order_by(func.coalesce(Conversation.last_message_at, Conversation.created_at).desc())
    )
    if q:
        stmt = stmt.where((Conversation.title.icontains(q, autoescape=True)) | (match.is_not(None)))

    rows = await session.execute(stmt)
    return [
        ConversationHit.build(
            conversation, count, filename, snippet=snippet_around(text, q) if text else None
        )
        for conversation, count, filename, text in rows
    ]


async def get_owned(
    session: AsyncSession, user_id: uuid.UUID, conversation_id: uuid.UUID
) -> Conversation | None:
    stmt = select(Conversation).where(
        Conversation.id == conversation_id, Conversation.user_id == user_id
    )
    return await session.scalar(stmt)


async def get_summary(session: AsyncSession, conversation_id: uuid.UUID) -> ConversationOut:
    stmt = select(Conversation, _message_count(), _source_filename()).where(
        Conversation.id == conversation_id
    )
    conversation, count, filename = (await session.execute(stmt)).one()
    return ConversationOut.build(conversation, count, filename)


def shown(message: Message) -> dict[str, Any]:
    """A message as the frontend shows it: its display JSON plus id, role and created_at."""
    return {
        "id": str(message.id),
        "role": message.role,
        "created_at": message.created_at,
        **(message.display or {}),
    }


async def shown_messages(session: AsyncSession, conversation_id: uuid.UUID) -> list[dict[str, Any]]:
    stmt = (
        select(Message)
        .where(Message.conversation_id == conversation_id, SHOWN)
        .order_by(Message.seq)
    )
    return [shown(m) for m in await session.scalars(stmt)]


STALE_TURN = timedelta(minutes=10)


async def lock_turn(session: AsyncSession, conversation_id: uuid.UUID) -> bool:
    """Mark a chat turn as running, unless one already is; False if one is.

    One UPDATE, so it is atomic: of two tabs sending at once, the second waits for the first
    to commit and then no longer matches. A lock older than STALE_TURN was left by a crashed
    process and is taken over.
    """
    stmt = (
        update(Conversation)
        .where(
            Conversation.id == conversation_id,
            Conversation.turn_started_at.is_(None)
            | (Conversation.turn_started_at < func.now() - STALE_TURN),
        )
        .values(turn_started_at=func.now())
        .returning(Conversation.id)
        .execution_options(synchronize_session=False)
    )
    return (await session.execute(stmt)).first() is not None
