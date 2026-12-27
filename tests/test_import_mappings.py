"""Template mappings: saving a card's mapping, the master page's endpoints, using a template in
the chat (apply_template, the offer of inspect_file, @ in a message), the sample upload of
the master page's Upload Template (/ai/v1/import-mappings) and the format saved on its own
after an upload."""

import io
import json
import uuid
from pathlib import Path
from typing import Any

import httpx2
import pytest
from openpyxl import load_workbook
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.agent.sample import SAMPLE_PROMPT
from app.agent.tools.registry import ToolContext, ToolError
from app.api.chat import MAPPING_GONE
from app.api.import_jobs import SAMPLE
from app.imports import mappings
from app.llm.usage import Usage
from app.models import ImportJob, ImportMapping, Message, StoredFile, TokenUsage
from app.repositories import token_usage
from tests.auth import USER_ID, bearer, make_token
from tests.fake_backend import FakeBackend
from tests.fake_claude import FakeClaude
from tests.import_setup import JOB_KEYS, MAPPING, PROJECT, dry_run, run, stored_file
from tests.test_chat import events
from tests.test_import_jobs_api import IMPORTED, answer, backend_import, ready_job
from tests.test_mapping import HEADER, tagihan_xlsx

URL = "/ai/v1/import-mappings"
NAME = "Rekap Tagihan Invoice - Ver.1"
OTHER = bearer(make_token(user_id=str(uuid.uuid4())))  # another user
ADMIN = bearer(make_token(user_id=str(uuid.uuid4()), role="admin"))  # someone else, an admin
XLSX = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"


async def save(
    api: httpx2.AsyncClient,
    ctx: ToolContext,
    source: StoredFile,
    fake_backend: FakeBackend,
    name: str = NAME,
) -> dict[str, Any]:
    """Save the mapping of a clean card; the template, with the card's job_id."""
    job_id = await ready_job(ctx, source, fake_backend)
    fake_backend.reply("/api/me", {"full_name": "Budi Santoso"})
    response = await api.post(URL, json={"job_id": job_id, "name": name})
    assert response.status_code == 201, response.text
    return response.json() | {"job_id": job_id}


def changed_file(**cells: str) -> bytes:
    """The demo "Rekap Tagihan" with some cells written over, e.g. a header renamed."""
    book = load_workbook(io.BytesIO(tagihan_xlsx()))
    sheet = book["Rekap"]
    for cell, value in cells.items():
        sheet[cell] = value
    buffer = io.BytesIO()
    book.save(buffer)
    return buffer.getvalue()


async def attach(
    ctx: ToolContext, db_session: AsyncSession, tmp_path: Path, data: bytes
) -> StoredFile:
    assert ctx.conversation_id is not None and ctx.files is not None
    stored = await stored_file(db_session, tmp_path, ctx.conversation_id, data)
    ctx.files.files[stored.id] = stored
    return stored


async def user_names(
    db_session: AsyncSession, ctx: ToolContext, template: dict[str, Any], seq: int = 1
) -> None:
    """A message of the conversation in which the user named the template with @."""
    assert ctx.conversation_id is not None
    reference = {"id": template["id"], "name": template["name"]}
    text = f'Tolong gunakan template @"{template["name"]}"'
    db_session.add(
        Message(
            conversation_id=ctx.conversation_id,
            seq=seq,
            role="user",
            kind="user",
            api_content=[{"type": "text", "text": text}],
            display={"text": text, "files": [], "mappings": [reference]},
        )
    )
    await db_session.commit()


