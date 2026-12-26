"""apply_mapping and patch_rows: import jobs, their cards and the summaries for the model."""

import io
import json
import uuid
from collections.abc import AsyncIterator
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import httpx2
import pytest
from openpyxl import Workbook, load_workbook
from openpyxl.worksheet.worksheet import Worksheet
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.agent.tools import TOOLS
from app.agent.tools.imports import rows_text, summary
from app.agent.tools.registry import ToolContext, ToolError
from app.clients.backend import BackendClient
from app.core.security import CurrentUser
from app.excel.templates import TEMPLATES
from app.excel.validate import Lookup, RowError, Validation
from app.excel.writer import PROBLEM_FILL
from app.files.attached import AttachedFiles
from app.files.storage import FileStore
from app.imports.jobs import output_filename
from app.models import Conversation, ImportJob, StoredFile
from tests.auth import USER_ID, make_token
from tests.fake_backend import FakeBackend
from tests.fake_claude import FakeClaude
from tests.test_chat import events
from tests.test_files import URL, upload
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


def output_sheet(ctx: ToolContext, card: dict[str, Any]) -> Worksheet:
    """The Data sheet of the card's download, as written to disk."""
    assert ctx.files is not None
    stored = ctx.files.store.path(f"outputs/{USER_ID}/{card['output_file']['id']}.xlsx")
    return load_workbook(stored)["Data"]


def marked(sheet: Worksheet) -> set[str]:
    """The cells of the Data sheet shaded as having a problem."""
    return {
        cell.coordinate
        for row in sheet.iter_rows(min_row=2)
        for cell in row
        if cell.fill.fill_type == "solid" and cell.fill.fgColor.rgb == PROBLEM_FILL.fgColor.rgb
    }


def sent_rows(fake_backend: FakeBackend) -> list[list[int]]:
    """The row numbers of each dry run posted to the invoice import."""
    return [
        [row["row"] for row in json.loads(request.content)["rows"]]
        for request in fake_backend.requests
        if request.url.path == "/api/invoices/import"
    ]


async def test_apply_mapping_stores_a_job_and_shows_its_card(
    ctx: ToolContext, source: StoredFile, db_session: AsyncSession, fake_backend: FakeBackend
) -> None:
    output = await run(ctx, "apply_mapping", file_id=source.id, **MAPPING)

    job = await db_session.scalar(select(ImportJob))
    assert job is not None
    assert (job.user_id, job.conversation_id, job.source_file_id) == (
        USER_ID,
        ctx.conversation_id,
        source.id,
    )
    assert (job.kind, job.status, job.mapping["rule"]["sheet"]) == (
        "invoices",
        "validated",
        "Rekap",
    )
    # Only the rows without a problem went to the backend's dry run.
    assert sent_rows(fake_backend) == [[4, 5]]

    # The model gets counts and the problems grouped, not the rows.
    message = (
        "proyek dengan No SP2K 'sp2k demo 2026 004' tidak ditemukan; mungkin maksudnya "
        "'SP2K/DEMO/2026/001'"
    )
    assert output["job_id"] == str(job.id)
    assert {k: output[k] for k in ("baris", "siap", "perlu_diperbaiki", "cek_sistem")} == {
        "baris": 4,
        "siap": 2,
        "perlu_diperbaiki": 2,
        "cek_sistem": {"baru": 2, "diperbarui": 0},
    }
    assert output["masalah_per_kolom"] == {
        "no_sp2k": {"baris": 2, "pesan_berbeda": 1},
        "tgl_tagihan": {"baris": 1, "pesan_berbeda": 1},
        "status": {"baris": 1, "pesan_berbeda": 1},
    }
    assert output["nilai_tidak_dikenal"] == {
        "no_sp2k": {"jumlah": 1, "nilai": ["sp2k demo 2026 004"]}
    }
    assert output["masalah"][0] == {"kolom": "no_sp2k", "pesan": message, "baris": "7, 9"}
    assert [item["alasan"] for item in output["dilewati"]] == [
        "header berulang",
        "kolom yang dipetakan kosong",
        "baris total",
    ]

    # The user gets the card.
    (part,) = ctx.parts
    assert (part["type"], part["show_mapping"]) == ("import_proposal", True)
    card = part["job"]
    assert set(card) == JOB_KEYS
    assert card["id"] == str(job.id)
    assert (card["source_filename"], card["sheet"], card["total_rows"]) == (
        "Rekap Tagihan.xlsx",
        "Rekap",
        4,
    )
    assert card["mapping"][0] == {
        "source": "No SP2K (B)",
        "target": "no_sp2k",
        "note": "dicocokkan ke data proyek; sel kosong memakai nilai di atasnya",
    }
    shown = {item["target"]: item for item in card["mapping"]}
    assert shown["nama_invoice"]["source"] == "{Uraian} - {No. Tagihan}"
    assert shown["tgl_tagihan"]["note"] == "“08/02/2026” → 2026-02-08"
    assert shown["status"]["note"] == "Belum → Submit, Pending → kosong"
    assert shown["metode_pembayaran"] == {
        "source": None,
        "target": "metode_pembayaran",
        "note": "“Kontrak” untuk semua baris",
    }
    assert card["preview_rows"][0] == {
        "row": 4,
        "no_invoice": "INV/014",
        "no_sp2k": "SP2K/DEMO/2026/001",
        "tgl_tagihan": "2026-02-07",
        "periode_tagihan": "2026-01",
        "status": "Kliring",
        "nilai": 190_000_000.0,
    }
    assert [(i["row"], i["field"]) for i in card["issues"]] == [
        (7, "no_sp2k"),
        (7, "tgl_tagihan"),
        (7, "status"),
        (9, "no_sp2k"),
    ]
    assert (card["issue_count"], card["issue_rows"]) == (4, 2)
    assert card["dry_run"] == {"created": 2, "updated": 0, "updated_keys": []}
    assert card["total_amount"] == 541_500_000.5

    # Its download: every row in the template's layout, the cells with a problem marked.
    stored = await db_session.get_one(StoredFile, job.output_file_id)
    assert (stored.kind, stored.user_id, stored.conversation_id) == (
        "output",
        USER_ID,
        ctx.conversation_id,
    )
    assert card["output_file"] == {
        "id": str(stored.id),
        "kind": "output",
        "filename": "Template-Import-Invoice-Rekap Tagihan.xlsx",
        "size_bytes": stored.size_bytes,
        "sheet_count": 4,  # with the sheet Masalah
    }
    data = output_sheet(ctx, card)
    assert tuple(cell.value for cell in data[1]) == TEMPLATES["invoices"].keys
    assert data.max_row == 5
    assert data["A2"].value == "SP2K/DEMO/2026/001"  # as the system spells it
    assert marked(data) == {"A4", "D4", "E4", "A5"}  # source rows 7 and 9


