"""API shapes of conversations. They match the frontend's src/types/ai.ts."""

import uuid
from datetime import datetime
from typing import Annotated, Any, Self

from pydantic import BaseModel, StringConstraints

from app.models import Conversation

NEW_TITLE = "Percakapan baru"


class ConversationOut(BaseModel):
    id: uuid.UUID
    title: str
    created_at: datetime
    updated_at: datetime
    last_message_at: datetime | None
    message_count: int  # the shown messages, user and assistant together
    source_filename: str | None  # the first Excel file attached, if any

    @classmethod
    def build(
        cls,
        conversation: Conversation,
        message_count: int = 0,
        source_filename: str | None = None,
        **extra: Any,
    ) -> Self:
        return cls(
            id=conversation.id,
            title=conversation.title,
            created_at=conversation.created_at,
            updated_at=conversation.updated_at,
            last_message_at=conversation.last_message_at,
            message_count=message_count,
            source_filename=source_filename,
            **extra,
        )


class ConversationHit(ConversationOut):
    snippet: str | None = None  # the text around the first match of ?q=


class ConversationList(BaseModel):
    conversations: list[ConversationHit]


class ConversationRename(BaseModel):
    title: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=200)]


class MessagesOut(BaseModel):
    conversation: ConversationOut
    # Each message is its stored display JSON plus id, role and created_at (the frontend's
    # AiMessage). The chat writes display (Segmen 10).
    messages: list[dict[str, Any]]
