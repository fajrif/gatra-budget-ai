"""The signed-in user's conversations: list (with search), create, rename, delete, messages."""

import logging
import uuid
from typing import Annotated

import anyio
from fastapi import APIRouter, Depends, HTTPException, Query, status

from app.core.security import UserDep
from app.db.engine import SessionDep
from app.files.storage import FileStoreDep
from app.imports import jobs
from app.models import Conversation
from app.repositories import conversations, files
from app.schemas.conversation import (
    NEW_TITLE,
    ConversationList,
    ConversationOut,
    ConversationRename,
    MessagesOut,
)

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/conversations", tags=["conversations"])


async def owned_conversation(
    conversation_id: uuid.UUID, user: UserDep, session: SessionDep
) -> Conversation:
    """The conversation in the path, if it is the user's. Someone else's is a 404 as well, so
    a user cannot even learn that it exists."""
    conversation = await conversations.get_owned(session, user.user_id, conversation_id)
    if conversation is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, detail="Percakapan tidak ditemukan")
    return conversation


OwnedConversationDep = Annotated[Conversation, Depends(owned_conversation)]


@router.get("")
async def list_conversations(
    user: UserDep, session: SessionDep, q: Annotated[str | None, Query(max_length=200)] = None
) -> ConversationList:
    return ConversationList(
        conversations=await conversations.list_for_user(session, user.user_id, q)
    )


@router.post("", status_code=status.HTTP_201_CREATED)
async def create_conversation(user: UserDep, session: SessionDep) -> ConversationOut:
    conversation = Conversation(user_id=user.user_id, title=NEW_TITLE)
    session.add(conversation)
    await session.commit()
    return ConversationOut.build(conversation)


@router.patch("/{conversation_id}")
async def rename_conversation(
    conversation: OwnedConversationDep, body: ConversationRename, session: SessionDep
) -> ConversationOut:
    conversation.title = body.title
    await session.commit()
    return await conversations.get_summary(session, conversation.id)


@router.delete("/{conversation_id}", status_code=status.HTTP_204_NO_CONTENT)
async def delete_conversation(
    conversation: OwnedConversationDep, session: SessionDep, store: FileStoreDep
) -> None:
    # The database removes its messages, files rows and import jobs (ON DELETE CASCADE);
    # the files themselves go once that is committed.
    paths = await files.paths_of_conversation(session, conversation.id)
    await session.delete(conversation)
    await session.commit()
    for path in paths:
        try:
            await anyio.to_thread.run_sync(store.delete, path)
        except OSError:
            logger.warning("could not delete %s of a deleted conversation", path, exc_info=True)


@router.get("/{conversation_id}/messages")
async def list_messages(
    conversation: OwnedConversationDep, user: UserDep, session: SessionDep
) -> MessagesOut:
    shown = await conversations.shown_messages(session, conversation.id)
    return MessagesOut(
        conversation=await conversations.get_summary(session, conversation.id),
        messages=await jobs.refresh_cards(session, user.user_id, conversation.id, shown),
    )
