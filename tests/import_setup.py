"""Shared setup of the import tests: a conversation with the demo "Rekap Tagihan" attached,
the tool context of a chat turn, and the mapping the model would send for it.

The fixtures are made available to every test module by conftest.py.
"""

import uuid
from collections.abc import AsyncIterator
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest
from sqlalchemy.ext.asyncio import AsyncSession

from app.agent.tools import TOOLS
from app.agent.tools.registry import ToolContext
from app.clients.backend import BackendClient
from app.core.security import CurrentUser
from app.files.attached import AttachedFiles
from app.files.storage import FileStore
from app.models import Conversation, StoredFile
from tests.auth import USER_ID, make_token
from tests.fake_backend import FakeBackend
from tests.test_mapping import tagihan_xlsx

PROJECT = {
    "no_sp2k": "SP2K/DEMO/2026/001",
    "judul_pekerjaan": "Pengadaan TAD Sumbar",
    "tanggal_mulai": "2026-01-01",
    "tanggal_selesai": "2026-12-31",
}
MAPPING: dict[str, Any] = {
    "template": "invoices",
    "sheet": "rekap",  # as the model may write it
    "header_row": 3,
    "fill_down": ["B"],
    "fields": [
        {"key": "no_sp2k", "column": "B"},
        {"key": "no_invoice", "column": "C"},
        {"key": "nama_invoice", "format": "{D} - {C}"},
        {"key": "tgl_tagihan", "column": "E"},
        {"key": "periode_tagihan", "column": "F"},
        {"key": "nilai", "column": "G"},
        {"key": "status", "column": "H", "value_map": {"Belum": "Submit", "Pending": ""}},
        {"key": "tgl_bayar", "column": "I"},
        {"key": "metode_pembayaran", "constant": "Kontrak"},
    ],
}
# What the card of the frontend reads (AiImportJob in src/types/ai.ts), plus the issue counts.
JOB_KEYS = {
    "id",
    "kind",
    "status",
    "source_filename",
    "sheet",
    "total_rows",
    "mapping",
    "preview_columns",
    "preview_rows",
    "issues",
    "issue_count",
    "issue_rows",
    "applied_fixes",
    "dry_run",
    "total_amount",
    "output_file",
    "result",
    "errors",
    "template",
    "can_save_template",
}


def dry_run(created: int, updated: int = 0) -> dict[str, Any]:
    return {"total": created + updated, "created": created, "updated": updated, "dry_run": True}


async def stored_file(
    session: AsyncSession, data_dir: Path, conversation_id: uuid.UUID, data: bytes
) -> StoredFile:
    path = data_dir / "uploads" / f"{uuid.uuid4()}.xlsx"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(data)
    stored = StoredFile(
        user_id=USER_ID,
        conversation_id=conversation_id,
        kind="source",
        filename="Rekap Tagihan.xlsx",
        content_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        size_bytes=len(data),
        sha256="0" * 64,
        sheet_count=1,
        storage_path=str(path.relative_to(data_dir)),
        expires_at=datetime.now(UTC) + timedelta(days=7),
    )
    session.add(stored)
    await session.commit()
    return stored


@pytest.fixture
async def conversation(db_session: AsyncSession) -> Conversation:
    conversation = Conversation(user_id=USER_ID, title="Konversi Rekap Tagihan")
    db_session.add(conversation)
    await db_session.commit()
    return conversation


@pytest.fixture
async def source(
    db_session: AsyncSession, conversation: Conversation, tmp_path: Path
) -> StoredFile:
    return await stored_file(db_session, tmp_path, conversation.id, tagihan_xlsx())


@pytest.fixture
async def ctx(
    db_session: AsyncSession,
    conversation: Conversation,
    source: StoredFile,
    tmp_path: Path,
    fake_backend: FakeBackend,
) -> AsyncIterator[ToolContext]:
    fake_backend.reply("/api/projects", {"projects": [PROJECT]})
    fake_backend.reply("/api/deduction-types", {"deduction_types": []})
    fake_backend.reply("/api/invoices/import", dry_run(2))
    fake_backend.reply("/api/invoices", {"invoices": [{"no_invoice": "INV/014"}]})
    user = CurrentUser(USER_ID, "budi@example.com", "user", make_token())
    async with fake_backend.client() as http:
        yield ToolContext(
            BackendClient(http),
            user,
            files=AttachedFiles(FileStore(tmp_path), {source.id: source}),
            session=db_session,
            conversation_id=conversation.id,
            call_id="toolu_1",
        )


async def run(ctx: ToolContext, name: str, **tool_input: Any) -> dict[str, Any]:
    tool = TOOLS[name]
    return await tool.handler(ctx, tool.input_model.model_validate(tool_input))
