import uuid

import pytest
from sqlalchemy import func, select, text
from sqlalchemy.exc import IntegrityError, MissingGreenlet
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession, async_sessionmaker

from app.models import Conversation, Message


def new_conversation(title: str = "Coba") -> Conversation:
    return Conversation(user_id=uuid.uuid4(), title=title)


def new_message(conversation: Conversation, seq: int, kind: str = "user") -> Message:
    return Message(
        conversation_id=conversation.id,
        seq=seq,
        role="user",
        kind=kind,
        api_content=[{"type": "text", "text": "Halo"}],
    )


async def test_connects_as_the_service_role(db_session: AsyncSession) -> None:
    row = (await db_session.execute(text("select current_user, current_database()"))).one()
    assert tuple(row) == ("gatra_agent", "gatra_budget_ai_test")


async def test_insert_fills_the_defaults(db_session: AsyncSession) -> None:
    conversation = new_conversation()
    assert conversation.id is None  # default=uuid.uuid4 runs at INSERT, not in the constructor

    db_session.add(conversation)
    await db_session.commit()

    assert isinstance(conversation.id, uuid.UUID)
    assert conversation.created_at.tzinfo is not None  # server_default, read back by RETURNING
    assert conversation.last_message_at is None


async def test_attributes_stay_readable_after_commit(db_session: AsyncSession) -> None:
    conversation = new_conversation("Laporan Maret")
    db_session.add(conversation)
    await db_session.commit()
    assert conversation.title == "Laporan Maret"


async def test_default_expire_on_commit_breaks_attribute_access(db_engine: AsyncEngine) -> None:
    async with async_sessionmaker(db_engine)() as session:  # expire_on_commit=True
        conversation = new_conversation()
        session.add(conversation)
        await session.commit()
        with pytest.raises(MissingGreenlet):
            _ = conversation.title


async def test_update_reads_back_updated_at(db_session: AsyncSession) -> None:
    conversation = new_conversation()
    db_session.add(conversation)
    await db_session.commit()
    first = conversation.updated_at

    conversation.title = "Judul baru"
    await db_session.commit()

    assert conversation.updated_at > first


async def test_api_content_round_trips_as_json(db_session: AsyncSession) -> None:
    conversation = new_conversation()
    db_session.add(conversation)
    await db_session.flush()
    db_session.add(new_message(conversation, seq=1))
    await db_session.commit()

    raw = await db_session.scalar(text("select api_content->0->>'text' from messages"))
    assert raw == "Halo"


async def test_seq_is_unique_per_conversation(db_session: AsyncSession) -> None:
    conversation = new_conversation()
    db_session.add(conversation)
    await db_session.flush()

    db_session.add_all([new_message(conversation, seq=1), new_message(conversation, seq=1)])
    with pytest.raises(IntegrityError, match="uq_messages_conversation_id_seq"):
        await db_session.flush()


async def test_message_kind_is_checked(db_session: AsyncSession) -> None:
    conversation = new_conversation()
    db_session.add(conversation)
    await db_session.flush()

    db_session.add(new_message(conversation, seq=1, kind="robot"))
    with pytest.raises(IntegrityError, match="ck_messages_kind"):
        await db_session.flush()


async def test_deleting_a_conversation_deletes_its_messages(db_session: AsyncSession) -> None:
    conversation = new_conversation()
    db_session.add(conversation)
    await db_session.flush()
    db_session.add_all([new_message(conversation, seq=1), new_message(conversation, seq=2)])
    await db_session.commit()

    await db_session.delete(conversation)
    await db_session.commit()

    assert await db_session.scalar(select(func.count()).select_from(Message)) == 0
