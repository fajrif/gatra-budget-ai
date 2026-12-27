import uuid
from datetime import date, datetime

from sqlalchemy import BigInteger, Date
from sqlalchemy.orm import Mapped, mapped_column

from app.models import Base
from app.models.base import updated_at_column


class TokenUsage(Base):
    """Claude tokens one user used on one day (WIB): every chat turn and sample mapping adds
    its responses here. The daily quota is read from it.

    Kept apart from messages.usage, which goes when a conversation is deleted and has nothing
    of the Template Mapping uploads, so neither resets the quota.
    """

    __tablename__ = "token_usage"
    __mapper_args__ = {"eager_defaults": True}

    user_id: Mapped[uuid.UUID] = mapped_column(primary_key=True)
    day: Mapped[date] = mapped_column(Date, primary_key=True)
    requests: Mapped[int] = mapped_column(server_default="0")  # model responses
    input_tokens: Mapped[int] = mapped_column(BigInteger, server_default="0")
    cache_creation_input_tokens: Mapped[int] = mapped_column(BigInteger, server_default="0")
    cache_read_input_tokens: Mapped[int] = mapped_column(BigInteger, server_default="0")
    output_tokens: Mapped[int] = mapped_column(BigInteger, server_default="0")
    updated_at: Mapped[datetime] = updated_at_column()