async def test_a_clean_card_is_saved_as_a_template(
    api: httpx2.AsyncClient,
    ctx: ToolContext,
    source: StoredFile,
    db_session: AsyncSession,
    fake_backend: FakeBackend,
) -> None:
    template = await save(api, ctx, source, fake_backend, name="  Rekap Tagihan   Invoice - Ver.1 ")

    assert template["name"] == NAME  # spacing tidied
    assert template["kind"] == "invoices"
    assert (template["source_filename"], template["sheet"]) == ("Rekap Tagihan.xlsx", "Rekap")
    assert (template["header_row"], template["headers"]) == (3, HEADER)
    assert template["created_by"] == "Budi Santoso"
    assert (template["use_count"], template["last_used_at"]) == (0, None)
    assert template["can_manage"] is True
    fields = {field["target"]: field for field in template["fields"]}
    assert fields["no_sp2k"] == {
        "source": "No SP2K (B)",
        "target": "no_sp2k",
        "note": "dicocokkan ke data proyek; sel kosong memakai nilai di atasnya",
    }
    assert fields["tgl_tagihan"]["note"] is None  # no example values of the sample file
    assert fields["metode_pembayaran"]["note"] == "“Kontrak” untuk semua baris"

    stored = await db_session.get(ImportMapping, uuid.UUID(template["id"]))
    assert stored is not None
    assert (stored.rule["last_row"], stored.rule["skip_rows"], stored.rule["year"]) == (
        None,
        [],
        None,
    )
    # The card now names the template, and the model hears of it at the next turn.
    card = (await api.get(f"/ai/v1/import-jobs/{template['job_id']}")).json()
    assert card["template"] == {
        "id": template["id"],
        "name": NAME,
        "differences": [],
        "origin": "saved",
        "constants": {"metode_pembayaran": "Kontrak"},
    }
    assert card["can_save_template"] is False  # it is one now
    job = await db_session.get(ImportJob, uuid.UUID(template["job_id"]), populate_existing=True)
    assert job is not None
    assert job.validation["notes"][-1]["aksi"] == "disimpan user sebagai template mapping"


async def test_a_template_name_is_checked_and_unique(
    api: httpx2.AsyncClient, ctx: ToolContext, source: StoredFile, fake_backend: FakeBackend
) -> None:
    await save(api, ctx, source, fake_backend)
    job_id = await ready_job(ctx, source, fake_backend)

    for name, code, message in [
        ("rekap tagihan  invoice - VER.1", 409, mappings.NAME_TAKEN),
        ("   ", 400, mappings.NAME_REQUIRED),
        ('Rekap "ICON"', 400, mappings.NAME_QUOTE),
        ("x" * 81, 400, mappings.NAME_TOO_LONG),
    ]:
        response = await api.post(URL, json={"job_id": job_id, "name": name})
        assert (response.status_code, response.json()) == (code, {"error": message})


async def test_only_a_card_without_problems_is_saved(
    api: httpx2.AsyncClient, ctx: ToolContext, source: StoredFile
) -> None:
    job_id = (await run(ctx, "apply_mapping", file_id=source.id, **MAPPING))["job_id"]

    response = await api.post(URL, json={"job_id": job_id, "name": NAME})

    assert (response.status_code, response.json()) == (409, {"error": mappings.NOT_CLEAN})
    assert (await api.get(URL)).json() == {"mappings": []}


async def test_everyone_sees_a_template_but_only_its_maker_or_an_admin_manages_it(
    api: httpx2.AsyncClient, ctx: ToolContext, source: StoredFile, fake_backend: FakeBackend
) -> None:
    template = await save(api, ctx, source, fake_backend)
    url = f"{URL}/{template['id']}"

    (seen,) = (await api.get(URL, headers=OTHER)).json()["mappings"]
    assert (seen["id"], seen["can_manage"]) == (template["id"], False)
    assert (await api.get(url, headers=ADMIN)).json()["can_manage"] is True
    refused = {"error": mappings.NOT_YOURS}
    response = await api.patch(url, json={"name": "Punya saya"}, headers=OTHER)
    assert (response.status_code, response.json()) == (403, refused)
    response = await api.delete(url, headers=OTHER)
    assert (response.status_code, response.json()) == (403, refused)

    response = await api.patch(url, json={"name": "Rekap ICON - Ver.2"}, headers=ADMIN)
    assert response.status_code == 200
    assert response.json()["name"] == "Rekap ICON - Ver.2"
    # The card made with it shows the new name.
    card = (await api.get(f"/ai/v1/import-jobs/{template['job_id']}")).json()
    assert card["template"]["name"] == "Rekap ICON - Ver.2"

    response = await api.delete(url)  # its maker
    assert response.status_code == 204
    assert (await api.get(url)).status_code == 404
    # The card that saved it may save it again (a card made with it: see the next test).
    card = (await api.get(f"/ai/v1/import-jobs/{template['job_id']}")).json()
    assert (card["template"], card["can_save_template"]) == (None, True)


