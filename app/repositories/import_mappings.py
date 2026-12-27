"""Saved template mappings. They are shared: every user may read and use every one of them;
the API checks who may rename or delete one (app/imports/mappings.py, can_manage)."""

import uuid
from collections.abc import Sequence

from sqlalchemy import Text, and_, cast, exists, func, literal, or_, select, update
from sqlalchemy.dialects.postgresql import ARRAY, JSONB
from sqlalchemy.ext.asyncio import AsyncSession

from app.models import ImportJob, ImportMapping, Message


async def list_all(session: AsyncSession) -> Sequence[ImportMapping]:
    """Every template, the one used (or saved) most recently first."""
    recent = func.coalesce(ImportMapping.last_used_at, ImportMapping.created_at)
    stmt = select(ImportMapping).order_by(recent.desc(), ImportMapping.id)
    return (await session.scalars(stmt)).all()


async def get(
    session: AsyncSession, mapping_id: uuid.UUID, *, lock: bool = False
) -> ImportMapping | None:
    stmt = select(ImportMapping).where(ImportMapping.id == mapping_id)
    if lock:
        stmt = stmt.with_for_update().execution_options(populate_existing=True)
    return await session.scalar(stmt)


async def by_ids(session: AsyncSession, ids: Sequence[uuid.UUID]) -> list[ImportMapping]:
    """These templates, in the order asked; one that no longer exists is left out."""
    found = await session.scalars(select(ImportMapping).where(ImportMapping.id.in_(ids)))
    by_id = {mapping.id: mapping for mapping in found}
    return [by_id[i] for i in dict.fromkeys(ids) if i in by_id]


async def of_kind(session: AsyncSession, kind: str) -> Sequence[ImportMapping]:
    return (await session.scalars(select(ImportMapping).where(ImportMapping.kind == kind))).all()


async def keys_starting(session: AsyncSession, prefix: str) -> Sequence[str]:
    """The name keys (casefolded names) that start with this text."""
    stmt = select(ImportMapping.name_key).where(
        ImportMapping.name_key.startswith(prefix, autoescape=True)
    )
    return (await session.scalars(stmt)).all()


async def name_taken(
    session: AsyncSession, name_key: str, except_id: uuid.UUID | None = None
) -> bool:
    stmt = select(ImportMapping.id).where(ImportMapping.name_key == name_key)
    if except_id is not None:
        stmt = stmt.where(ImportMapping.id != except_id)
    return await session.scalar(select(exists(stmt))) or False


async def mark_used(session: AsyncSession, mapping_id: uuid.UUID) -> None:
    await session.execute(
        update(ImportMapping)
        .where(ImportMapping.id == mapping_id)
        .values(use_count=ImportMapping.use_count + 1, last_used_at=func.now())
    )


async def rename_on_jobs(session: AsyncSession, mapping_id: uuid.UUID, name: str) -> None:
    """The cards that used the template show its new name (jobs.job_out reads the stored one)."""
    path = literal(["template", "name"], ARRAY(Text))
    await session.execute(
        update(ImportJob)
        .where(ImportJob.mapping[("template", "id")].astext == str(mapping_id))
        .values(
            mapping=func.jsonb_set(
                ImportJob.mapping, path, func.to_jsonb(cast(literal(name), Text)), type_=JSONB
            )
        )
    )


async def clear_on_jobs(session: AsyncSession, mapping_id: uuid.UUID) -> None:
    """The cards that saved the template (by the user or after the upload) lose its line, so
    they can be saved again; the cards made with it keep showing its name."""
    without = ImportJob.mapping.op("-", return_type=JSONB)(cast(literal("template"), Text))
    await session.execute(
        update(ImportJob)
        .where(
            ImportJob.mapping[("template", "id")].astext == str(mapping_id),
            ImportJob.mapping[("template", "origin")].astext.in_(["saved", "auto"]),
        )
        .values(mapping=without)
    )


async def usable_in(
    session: AsyncSession, conversation_id: uuid.UUID, mapping_id: uuid.UUID
) -> bool:
    """Whether the model may map with this template in the conversation: the user named it
    (@ in a message), or inspect_file offered it in an earlier turn (the user was asked).
    An offer of this turn is not found yet: the turn's tool results are stored at its end."""
    key = str(mapping_id)
    mentioned = and_(Message.kind == "user", Message.display["mappings"].contains([{"id": key}]))
    offered = and_(Message.kind == "tool_results", cast(Message.api_content, Text).contains(key))
    stmt = select(
        exists().where(Message.conversation_id == conversation_id, or_(mentioned, offered))
    )
    return await session.scalar(stmt) or False
