"""Segmen 24: the retention sweep (app/retention.py)."""

import asyncio
import contextlib
import os
import uuid
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from pathlib import Path

import httpx2
import pytest
from pydantic import SecretStr
from sqlalchemy import func, select, text
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession

from app.core.config import Settings
from app.db.engine import create_session_factory
from app.files.storage import FileStore, output_path, upload_path
from app.models import Conversation, ImportJob, Message, StoredFile
from app.retention import LOCK_KEY, Swept, run_periodically, sweep
from tests.auth import SECRET, USER_ID

NOW = datetime.now(UTC)
SETTINGS = Settings(jwt_secret=SecretStr(SECRET), ai_chat_retention_days=180, ai_file_ttl_days=7)


@dataclass
class Data:
    old_chat: uuid.UUID  # last message 181 days ago
    never_used: uuid.UUID  # no message, made 200 days ago
    recent_chat: uuid.UUID  # last message 179 days ago
    recent_job: uuid.UUID  # in recent_chat, its output file expired
    old_sample: uuid.UUID  # no conversation, unchanged for 8 days
    new_sample: uuid.UUID  # no conversation, changed 6 days ago
    gone: list[str]  # files (relative paths) the sweep must delete
    kept: list[str]


async def add_file(
    session: AsyncSession,
    store: FileStore,
    conversation_id: uuid.UUID | None,
    expires_in: timedelta,
    kind: str = "source",
) -> StoredFile:
    file_id = uuid.uuid4()
    relative = (
        upload_path(USER_ID, file_id, "xlsx") if kind == "source" else output_path(USER_ID, file_id)
    )
    store.write(relative, b"data")
    stored = StoredFile(
        id=file_id,
        user_id=USER_ID,
        conversation_id=conversation_id,
        kind=kind,
        filename="Rekap.xlsx",
        content_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        size_bytes=4,
        sha256="0" * 64,
        storage_path=relative,
        expires_at=NOW + expires_in,
    )
    session.add(stored)
    await session.flush()
    return stored


def add_stray(store: FileStore, relative: str, age: timedelta) -> str:
    store.write(relative, b"stray")
    written = (NOW - age).timestamp()
    os.utime(store.path(relative), (written, written))
    return relative


async def add_job(
    session: AsyncSession, conversation_id: uuid.UUID | None, changed: datetime, *files: StoredFile
) -> ImportJob:
    source, output = (*files, None, None)[:2]
    job = ImportJob(
        user_id=USER_ID,
        conversation_id=conversation_id,
        source_file_id=source.id if source else None,
        output_file_id=output.id if output else None,
        kind="invoices",
        updated_at=changed,
    )
    session.add(job)
    await session.flush()
    return job


async def add_chat(
    session: AsyncSession, last_message: datetime | None, made: datetime
) -> uuid.UUID:
    conversation = Conversation(
        user_id=USER_ID, title="Chat", last_message_at=last_message, created_at=made
    )
    session.add(conversation)
    await session.flush()
    return conversation.id


@pytest.fixture
async def data(db_session: AsyncSession, data_dir: Path) -> Data:
    store = FileStore(data_dir)
    day = timedelta(days=1)

    old_chat = await add_chat(db_session, NOW - 181 * day, NOW - 300 * day)
    db_session.add(
        Message(conversation_id=old_chat, seq=1, role="user", kind="user", api_content=[])
    )
    old_file = await add_file(db_session, store, old_chat, 3 * day)  # not expired yet
    await add_job(db_session, old_chat, NOW - 181 * day, old_file)
    never_used = await add_chat(db_session, None, NOW - 200 * day)

    recent_chat = await add_chat(db_session, NOW - 179 * day, NOW - 300 * day)
    fresh = await add_file(db_session, store, recent_chat, 3 * day)
    expired = await add_file(db_session, store, recent_chat, -day)
    expired_output = await add_file(db_session, store, recent_chat, -day, kind="output")
    recent_job = await add_job(db_session, recent_chat, NOW - 179 * day, fresh, expired_output)

    sample_source = await add_file(db_session, store, None, day)
    sample_output = await add_file(db_session, store, None, day, kind="output")
    old_sample = await add_job(db_session, None, NOW - 8 * day, sample_source, sample_output)
    new_source = await add_file(db_session, store, None, day)
    new_sample = await add_job(db_session, None, NOW - 6 * day, new_source)

    unsent = await add_file(db_session, store, None, day)  # uploaded, not sent yet
    unsent_expired = await add_file(db_session, store, None, -day)
    await db_session.commit()

    user = f"uploads/{USER_ID}"
    gone = [
        old_file.storage_path,
        expired.storage_path,
        expired_output.storage_path,
        sample_source.storage_path,
        sample_output.storage_path,
        unsent_expired.storage_path,
        add_stray(store, f"{user}/{uuid.uuid4()}.xlsx", 2 * day),  # its row never made it
        add_stray(store, f"outputs/{USER_ID}/.x.xlsx.partial", 2 * day),
    ]
    kept = [
        fresh.storage_path,
        new_source.storage_path,
        unsent.storage_path,
        add_stray(store, f"{user}/{uuid.uuid4()}.xlsx", timedelta(hours=1)),  # being written
        add_stray(store, "notes.txt", 30 * day),  # not a folder the service writes to
    ]
    return Data(
        old_chat, never_used, recent_chat, recent_job.id, old_sample.id, new_sample.id, gone, kept
    )