async def test_a_rename_keeps_names_unique(
    api: httpx2.AsyncClient, ctx: ToolContext, source: StoredFile, fake_backend: FakeBackend
) -> None:
    first = await save(api, ctx, source, fake_backend)
    second = await save(api, ctx, source, fake_backend, name="Rekap Tagihan Invoice - Ver.2")

    taken = await api.patch(
        f"{URL}/{second['id']}", json={"name": " rekap tagihan invoice - ver.1"}
    )
    same = await api.patch(f"{URL}/{first['id']}", json={"name": "REKAP Tagihan Invoice - Ver.1"})

    assert (taken.status_code, taken.json()) == (409, {"error": mappings.NAME_TAKEN})
    assert (same.status_code, same.json()["name"]) == (200, "REKAP Tagihan Invoice - Ver.1")


async def test_a_template_is_used_only_once_the_user_named_it(
    api: httpx2.AsyncClient,
    ctx: ToolContext,
    source: StoredFile,
    db_session: AsyncSession,
    fake_backend: FakeBackend,
) -> None:
    template = await save(api, ctx, source, fake_backend)
    ctx.parts.clear()

    with pytest.raises(ToolError, match="belum disebut user"):
        await run(ctx, "apply_template", file_id=source.id, mapping_id=template["id"])

    await user_names(db_session, ctx, template)
    output = await run(ctx, "apply_template", file_id=source.id, mapping_id=template["id"])

    assert output["template_mapping"] == NAME
    assert output["nilai_tetap"] == {"metode_pembayaran": "Kontrak"}
    assert "perbedaan" not in output
    assert output["baris"] == 4  # the same rows as mapping it by hand
    (card,) = ctx.parts
    assert card["show_mapping"] is False
    assert card["job"]["template"] == {
        "id": template["id"],
        "name": NAME,
        "differences": [],
        "origin": "used",
        "constants": {"metode_pembayaran": "Kontrak"},
    }
    assert card["job"]["can_save_template"] is False
    used = (await api.get(f"{URL}/{template['id']}")).json()
    assert used["use_count"] == 1 and used["last_used_at"] is not None

    # Deleted, the template stays named on the card made with it: that is what it used.
    assert (await api.delete(f"{URL}/{template['id']}")).status_code == 204
    shown = (await api.get(f"/ai/v1/import-jobs/{card['job']['id']}")).json()
    assert shown["template"]["name"] == NAME


async def test_other_columns_may_differ_but_a_read_column_may_not(
    api: httpx2.AsyncClient,
    ctx: ToolContext,
    source: StoredFile,
    db_session: AsyncSession,
    fake_backend: FakeBackend,
    tmp_path: Path,
) -> None:
    template = await save(api, ctx, source, fake_backend)
    await user_names(db_session, ctx, template)
    extra = await attach(ctx, db_session, tmp_path, changed_file(J3="Keterangan"))
    renamed = await attach(ctx, db_session, tmp_path, changed_file(C3="Nomor Invoice"))

    output = await run(ctx, "apply_template", file_id=extra.id, mapping_id=template["id"])
    with pytest.raises(ToolError) as refused:
        await run(ctx, "apply_template", file_id=renamed.id, mapping_id=template["id"])

    differences = ["kolom “Keterangan” (J) baru di file ini, tidak dipakai"]
    assert output["perbedaan"] == differences
    assert ctx.parts[-1]["job"]["template"]["differences"] == differences
    assert "kolom C seharusnya “No. Tagihan”, di file “Nomor Invoice”" in str(refused.value)
    assert "petakan ulang dengan apply_mapping" in str(refused.value)


