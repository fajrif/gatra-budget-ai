import uuid
from datetime import datetime
from typing import Any

from sqlalchemy import CheckConstraint, DateTime, String
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from app.models import Base
from app.models.base import created_at_column, updated_at_column, uuid_pk


class ImportMapping(Base):
    """A saved template mapping: how files of one format become rows of one import template.

    Shared by every user (the master page "Template Mapping"; in the chat, @"name"); only its
    maker or an admin renames or deletes it. It is never changed otherwise: a file whose format
    changed is mapped again and saved under a new name.
    """

    __tablename__ = "import_mappings"
    __mapper_args__ = {"eager_defaults": True}

    id: Mapped[uuid.UUID] = uuid_pk()
    name: Mapped[str] = mapped_column(String(80))
    # The name ignoring case and spacing: unique, so "Ver.1" and "ver.1 " cannot both exist.
    name_key: Mapped[str] = mapped_column(String(80), unique=True)
    kind: Mapped[str] = mapped_column(String(32))
    source_filename: Mapped[str] = mapped_column(String(255))  # the file it was saved from
    sheet: Mapped[str] = mapped_column(String(255))
    header_row: Mapped[int]
    # The header row of that file, [{"column": "C", "name": "No Invoice"}], in column order:
    # a file has this format when the columns the rule reads have these names.
    headers: Mapped[list[dict[str, str]]] = mapped_column(JSONB)
    rule: Mapped[dict[str, Any]] = mapped_column(JSONB)  # app.excel.mapping.Mapping
    fields: Mapped[list[dict[str, Any]]] = mapped_column(JSONB)  # [MappingShown], as listed
    created_by_id: Mapped[uuid.UUID]
    created_by_name: Mapped[str] = mapped_column(String(255))
    use_count: Mapped[int] = mapped_column(server_default="0")
    last_used_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    created_at: Mapped[datetime] = created_at_column()
    updated_at: Mapped[datetime] = updated_at_column()

    __table_args__ = (
        CheckConstraint(
            "kind IN ('projects', 'transactions', 'cost_operations', 'invoices')", name="kind"
        ),
    )
