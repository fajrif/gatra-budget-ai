"""The card's own actions: the fix buttons and "Upload ke Sistem" (/ai/v1/import-jobs)."""

import json
import uuid
from typing import Any

import anyio
import httpx2
import pytest
from sqlalchemy.ext.asyncio import AsyncSession

from app.agent.tools.registry import ToolContext, ToolError
from app.imports import mappings
from app.models import ImportJob, Message, StoredFile
from tests.auth import bearer, make_token
from tests.fake_backend import FakeBackend, Handler
from tests.fake_claude import FakeClaude
from tests.import_setup import JOB_KEYS, MAPPING, dry_run, run

URL = "/ai/v1/import-jobs"
IMPORT = "/api/invoices/import"
IMPORTED = {"total": 4, "created": 3, "updated": 1}
SP2K_FIX = {
    "label": "Pakai SP2K/DEMO/2026/001 (2 baris)",
    "patches": [
        {"row": 7, "field": "no_sp2k", "value": "SP2K/DEMO/2026/001"},
        {"row": 9, "field": "no_sp2k", "value": "SP2K/DEMO/2026/001"},
    ],
}


async def ready_job(
    ctx: ToolContext, source: StoredFile, fake_backend: FakeBackend, **more: Any
) -> str:
    """A job whose four rows all pass: 3 new invoices and INV/014 updated. more: other
    apply_mapping arguments (nama_template)."""
    job_id = (await run(ctx, "apply_mapping", file_id=source.id, **MAPPING, **more))["job_id"]
    fake_backend.reply(IMPORT, dry_run(3, updated=1))
    await run(
        ctx,
        "patch_rows",
        job_id=job_id,
        patches=[
            *SP2K_FIX["patches"],
            {"row": 7, "field": "tgl_tagihan", "value": "07/03/2026"},
            {"row": 7, "field": "status", "value": "Submit"},
        ],
    )
    ctx.parts.clear()
    return job_id


def backend_import(
    fake_backend: FakeBackend, real: Handler, dry: dict[str, Any] | None = None
) -> None:
    """The invoice import: dry runs answer `dry`, the real import is `real`."""
    checked = dry or dry_run(3, updated=1)

    def handle(request: httpx2.Request) -> httpx2.Response:
        if request.url.params.get("dry_run") == "true":
            return httpx2.Response(200, json=checked)
        return real(request)

    fake_backend.handle(IMPORT, handle)


def real_imports(fake_backend: FakeBackend) -> list[httpx2.Request]:
    return [
        request
        for request in fake_backend.requests
        if request.url.path == IMPORT and "dry_run" not in request.url.params
    ]


def answer(status_code: int, payload: Any) -> Handler:
    return lambda request: httpx2.Response(status_code, json=payload)


async def stored(session: AsyncSession, job_id: str) -> ImportJob:
    job = await session.get(ImportJob, uuid.UUID(job_id), populate_existing=True)
    assert job is not None
    return job


async def test_upload_imports_the_rows_once(
    api: httpx2.AsyncClient,
    ctx: ToolContext,
    source: StoredFile,
    db_session: AsyncSession,
    fake_backend: FakeBackend,
) -> None:
    job_id = await ready_job(ctx, source, fake_backend)
    backend_import(fake_backend, answer(200, IMPORTED))
    fake_backend.reply("/api/me", {"full_name": "Budi Santoso"})

    response = await api.post(f"{URL}/{job_id}/commit")

    assert response.status_code == 200
    card = response.json()
    assert set(card) == JOB_KEYS
    assert card["status"] == "committed"
    result = card["result"]
    assert (result["created"], result["updated"], result["committed_by"]) == (3, 1, "Budi Santoso")
    # Checked once more, then imported for real, with the names as the system spells them.
    (sent,) = real_imports(fake_backend)
    rows = json.loads(sent.content)["rows"]
    assert [row["row"] for row in rows] == [4, 5, 7, 9]
    assert {row["no_sp2k"] for row in rows} == {"SP2K/DEMO/2026/001"}

    job = await stored(db_session, job_id)
    assert (job.status, job.committed_at is not None) == ("committed", True)
    # Its format, new, is saved as a template too (test_import_mappings.py).
    assert job.validation["notes"] == [
        {
            "job_id": job_id,
            "template": "invoices",
            "aksi": "diupload user ke sistem",
            "dibuat": 3,
            "diperbarui": 1,
        },
        {
            "job_id": job_id,
            "template": "invoices",
            "aksi": mappings.NOTE_AUTO,
            "nama_template": "Invoice - Rekap Tagihan - Ver.1",
        },
    ]

    # Never twice: transactions and operational expenses always insert.
    again = await api.post(f"{URL}/{job_id}/commit")
    assert again.status_code == 409
    assert again.json()["error"].startswith("Job ini sudah diupload")
    patch = await api.patch(
        f"{URL}/{job_id}/rows", json={"patches": [{"row": 4, "field": "status", "value": ""}]}
    )
    assert patch.status_code == 409
    assert len(real_imports(fake_backend)) == 1