async def test_inspect_file_offers_a_template_the_user_may_then_accept(
    api: httpx2.AsyncClient,
    ctx: ToolContext,
    source: StoredFile,
    db_session: AsyncSession,
    fake_backend: FakeBackend,
) -> None:
    template = await save(api, ctx, source, fake_backend)

    described = await run(ctx, "inspect_file", file_id=source.id)

    offer = {"mapping_id": template["id"], "nama": NAME, "template": "invoices"}
    assert described["sheets"][0]["template_tersimpan"] == [offer]
    # The offer is stored with the turn; at the next turn (the user said yes) it may be used.
    assert ctx.conversation_id is not None
    result = {"type": "tool_result", "tool_use_id": "toolu_1", "content": json.dumps(described)}
    db_session.add(
        Message(
            conversation_id=ctx.conversation_id,
            seq=1,
            role="user",
            kind="tool_results",
            api_content=[result],
        )
    )
    await db_session.commit()
    output = await run(ctx, "apply_template", file_id=source.id, mapping_id=template["id"])
    assert output["template_mapping"] == NAME


async def test_a_named_template_reaches_the_model_and_stays_on_the_message(
    api: httpx2.AsyncClient,
    ctx: ToolContext,
    source: StoredFile,
    fake_backend: FakeBackend,
    fake_claude: FakeClaude,
) -> None:
    template = await save(api, ctx, source, fake_backend)
    conversation_id = (await api.post("/ai/v1/conversations")).json()["id"]
    url = f"/ai/v1/conversations/{conversation_id}/chat"
    text = f'Ini Tagihan Invoice ICON, tolong gunakan template @"{NAME}"'

    gone = await api.post(url, json={"message": text, "mapping_ids": [str(uuid.uuid4())]})
    fake_claude.answer("Silakan lampirkan filenya.")
    stream = events(await api.post(url, json={"message": text, "mapping_ids": [template["id"]]}))

    assert (gone.status_code, gone.json()) == (400, {"error": MAPPING_GONE})
    assert stream[-1][0] == "done"  # the refused message left no turn running
    note = {"mapping_id": template["id"], "nama": NAME, "template": "invoices"}
    sent = fake_claude.body()["messages"][0]["content"]
    assert {"type": "text", "text": f"Template mapping: {json.dumps(note)}"} in sent
    messages = (await api.get(f"/ai/v1/conversations/{conversation_id}/messages")).json()
    user = messages["messages"][0]
    assert user["mappings"] == [{"id": template["id"], "name": NAME}]


def sample_mapping(template: str = "invoices") -> Any:
    """The tool input the model sends for the uploaded sample (its file_id is in the request)."""

    def make(body: dict[str, Any]) -> dict[str, Any]:
        attachment = body["messages"][0]["content"][1]["text"]
        file_id = json.loads(attachment.removeprefix("Lampiran: "))["file_id"]
        return {"file_id": file_id, **MAPPING, "template": template}

    return make


