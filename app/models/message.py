import uuid
from datetime import datetime
from typing import Any

from sqlalchemy import (
    CheckConstraint,
    ForeignKey,
    Index,
    String,
    Text,
    UniqueConstraint,
)
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from app.models import Base
from app.models.base import created_at_column, uuid_pk


class Message(Base):
    """One message of the Anthropic conversation, stored exactly as sent and received.

    kind 'user' is what the user typed, 'assistant' a model response, 'tool_results' the hidden
    user message that answers tool calls. api_content is replayed to the API unchanged.
    """

    __tablename__ = "messages"

    id: Mapped[uuid.UUID] = uuid_pk()
    conversation_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("conversations.id", ondelete="CASCADE")
    )
    seq: Mapped[int]
    role: Mapped[str] = mapped_column(String(16))
    kind: Mapped[str] = mapped_column(String(16))
    api_content: Mapped[list[dict[str, Any]]] = mapped_column(JSONB)
    # none_as_null: Python None is stored as SQL NULL, not as the JSON value null, so
    # "display IS NOT NULL" finds exactly the messages that have one.
    display: Mapped[Any | None] = mapped_column(JSONB(none_as_null=True))
    search_text: Mapped[str] = mapped_column(Text, server_default="")
    model: Mapped[str | None] = mapped_column(String(100))
    effort: Mapped[str | None] = mapped_column(String(16))
    stop_reason: Mapped[str | None] = mapped_column(String(50))
    usage: Mapped[dict[str, Any] | None] = mapped_column(JSONB)
    created_at: Mapped[datetime] = created_at_column()

    __table_args__ = (
        UniqueConstraint("conversation_id", "seq", name="uq_messages_conversation_id_seq"),
        CheckConstraint("role IN ('user', 'assistant')", name="role"),
        CheckConstraint("kind IN ('user', 'assistant', 'tool_results')", name="kind"),
        Index("ix_messages_created_at", "created_at"),
    )