async def test_a_fix_button_corrects_the_job_and_the_model_hears_of_it(
    api: httpx2.AsyncClient,
    ctx: ToolContext,
    source: StoredFile,
    db_session: AsyncSession,
    fake_backend: FakeBackend,
    fake_claude: FakeClaude,
) -> None:
    job_id = (await run(ctx, "apply_mapping", file_id=source.id, **MAPPING))["job_id"]
    (part,) = ctx.parts
    issues = {(i["row"], i["field"]): i["fix"] for i in part["job"]["issues"]}
    assert issues == {
        (7, "no_sp2k"): SP2K_FIX,
        (7, "tgl_tagihan"): None,
        (7, "status"): None,
        (9, "no_sp2k"): SP2K_FIX,
    }
    # The answer that showed the card, stored as the chat stores it.
    assert ctx.conversation_id is not None
    for seq, role, display in (
        (1, "user", {"text": "Ubah ke template invoice", "files": []}),
        (2, "assistant", {"parts": [part], "status": "complete"}),
    ):
        db_session.add(
            Message(
                conversation_id=ctx.conversation_id,
                seq=seq,
                role=role,
                kind=role,
                api_content=[{"type": "text", "text": "..."}],
                display=display,
            )
        )
    await db_session.commit()
    fake_backend.reply(IMPORT, dry_run(3))

    response = await api.patch(f"{URL}/{job_id}/rows", json={"patches": SP2K_FIX["patches"]})

    assert response.status_code == 200
    card = response.json()
    assert [(i["row"], i["field"]) for i in card["issues"]] == [(7, "tgl_tagihan"), (7, "status")]
    assert card["applied_fixes"] == [
        {"row": 7, "description": "no_sp2k → SP2K/DEMO/2026/001"},
        {"row": 9, "description": "no_sp2k → SP2K/DEMO/2026/001"},
    ]
    # A reload shows the card as the job is now, not as it was when the answer was written.
    url = f"/ai/v1/conversations/{ctx.conversation_id}/messages"
    shown = (await api.get(url)).json()["messages"]
    assert shown[1]["parts"][0]["job"] == card

    # The model did not see the click: it is told in front of the user's next message.
    fake_claude.answer("Tinggal baris 7.")
    chat = f"/ai/v1/conversations/{ctx.conversation_id}/chat"
    await api.post(chat, json={"message": "Sudah saya perbaiki"})
    blocks = fake_claude.body()["messages"][-1]["content"]
    (note,) = [b["text"] for b in blocks if b["text"].startswith("Dari kartu: ")]
    assert json.loads(note.removeprefix("Dari kartu: ")) == [
        {
            "job_id": job_id,
            "template": "invoices",
            "aksi": "diperbaiki user lewat tombol di kartu",
            "perubahan": [
                "baris 7: no_sp2k → SP2K/DEMO/2026/001",
                "baris 9: no_sp2k → SP2K/DEMO/2026/001",
            ],
            "baris": 4,
            "perlu_diperbaiki": 1,
            "cek_sistem": {"baru": 3, "diperbarui": 0},
        }
    ]
    assert "notes" not in (await stored(db_session, job_id)).validation
    # Once only.
    fake_claude.answer("Oke")
    await api.post(chat, json={"message": "Terima kasih"})
    blocks = fake_claude.body()["messages"][-1]["content"]
    assert not [b for b in blocks if b["text"].startswith("Dari kartu: ")]


async def test_upload_stops_when_the_check_no_longer_matches_the_card(
    api: httpx2.AsyncClient,
    ctx: ToolContext,
    source: StoredFile,
    db_session: AsyncSession,
    fake_backend: FakeBackend,
) -> None:
    job_id = await ready_job(ctx, source, fake_backend)
    # Meanwhile another invoice of the file was entered in the system: it would be overwritten.
    backend_import(fake_backend, answer(200, IMPORTED), dry=dry_run(2, updated=2))

    response = await api.post(f"{URL}/{job_id}/commit")

    assert response.status_code == 409
    body = response.json()
    assert body["error"].startswith("Data di sistem berubah")
    assert (body["job"]["status"], body["job"]["dry_run"]["created"]) == ("validated", 2)
    assert real_imports(fake_backend) == []
    job = await stored(db_session, job_id)
    assert job.status == "validated"
    assert job.validation["notes"][-1]["aksi"].startswith("upload dibatalkan")


async def test_a_refused_upload_saves_nothing_and_can_be_sent_again(
    api: httpx2.AsyncClient,
    ctx: ToolContext,
    source: StoredFile,
    db_session: AsyncSession,
    fake_backend: FakeBackend,
) -> None:
    job_id = await ready_job(ctx, source, fake_backend)
    refusal = {"errors": [{"row": 9, "field": "no_invoice", "message": "sudah dipakai"}]}
    replies = [answer(422, {"error": "Validasi gagal"} | refusal), answer(200, IMPORTED)]
    backend_import(fake_backend, lambda request: replies.pop(0)(request))

    response = await api.post(f"{URL}/{job_id}/commit")

    assert response.status_code == 422
    body = response.json()
    assert body["error"] == "Upload ditolak oleh sistem. Tidak ada data yang disimpan."
    assert body["job"]["status"] == "failed"
    assert body["job"]["errors"] == refusal["errors"]
    job = await stored(db_session, job_id)
    assert job.validation["notes"][-1]["masalah"] == [
        {"baris": 9, "kolom": "no_invoice", "pesan": "sudah dipakai"}
    ]

    # Whatever the system had against it is gone: the user uploads again.
    again = await api.post(f"{URL}/{job_id}/commit")
    assert again.status_code == 200
    assert (again.json()["status"], again.json()["errors"]) == ("committed", [])
    assert len(real_imports(fake_backend)) == 2