async def test_patch_rows_applies_the_answers_and_checks_again(
    ctx: ToolContext, source: StoredFile, db_session: AsyncSession, fake_backend: FakeBackend
) -> None:
    job_id = (await run(ctx, "apply_mapping", file_id=source.id, **MAPPING))["job_id"]
    first = ctx.parts[0]["job"]["output_file"]
    ctx.parts.clear()
    fake_backend.reply("/api/invoices/import", dry_run(3, updated=1))

    output = await run(
        ctx,
        "patch_rows",
        job_id=job_id,
        replace=[
            {"field": "no_sp2k", "value": "SP2K DEMO 2026 004", "new_value": "SP2K/DEMO/2026/001"}
        ],
        patches=[
            {"row": 7, "field": "tgl_tagihan", "value": "07/03/2026"},
            {"row": 7, "field": "status", "value": "belum dibayar"},
        ],
    )

    assert (output["siap"], output["perlu_diperbaiki"]) == (4, 0)
    assert output["cek_sistem"] == {"baru": 3, "diperbarui": 1, "yang_diperbarui": ["INV/014"]}
    assert output["diperbaiki"] == [
        "baris 7: tgl_tagihan → 2026-03-07, status → Submit",
        "baris 7: no_sp2k 'SP2K DEMO 2026 004' → SP2K/DEMO/2026/001 (2 baris)",
    ]
    assert sent_rows(fake_backend)[-1] == [4, 5, 7, 9]
    # The same job, a new card: the frontend shows the older one as replaced.
    (part,) = ctx.parts
    assert (part["job"]["id"], part["show_mapping"]) == (job_id, False)
    assert part["job"]["issues"] == []
    assert part["job"]["dry_run"]["updated_keys"] == ["INV/014"]
    assert len(part["job"]["applied_fixes"]) == 2
    # The same file, written again: nothing left to mark.
    assert part["job"]["output_file"]["id"] == first["id"]
    data = output_sheet(ctx, part["job"])
    assert marked(data) == set()
    assert data["A4"].value == "SP2K/DEMO/2026/001"

    ctx.parts.clear()
    output = await run(ctx, "patch_rows", job_id=job_id, remove_rows=[9])
    assert output["baris"] == 3
    assert ctx.parts[0]["job"]["applied_fixes"][-1] == {
        "row": 9,
        "description": "dikeluarkan dari import",
    }
    await db_session.refresh(job := await db_session.get_one(ImportJob, uuid.UUID(job_id)))
    assert [row["row"] for row in job.rows] == [4, 5, 7]
    assert job.rows[2]["values"]["tgl_tagihan"] == "2026-03-07"
    assert job.rows[2]["errors"] == {}  # the cell's read error is gone with its new value
    assert output_sheet(ctx, ctx.parts[0]["job"]).max_row == 4
    assert len((await db_session.scalars(select(StoredFile).filter_by(kind="output"))).all()) == 1


