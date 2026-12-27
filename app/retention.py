"""Retention: delete what is no longer needed, every AI_RETENTION_INTERVAL_HOURS or by hand.

    uv run python -m app.retention            # once, now
    uv run python -m app.retention --dry-run  # only count what would go

What goes:
- conversations idle for AI_CHAT_RETENTION_DAYS (since the last message, else since they were
  made), with their messages, files and import jobs. A deleted user's chats go this way too:
  there is no foreign key to the backend's users.
- import jobs without a conversation (the samples of Template Mapping's Upload Template) not
  changed for AI_FILE_TTL_DAYS, with their files.
- files past expires_at: they can no longer be used or downloaded anyway. A card that showed
  one keeps its job, and its download answers 404 as before.
- files on disk under uploads/ and outputs/ that no row knows, older than a day: a write whose
  row never made it. The day leaves a write that is still going on alone.

Saved template mappings and the daily token totals are kept.
"""

import argparse
import asyncio
import contextlib
import logging
from collections.abc import AsyncIterator, Iterator
from dataclasses import asdict, dataclass
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Annotated

import anyio
from fastapi import Depends
from sqlalchemy import and_, delete, func, or_, select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.core.config import Settings, get_settings
from app.core.logging import configure_logging
from app.db.engine import SessionFactoryDep, create_engine, create_session_factory
from app.files.storage import FileStore, get_file_store
from app.models import Conversation, ImportJob, StoredFile

logger = logging.getLogger("app.retention")  # also when run as __main__

# Held for the sweep's transaction, so two processes (workers, a manual run) never sweep at once.
LOCK_KEY = 2_024_122_724
STRAY_AGE = timedelta(days=1)
FOLDERS = ("uploads", "outputs")  # where FileStore writes (storage.upload_path, output_path)


@dataclass
class Swept:
    conversations: int = 0
    sample_jobs: int = 0
    files: int = 0  # rows, with their files on disk
    stray_files: int = 0  # on disk without a row
    skipped: bool = False  # another process was sweeping


async def sweep(
    session: AsyncSession,
    store: FileStore,
    settings: Settings,
    *,
    dry_run: bool = False,
    now: datetime | None = None,
) -> Swept:
    now = now or datetime.now(UTC)
    if not await session.scalar(select(func.pg_try_advisory_xact_lock(LOCK_KEY))):
        await session.rollback()
        logger.info("retention sweep skipped: another one is running")
        return Swept(skipped=True)

    idle_since = func.coalesce(Conversation.last_message_at, Conversation.created_at)
    idle = idle_since < now - timedelta(days=settings.ai_chat_retention_days)
    conversation_ids = list(await session.scalars(select(Conversation.id).where(idle)))

    samples = (
        await session.execute(
            select(ImportJob.id, ImportJob.source_file_id, ImportJob.output_file_id).where(
                ImportJob.conversation_id.is_(None),
                ImportJob.updated_at < now - timedelta(days=settings.ai_file_ttl_days),
            )
        )
    ).all()
    sample_ids = [job_id for job_id, _, _ in samples]
    sample_files = {file_id for _, *ids in samples for file_id in ids if file_id is not None}

    doomed = (
        await session.execute(
            select(StoredFile.id, StoredFile.storage_path).where(
                or_(
                    StoredFile.conversation_id.in_(conversation_ids),
                    and_(StoredFile.id.in_(sample_files), StoredFile.conversation_id.is_(None)),
                    StoredFile.expires_at < now,
                )
            )
        )
    ).all()
    swept = Swept(len(conversation_ids), len(sample_ids), len(doomed))

    if dry_run:
        await session.rollback()
    else:
        # Files first: a job keeps its row (source_file_id/output_file_id become NULL).
        await session.execute(delete(StoredFile).where(StoredFile.id.in_([f.id for f in doomed])))
        await session.execute(delete(ImportJob).where(ImportJob.id.in_(sample_ids)))
        # The condition again: a message sent meanwhile keeps its conversation.
        await session.execute(
            delete(Conversation).where(Conversation.id.in_(conversation_ids), idle)
        )
        await session.commit()
        for _, relative in doomed:
            await _delete(store, relative)

    known = set(await session.scalars(select(StoredFile.storage_path)))
    await session.rollback()
    cutoff = (now - STRAY_AGE).timestamp()
    strays = await anyio.to_thread.run_sync(lambda: list(_strays(store.root, known, cutoff)))
    swept.stray_files = len(strays)
    if not dry_run:
        for relative in strays:
            await _delete(store, relative)

    logger.info("retention sweep", extra={**asdict(swept), "dry_run": dry_run})
    return swept


def _strays(root: Path, known: set[str], cutoff: float) -> Iterator[str]:
    """Files under the folders FileStore writes to that no row names, last written before
    the cutoff (a timestamp). Relative to root, as files.storage_path stores them."""
    for folder in FOLDERS:
        for path in (root / folder).rglob("*"):
            if path.is_symlink() or not path.is_file():
                continue
            relative = path.relative_to(root).as_posix()
            if relative not in known and path.stat().st_mtime < cutoff:
                yield relative


async def _delete(store: FileStore, relative: str) -> None:
    """A file that cannot be deleted now is left for the next sweep (as a stray)."""
    try:
        await anyio.to_thread.run_sync(store.delete, relative)
    except (OSError, ValueError):
        logger.warning("could not delete %s", relative, exc_info=True)


async def run_periodically(
    factory: async_sessionmaker[AsyncSession], store: FileStore, settings: Settings
) -> None:
    """Sweep once per interval, the first time one interval after startup: a restart (or a
    reload in development) does not sweep right away. A failed sweep waits for the next."""
    interval = settings.ai_retention_interval_hours * 3600
    while True:
        await anyio.sleep(interval)
        try:
            async with factory() as session:
                await sweep(session, store, settings)
        except Exception:
            logger.exception("retention sweep failed")


async def retention_task(
    settings: Annotated[Settings, Depends(get_settings, scope="lifespan")],
    factory: SessionFactoryDep,
) -> AsyncIterator[None]:
    """Lifespan dependency of the app: runs the sweeps from startup to shutdown, unless
    AI_RETENTION_INTERVAL_HOURS is 0. Each worker process runs its own; the lock in sweep()
    keeps them from sweeping at the same time."""
    if settings.ai_retention_interval_hours <= 0:
        yield
        return
    task = asyncio.create_task(run_periodically(factory, get_file_store(settings), settings))
    try:
        yield
    finally:
        task.cancel()
        with contextlib.suppress(asyncio.CancelledError):
            await task


async def _once(settings: Settings, *, dry_run: bool) -> Swept:
    engine = create_engine(settings.ai_database_url.get_secret_value(), pool_size=1)
    try:
        async with create_session_factory(engine)() as session:
            return await sweep(session, get_file_store(settings), settings, dry_run=dry_run)
    finally:
        await engine.dispose()


def main() -> None:
    parser = argparse.ArgumentParser(prog="python -m app.retention", description=__doc__)
    parser.add_argument("--dry-run", action="store_true", help="count only, delete nothing")
    args = parser.parse_args()
    settings = get_settings()
    configure_logging(settings.log_level)
    asyncio.run(_once(settings, dry_run=args.dry_run))


if __name__ == "__main__":
    main()