async def test_an_upload_without_an_answer_is_not_taken_as_done_or_undone(
    api: httpx2.AsyncClient,
    ctx: ToolContext,
    source: StoredFile,
    db_session: AsyncSession,
    fake_backend: FakeBackend,
) -> None:
    job_id = await ready_job(ctx, source, fake_backend)

    def no_answer(request: httpx2.Request) -> httpx2.Response:
        raise httpx2.ReadTimeout("timed out", request=request)

    backend_import(fake_backend, no_answer)

    response = await api.post(f"{URL}/{job_id}/commit")

    assert response.status_code == 504
    body = response.json()
    assert "Periksa halaman Invoice sebelum mengupload lagi" in body["error"]
    assert (body["job"]["status"], body["job"]["errors"]) == ("failed", [])
    job = await stored(db_session, job_id)
    assert job.result == {"unknown": True}
    assert "sebelum mengupload lagi" in job.validation["notes"][-1]["saran"]


@pytest.mark.parametrize("failure", ["check", "import"])
async def test_a_backend_failure_leaves_the_job_as_it_was(
    failure: str,
    api: httpx2.AsyncClient,
    ctx: ToolContext,
    source: StoredFile,
    db_session: AsyncSession,
    fake_backend: FakeBackend,
) -> None:
    job_id = await ready_job(ctx, source, fake_backend)
    if failure == "check":

        def down(request: httpx2.Request) -> httpx2.Response:
            raise httpx2.ConnectError("refused", request=request)

        fake_backend.handle(IMPORT, down)
    else:
        backend_import(fake_backend, answer(500, {"error": "database error"}))

    response = await api.post(f"{URL}/{job_id}/commit")

    assert response.status_code == 502
    assert "Belum ada yang diupload" in response.json()["error"]
    assert (await stored(db_session, job_id)).status == "validated"


async def test_a_job_with_problems_cannot_be_uploaded(
    api: httpx2.AsyncClient,
    ctx: ToolContext,
    source: StoredFile,
    db_session: AsyncSession,
    fake_backend: FakeBackend,
) -> None:
    job_id = (await run(ctx, "apply_mapping", file_id=source.id, **MAPPING))["job_id"]

    response = await api.post(f"{URL}/{job_id}/commit")

    assert response.status_code == 409
    assert response.json()["error"].startswith("Masih ada baris yang perlu diperbaiki")
    assert (await stored(db_session, job_id)).status == "validated"
    assert real_imports(fake_backend) == []


async def test_a_patch_that_cannot_be_done_changes_nothing(
    api: httpx2.AsyncClient,
    ctx: ToolContext,
    source: StoredFile,
    db_session: AsyncSession,
) -> None:
    job_id = (await run(ctx, "apply_mapping", file_id=source.id, **MAPPING))["job_id"]
    rows = (await stored(db_session, job_id)).rows
    url = f"{URL}/{job_id}/rows"

    missing = await api.patch(url, json={"patches": [{"row": 99, "field": "status", "value": ""}]})
    assert (missing.status_code, missing.json()["error"]) == (400, "Baris 99 tidak ada di job ini")
    assert (await api.patch(url, json={"patches": []})).status_code == 422
    assert (await stored(db_session, job_id)).rows == rows

    # A failed patch_rows of the model releases the job at once, not at the end of its turn.
    with pytest.raises(ToolError):
        await run(ctx, "patch_rows", job_id=job_id, remove_rows=[99])
    with anyio.fail_after(10):
        assert (await api.get(f"{URL}/{job_id}")).status_code == 200
        fixed = await api.patch(url, json={"patches": [SP2K_FIX["patches"][0]]})
    assert fixed.status_code == 200


async def test_a_job_of_another_user_is_not_found(
    api: httpx2.AsyncClient, ctx: ToolContext, source: StoredFile
) -> None:
    job_id = (await run(ctx, "apply_mapping", file_id=source.id, **MAPPING))["job_id"]
    other = bearer(make_token(user_id=str(uuid.uuid4())))

    for method, path, body in (
        ("GET", "", None),
        ("PATCH", "/rows", {"patches": SP2K_FIX["patches"]}),
        ("POST", "/commit", None),
    ):
        response = await api.request(method, f"{URL}/{job_id}{path}", json=body, headers=other)
        assert (response.status_code, response.json()) == (
            404,
            {"error": "Hasil mapping tidak ditemukan"},
        )
    assert (await api.get(f"{URL}/{job_id}")).json()["id"] == job_id