async def test_a_patch_that_cannot_be_done_changes_nothing(
    ctx: ToolContext, source: StoredFile, db_session: AsyncSession
) -> None:
    job_id = (await run(ctx, "apply_mapping", file_id=source.id, **MAPPING))["job_id"]
    job = await db_session.get_one(ImportJob, uuid.UUID(job_id))
    rows = job.rows

    cases = [
        ({"patches": [{"row": 99, "field": "status", "value": "Submit"}]}, "Baris 99 tidak ada"),
        ({"patches": [{"row": 7, "field": "tgl_tagihan", "value": "31/02/2026"}]}, "tgl_tagihan: "),
        ({"patches": [{"row": 7, "field": "nomor", "value": "1"}]}, "Kolom nomor tidak ada"),
        (
            {"replace": [{"field": "no_sp2k", "value": "SP2K-X", "new_value": "SP2K-001"}]},
            "Tidak ada baris dengan no_sp2k 'SP2K-X'",
        ),
        ({"remove_rows": [4, 5, 7, 9]}, "Semua baris dikeluarkan"),
    ]
    for change, message in cases:
        with pytest.raises(ToolError, match=message):
            await run(ctx, "patch_rows", job_id=job_id, **change)
    assert job.rows == rows

    with pytest.raises(ToolError, match="tidak ada di percakapan ini"):
        await run(ctx, "patch_rows", job_id=uuid.uuid4(), remove_rows=[4])
    job.status = "committed"
    await db_session.commit()
    with pytest.raises(ToolError, match="sudah diupload"):
        await run(ctx, "patch_rows", job_id=job_id, remove_rows=[4])


async def test_a_mapping_without_a_required_column_is_refused(
    ctx: ToolContext, source: StoredFile, db_session: AsyncSession
) -> None:
    fields = [f for f in MAPPING["fields"] if f["key"] != "metode_pembayaran"]
    with pytest.raises(ToolError, match="Kolom wajib belum dipetakan: metode_pembayaran"):
        await run(ctx, "apply_mapping", file_id=source.id, **(MAPPING | {"fields": fields}))
    assert await db_session.scalar(select(ImportJob)) is None
    assert ctx.parts == []


async def test_more_than_1000_rows_become_several_jobs(
    ctx: ToolContext,
    conversation: Conversation,
    db_session: AsyncSession,
    tmp_path: Path,
    fake_backend: FakeBackend,
) -> None:
    book = Workbook()
    sheet: Worksheet = book.active  # pyright: ignore[reportAssignmentType]
    sheet.append(["Kode", "Pekerjaan", "Mulai", "Selesai", "Nilai"])
    for n in range(1, 1002):
        sheet.append([f"P-{n:04}", f"Pekerjaan {n}", "2026-01-01", "2026-12-31", 1_000_000])
    sheet.append(["p-0001", "Ganda", "2026-01-01", "2026-12-31", 1_000_000])  # row 1003
    buffer = io.BytesIO()
    book.save(buffer)
    big = await stored_file(db_session, tmp_path, conversation.id, buffer.getvalue())
    assert ctx.files is not None
    ctx.files.files[big.id] = big
    for path, key in (
        ("/api/clients", "clients"),
        ("/api/contract-types", "contract_types"),
        ("/api/project-groups", "project_groups"),
    ):
        fake_backend.reply(path, {key: []})
    fake_backend.reply("/api/projects/import", dry_run(1000))
    columns = ("no_sp2k", "judul_pekerjaan", "tanggal_mulai", "tanggal_selesai", "nilai_pekerjaan")
    fields = [{"key": key, "column": letter} for key, letter in zip(columns, "ABCDE", strict=True)]

    output = await run(
        ctx,
        "apply_mapping",
        file_id=big.id,
        template="projects",
        sheet="Sheet",
        header_row=1,
        fields=fields,
    )

    first, second = output["jobs"]
    assert output["dipecah"].startswith("1002 baris dibagi menjadi 2 job")
    assert (first["baris"], first["bagian"]) == (1000, "1 dari 2 (baris 2-1001)")
    assert (second["baris"], second["perlu_diperbaiki"]) == (2, 1)
    # A No SP2K repeated in another part is caught although each part is checked alone.
    assert second["masalah"] == [
        {"kolom": "no_sp2k", "pesan": "duplikat dengan baris 2 di file yang sama", "baris": "1003"}
    ]
    assert [part["show_mapping"] for part in ctx.parts] == [True, False]
    assert len((await db_session.scalars(select(ImportJob))).all()) == 2
    files = [part["job"]["output_file"]["filename"] for part in ctx.parts]
    assert files == [
        "Template-Import-Proyek-Rekap Tagihan-bagian-1.xlsx",
        "Template-Import-Proyek-Rekap Tagihan-bagian-2.xlsx",
    ]
    assert output_sheet(ctx, ctx.parts[0]["job"]).max_row == 1001