async def test_a_sample_file_is_mapped_without_a_chat(
    api: httpx2.AsyncClient,
    db_session: AsyncSession,
    fake_backend: FakeBackend,
    fake_claude: FakeClaude,
) -> None:
    fake_backend.reply("/api/projects", {"projects": [PROJECT]})
    fake_backend.reply("/api/deduction-types", {"deduction_types": []})
    fake_backend.reply("/api/invoices/import", dry_run(2))
    fake_claude.call_tool_from("apply_mapping", sample_mapping())

    response = await api.post(
        f"{URL}/upload",
        files={"file": ("Rekap Tagihan.xlsx", tagihan_xlsx(), XLSX)},
        data={"kind": "invoices"},
    )

    assert response.status_code == 200, response.text
    job = response.json()
    assert set(job) == JOB_KEYS
    assert (job["total_rows"], job["issue_rows"], job["template"]) == (4, 2, None)
    stored = await db_session.get(ImportJob, uuid.UUID(job["id"]))
    assert stored is not None and stored.conversation_id is None
    request = fake_claude.body()
    assert len(fake_claude.requests) == 1  # it stops once the job exists
    assert request["system"] == SAMPLE_PROMPT
    assert [tool["name"] for tool in request["tools"]] == [
        "inspect_file",
        "read_rows",
        "apply_mapping",
    ]
    # Never uploaded; and with rows to fix, not saved as a template either.
    commit = await api.post(f"/ai/v1/import-jobs/{job['id']}/commit")
    assert (commit.status_code, commit.json()) == (409, {"error": SAMPLE})
    saved = await api.post(URL, json={"job_id": job["id"], "name": NAME})
    assert (saved.status_code, saved.json()) == (409, {"error": mappings.NOT_CLEAN})


async def test_a_sample_the_model_cannot_map_is_explained(
    api: httpx2.AsyncClient, db_session: AsyncSession, fake_claude: FakeClaude
) -> None:
    fake_claude.call_tool_from("apply_mapping", sample_mapping(template="projects"))
    fake_claude.answer("File ini tidak punya kolom No Invoice.")

    response = await api.post(
        f"{URL}/upload",
        files={"file": ("Rekap Tagihan.xlsx", tagihan_xlsx(), XLSX)},
        data={"kind": "invoices"},
    )

    assert (response.status_code, response.json()) == (
        422,
        {"error": "File ini tidak punya kolom No Invoice."},
    )
    (result,) = fake_claude.body()["messages"][-1]["content"]
    assert result["is_error"] is True
    assert result["content"] == "Petakan ke template invoices: itu yang dipilih user"
    # Both responses count toward the user's daily quota, though nothing was mapped.
    used = await db_session.scalar(select(TokenUsage.requests).where(TokenUsage.user_id == USER_ID))
    assert used == 2


async def test_a_used_up_quota_refuses_a_sample_before_claude_is_asked(
    api: httpx2.AsyncClient, db_session: AsyncSession, fake_claude: FakeClaude
) -> None:
    await token_usage.add(db_session, USER_ID, Usage(requests=1, output_tokens=1_000_000))
    await db_session.commit()

    response = await api.post(
        f"{URL}/upload",
        files={"file": ("Rekap Tagihan.xlsx", tagihan_xlsx(), XLSX)},
        data={"kind": "invoices"},
    )

    assert response.status_code == 429
    assert fake_claude.requests == []
    assert await db_session.scalar(select(func.count()).select_from(StoredFile)) == 0


async def upload(api: httpx2.AsyncClient, fake_backend: FakeBackend, job_id: str) -> dict[str, Any]:
    """The card's "Upload ke Sistem"; the card after it."""
    backend_import(fake_backend, answer(200, IMPORTED))
    fake_backend.reply("/api/me", {"full_name": "Budi Santoso"})
    response = await api.post(f"/ai/v1/import-jobs/{job_id}/commit")
    assert response.status_code == 200, response.text
    card = response.json()
    assert card["status"] == "committed"
    return card


