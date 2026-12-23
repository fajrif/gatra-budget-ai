import uuid
from datetime import datetime

from sqlalchemy import (
    DateTime,
    Index,
    String,
)
from sqlalchemy.orm import Mapped, mapped_column

from app.models import Base
from app.models.base import created_at_column, updated_at_column, uuid_pk


class Conversation(Base):
    __tablename__ = "conversations"
    # Read updated_at back with RETURNING after an UPDATE too (by default only after INSERT),
    # so it is never left expired: an expired attribute cannot be loaded implicitly under asyncio.
    __mapper_args__ = {"eager_defaults": True}

    id: Mapped[uuid.UUID] = uuid_pk()
    user_id: Mapped[uuid.UUID]
    title: Mapped[str] = mapped_column(String(200))
    created_at: Mapped[datetime] = created_at_column()
    updated_at: Mapped[datetime] = updated_at_column()
    last_message_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    # Set while a chat turn runs, so a second tab cannot interleave messages.
    turn_started_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))

    __table_args__ = (Index("ix_conversations_user_id_updated_at", "user_id", "updated_at"),)