async def test_nothing_is_left_when_the_jobs_cannot_be_stored(
    ctx: ToolContext, source: StoredFile, db_session: AsyncSession, tmp_path: Path, monkeypatch
) -> None:
    async def fail() -> None:
        raise RuntimeError("database gone")

    monkeypatch.setattr(db_session, "commit", fail)
    with pytest.raises(RuntimeError, match="database gone"):
        await run(ctx, "apply_mapping", file_id=source.id, **MAPPING)
    assert list(tmp_path.glob("outputs/**/*.xlsx")) == []


@pytest.mark.parametrize(
    ("source", "part", "parts", "name"),
    [
        ("Rekap Tagihan 2026.xlsx", 1, 1, "Template-Import-Invoice-Rekap Tagihan 2026.xlsx"),
        ("Template-Import-Invoice-ICON-2026.xlsx", 1, 1, "Template-Import-Invoice-ICON-2026.xlsx"),
        ("data.csv", 2, 3, "Template-Import-Invoice-data-bagian-2.xlsx"),
    ],
)
def test_output_filenames(source: str, part: int, parts: int, name: str) -> None:
    assert output_filename(TEMPLATES["invoices"], source, part, parts) == name


def test_many_unknown_values_are_summed_up_for_the_model() -> None:
    """A file of new projects: each No SP2K is unknown, so each has its own message."""
    numbers = [f"SP2K-ICON-{n:03}" for n in range(1, 36)]
    lookups = tuple(
        Lookup("no_sp2k", number, "missing", None, (), (n + 2,)) for n, number in enumerate(numbers)
    )
    errors = tuple(
        RowError(n + 2, "no_sp2k", f"proyek dengan No SP2K '{number}' tidak ditemukan")
        for n, number in enumerate(numbers)
    )
    rows = [{"row": n + 2, "values": {}, "errors": {}} for n in range(35)]
    job = ImportJob(kind="invoices", rows=rows, mapping={"parts": 1}, validation={})

    output = summary(job, Validation((), errors, lookups, checked=0))

    assert (output["siap"], output["perlu_diperbaiki"]) == (0, 35)
    assert output["masalah_per_kolom"] == {"no_sp2k": {"baris": 35, "pesan_berbeda": 35}}
    assert len(output["masalah"]) == 20
    assert output["masalah_tidak_ditampilkan"] == {"pesan": 15, "baris": 15}
    unknown = output["nilai_tidak_dikenal"]["no_sp2k"]
    assert (unknown["jumlah"], unknown["nilai"]) == (35, numbers[:30])


def test_row_numbers_are_written_as_ranges() -> None:
    assert rows_text([9, 5, 6, 7, 12, 8]) == "5-9, 12"
    assert rows_text(list(range(1, 40, 2)), limit=3) == "1, 3, 5 (+17 baris lagi)"


async def test_the_model_converts_an_attached_file_through_the_chat(
    api: httpx2.AsyncClient, fake_claude: FakeClaude, fake_backend: FakeBackend
) -> None:
    fake_backend.reply("/api/projects", {"projects": [PROJECT]})
    fake_backend.reply("/api/deduction-types", {"deduction_types": []})
    fake_backend.reply("/api/invoices/import", dry_run(2))
    ref = (await upload(api, "Rekap Tagihan.xlsx", tagihan_xlsx())).json()
    conversation_id = (await api.post(URL)).json()["id"]
    fake_claude.call_tool("apply_mapping", {"file_id": ref["id"], **MAPPING})
    fake_claude.answer("2 baris siap, 2 perlu diperbaiki.")

    body = {"message": "Ubah ke template invoice", "file_ids": [ref["id"]]}
    stream = events(await api.post(f"{URL}/{conversation_id}/chat", json=body))

    names = [name for name, _ in stream]
    assert names[1:4] == ["tool_start", "tool_end", "import_proposal"]
    assert stream[2][1] == {"id": "toolu_1", "status": "done", "label": "Konversi ke template"}
    proposal = stream[3][1]
    assert set(proposal) == {"job", "show_mapping"}
    output = json.loads(fake_claude.body()["messages"][-1]["content"][0]["content"])
    assert output["job_id"] == proposal["job"]["id"]

    # The card is part of the stored answer, so it is there again after a reload.
    messages = (await api.get(f"{URL}/{conversation_id}/messages")).json()["messages"]
    parts = messages[-1]["parts"]
    assert [p["type"] for p in parts] == ["tool", "import_proposal", "text"]
    assert parts[1]["job"]["id"] == proposal["job"]["id"]