async def test_an_uploaded_format_is_saved_as_its_next_version(
    api: httpx2.AsyncClient,
    ctx: ToolContext,
    source: StoredFile,
    db_session: AsyncSession,
    fake_backend: FakeBackend,
    tmp_path: Path,
) -> None:
    named = 'Rekap "Tagihan" Invoice ICON - Ver.3'  # the quotes and the version are dropped
    first = await ready_job(ctx, source, fake_backend, nama_template=named)
    assert (await api.get(f"/ai/v1/import-jobs/{first}")).json()["can_save_template"] is True

    card = await upload(api, fake_backend, first)

    saved = card["template"]
    assert saved == {
        "id": saved["id"],
        "name": "Rekap Tagihan Invoice ICON - Ver.1",
        "differences": [],
        "origin": "auto",
        "constants": {"metode_pembayaran": "Kontrak"},
    }
    assert card["can_save_template"] is False
    template = (await api.get(f"{URL}/{saved['id']}")).json()
    assert (template["created_by"], template["headers"]) == ("Budi Santoso", HEADER)
    assert (template["use_count"], template["can_manage"]) == (0, True)
    job = await db_session.get(ImportJob, uuid.UUID(first), populate_existing=True)
    assert job is not None
    assert job.validation["notes"][-1] == {
        "job_id": first,
        "template": "invoices",
        "aksi": mappings.NOTE_AUTO,
        "nama_template": "Rekap Tagihan Invoice ICON - Ver.1",
    }
    assert await mappings.auto_save(db_session, ctx.backend, ctx.user, job) is None  # once

    # The same header row again: a template has it already.
    again = await upload(
        api, fake_backend, await ready_job(ctx, source, fake_backend, nama_template="Lain")
    )
    assert (again["template"], again["can_save_template"]) == (None, True)

    # A changed format (a column more) becomes the next version.
    changed = await attach(ctx, db_session, tmp_path, changed_file(J3="Keterangan"))
    third = await ready_job(ctx, changed, fake_backend, nama_template="Rekap Tagihan Invoice ICON")
    card = await upload(api, fake_backend, third)
    assert card["template"]["name"] == "Rekap Tagihan Invoice ICON - Ver.2"
    listed = (await api.get(URL)).json()["mappings"]
    assert [item["name"] for item in listed] == [
        "Rekap Tagihan Invoice ICON - Ver.2",
        "Rekap Tagihan Invoice ICON - Ver.1",
    ]

    # Deleted from the card, it may be saved by hand again.
    assert (await api.delete(f"{URL}/{saved['id']}")).status_code == 204
    shown = (await api.get(f"/ai/v1/import-jobs/{first}")).json()
    assert (shown["template"], shown["can_save_template"]) == (None, True)


async def test_an_upload_stays_done_when_its_format_cannot_be_saved(
    api: httpx2.AsyncClient,
    ctx: ToolContext,
    source: StoredFile,
    fake_backend: FakeBackend,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    job_id = await ready_job(ctx, source, fake_backend, nama_template="Rekap ICON")

    async def broken(*args: Any) -> None:
        raise RuntimeError("the template could not be stored")

    monkeypatch.setattr(mappings, "auto_save", broken)
    card = await upload(api, fake_backend, job_id)

    assert (card["template"], card["can_save_template"]) == (None, True)
    assert card["result"]["created"] == 3
    assert (await api.get(URL)).json()["mappings"] == []


@pytest.mark.parametrize(
    ("named", "base"),
    [
        ('Rekap "ICON"  Tagihan - Ver.3', "Rekap ICON Tagihan"),
        ("Laporan Biaya Versi 2", "Laporan Biaya"),
        ("Driver 2", "Driver 2"),
        (None, "Invoice - Rekap Tagihan"),  # the template and the file
        (" ver.4 ", "Invoice - Rekap Tagihan"),
    ],
)
def test_the_name_a_format_is_saved_under(named: str | None, base: str) -> None:
    mapping: dict[str, Any] = {"source_filename": "Rekap Tagihan.xlsx", "template_name": named}
    assert mappings._base_name(ImportJob(kind="invoices", mapping=mapping)) == base


def test_a_long_name_leaves_room_for_the_version() -> None:
    job = ImportJob(kind="invoices", mapping={"template_name": "Rekap " * 40})
    base = mappings._base_name(job)
    assert len(base) <= mappings.BASE_MAX
    assert len(f"{base}{mappings.VERSION_JOIN}9999") <= mappings.NAME_MAX