async def count(session: AsyncSession, model: type) -> int:
    return await session.scalar(select(func.count()).select_from(model)) or 0


async def test_the_sweep_deletes_old_chats_old_samples_and_expired_files(
    db_session: AsyncSession, data_dir: Path, data: Data
) -> None:
    store = FileStore(data_dir)

    swept = await sweep(db_session, store, SETTINGS, now=NOW)

    assert swept == Swept(conversations=2, sample_jobs=1, files=6, stray_files=2)
    chats = set(await db_session.scalars(select(Conversation.id)))
    assert chats == {data.recent_chat}
    assert await count(db_session, Message) == 0  # the old chat's, with it
    jobs = set(await db_session.scalars(select(ImportJob.id)))
    assert jobs == {data.recent_job, data.new_sample}
    recent_job = await db_session.get(ImportJob, data.recent_job, populate_existing=True)
    assert recent_job is not None and recent_job.output_file_id is None  # the card stays
    paths = set(await db_session.scalars(select(StoredFile.storage_path)))
    assert paths == set(data.kept[:3])
    assert [p for p in data.gone if store.path(p).exists()] == []
    assert [p for p in data.kept if not store.path(p).exists()] == []

    # A second sweep finds nothing more.
    assert await sweep(db_session, store, SETTINGS, now=NOW) == Swept()


async def test_a_dry_run_only_counts(db_session: AsyncSession, data_dir: Path, data: Data) -> None:
    store = FileStore(data_dir)

    swept = await sweep(db_session, store, SETTINGS, now=NOW, dry_run=True)

    assert swept == Swept(conversations=2, sample_jobs=1, files=6, stray_files=2)
    assert await count(db_session, Conversation) == 3
    assert await count(db_session, StoredFile) == 9
    assert [p for p in data.gone + data.kept if not store.path(p).exists()] == []


async def test_only_one_process_sweeps_at_a_time(
    db_engine: AsyncEngine, db_session: AsyncSession, data_dir: Path
) -> None:
    async with db_engine.connect() as other:
        await other.execute(text("SELECT pg_advisory_xact_lock(:key)"), {"key": LOCK_KEY})

        swept = await sweep(db_session, FileStore(data_dir), SETTINGS, now=NOW)

        assert swept == Swept(skipped=True)
        await other.rollback()


async def until_gone(session: AsyncSession, file_id: uuid.UUID) -> None:
    for _ in range(100):
        if await session.get(StoredFile, file_id, populate_existing=True) is None:
            return
        await session.rollback()
        await asyncio.sleep(0.05)
    pytest.fail("the file was not swept")


async def test_sweeps_run_every_interval(
    db_engine: AsyncEngine, db_session: AsyncSession, data_dir: Path
) -> None:
    store = FileStore(data_dir)
    expired = await add_file(db_session, store, None, -timedelta(days=1))
    await db_session.commit()
    settings = Settings(jwt_secret=SecretStr(SECRET), ai_retention_interval_hours=0.0001)

    task = asyncio.create_task(run_periodically(create_session_factory(db_engine), store, settings))
    try:
        await until_gone(db_session, expired.id)
    finally:
        task.cancel()
        with contextlib.suppress(asyncio.CancelledError):
            await task


@pytest.fixture
def sweeping(monkeypatch: pytest.MonkeyPatch) -> None:
    """The api fixture's app sweeps every 0.36 seconds. Request it before api."""
    monkeypatch.setenv("AI_RETENTION_INTERVAL_HOURS", "0.0001")


async def test_the_app_sweeps_while_it_runs(
    sweeping: None, api: httpx2.AsyncClient, db_session: AsyncSession, data_dir: Path
) -> None:
    expired = await add_file(db_session, FileStore(data_dir), None, -timedelta(days=1))
    await db_session.commit()

    await until_gone(db_session, expired.id)
    assert (await api.get("/ai/health")).status_code == 200
