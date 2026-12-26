import hashlib
import io
import json
import uuid
from datetime import UTC, datetime, timedelta
from pathlib import Path

import httpx2
import pytest
from openpyxl import Workbook
from sqlalchemy import func, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.agent.prompts import today_note
from app.api.chat import ATTACHMENT_GONE
from app.files.upload import clean_filename
from app.models import Message, StoredFile
from tests.auth import USER_ID, bearer, make_token
from tests.fake_claude import FakeClaude
from tests.test_chat import events

FILES = "/ai/v1/files"
URL = "/ai/v1/conversations"
XLSX = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"


def workbook(*sheets: str) -> bytes:
    book = Workbook()
    book.active.title = sheets[0]  # pyright: ignore[reportOptionalMemberAccess]
    for name in sheets[1:]:
        book.create_sheet(name)
    buffer = io.BytesIO()
    book.save(buffer)
    return buffer.getvalue()


async def upload(api: httpx2.AsyncClient, name: str, data: bytes) -> httpx2.Response:
    # The browser's content type is ignored: the server looks at the bytes.
    return await api.post(FILES, files={"file": (name, data, "application/octet-stream")})


def stored_paths(data_dir: Path) -> list[Path]:
    return [p for p in data_dir.rglob("*") if p.is_file()] if data_dir.exists() else []


async def test_an_excel_upload_is_stored_for_its_owner(
    api: httpx2.AsyncClient, db_session: AsyncSession, data_dir: Path
) -> None:
    data = workbook("Data", "Petunjuk")

    response = await upload(api, "Rekap Invoice.xlsx", data)

    assert response.status_code == 201
    body = response.json()
    assert body == {
        "id": body["id"],
        "kind": "source",
        "filename": "Rekap Invoice.xlsx",
        "size_bytes": len(data),
        "sheet_count": 2,
    }
    stored = await db_session.get_one(StoredFile, uuid.UUID(body["id"]))
    assert (stored.user_id, stored.conversation_id) == (USER_ID, None)
    assert (stored.content_type, stored.sha256) == (XLSX, hashlib.sha256(data).hexdigest())
    lifetime = stored.expires_at - datetime.now(UTC)
    assert timedelta(days=6, hours=23) < lifetime <= timedelta(days=7)
    assert stored.storage_path == f"uploads/{USER_ID}/{stored.id}.xlsx"
    assert (data_dir / stored.storage_path).read_bytes() == data


async def test_a_csv_upload_has_no_sheets(
    api: httpx2.AsyncClient, db_session: AsyncSession
) -> None:
    response = await upload(api, "biaya.csv", b"tanggal,jumlah\n2026-01-05,1500000\n")

    assert response.status_code == 201
    assert response.json()["sheet_count"] is None
    stored = await db_session.get_one(StoredFile, uuid.UUID(response.json()["id"]))
    assert stored.content_type == "text/csv"


@pytest.mark.parametrize(
    ("name", "data", "error"),
    [
        ("makro.xlsm", workbook("Data"), "Format .xlsm tidak didukung (berisi macro)"),
        ("catatan.txt", b"halo", "Format .txt tidak didukung. Gunakan .xlsx, .xls atau .csv."),
        ("tanpa-ekstensi", b"halo", "File tanpa ekstensi tidak didukung"),
        ("kosong.xlsx", b"", "File ini kosong."),
        ("kosong.csv", b" \n\n", "File ini kosong."),
        ("palsu.xlsx", b"no_sp2k,nilai\nA,1\n", "Isi file ini bukan Excel"),
        ("rusak.xlsx", b"PK\x03\x04" + b"\x00" * 200, "File Excel ini rusak"),
        ("rusak.xls", b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1" + b"\x01" * 200, "File Excel ini rusak"),
        ("biner.csv", b"a,b\x00\x01", "File .csv ini tidak berisi teks"),
    ],
)
async def test_a_file_that_is_not_a_real_spreadsheet_is_refused(
    api: httpx2.AsyncClient,
    db_session: AsyncSession,
    data_dir: Path,
    name: str,
    data: bytes,
    error: str,
) -> None:
    response = await upload(api, name, data)

    assert response.status_code == 400
    assert response.json()["error"].startswith(error)
    assert await db_session.scalar(select(func.count()).select_from(StoredFile)) == 0
    assert stored_paths(data_dir) == []


async def test_a_file_over_the_limit_is_refused(api: httpx2.AsyncClient, data_dir: Path) -> None:
    response = await upload(api, "besar.csv", b"a" * (10 * 1024 * 1024 + 1))

    assert response.status_code == 413
    assert response.json() == {"error": "Ukuran file lebih dari 10 MB."}
    assert stored_paths(data_dir) == []


@pytest.mark.parametrize(
    ("raw", "clean"),
    [
        ("C:\\Users\\budi\\Rekap\x07 Maret.xlsx", "Rekap Maret.xlsx"),
        ("../../etc/passwd.csv", "passwd.csv"),
        ("a" * 300 + ".xlsx", "a" * 250 + ".xlsx"),
        (None, ""),
    ],
)
def test_the_filename_loses_folders_control_characters_and_length(
    raw: str | None, clean: str
) -> None:
    assert clean_filename(raw) == clean


async def test_the_owner_downloads_the_file_as_uploaded(api: httpx2.AsyncClient) -> None:
    data = workbook("Data")
    file_id = (await upload(api, "Rekap Maret 2026.xlsx", data)).json()["id"]

    response = await api.get(f"{FILES}/{file_id}/download")

    assert response.status_code == 200
    assert response.content == data
    assert response.headers["content-type"] == XLSX
    assert response.headers["content-disposition"] == (
        "attachment; filename*=utf-8''Rekap%20Maret%202026.xlsx"
    )
    assert response.headers["cache-control"] == "private, no-store"


async def test_someone_elses_expired_or_missing_file_is_not_found(
    api: httpx2.AsyncClient, db_session: AsyncSession, data_dir: Path
) -> None:
    file_id = (await upload(api, "rekap.csv", b"a,b\n1,2\n")).json()["id"]
    download = f"{FILES}/{file_id}/download"
    gone = {"error": "File tidak ditemukan atau sudah kedaluwarsa. Unggah ulang file-nya."}

    other = bearer(make_token(user_id=str(uuid.uuid4())))
    assert (await api.get(download, headers=other)).json() == gone

    [path] = stored_paths(data_dir)
    path.unlink()
    assert (await api.get(download)).json() == gone

    await db_session.execute(
        update(StoredFile).values(expires_at=datetime.now(UTC) - timedelta(minutes=1))
    )
    await db_session.commit()
    response = await api.get(download)
    assert (response.status_code, response.json()) == (404, gone)


async def test_an_attached_file_goes_with_the_message(
    api: httpx2.AsyncClient, db_session: AsyncSession, fake_claude: FakeClaude
) -> None:
    ref = (await upload(api, "Rekap Invoice.xlsx", workbook("Data", "Petunjuk"))).json()
    conversation_id = (await api.post(URL)).json()["id"]
    fake_claude.answer("Membaca isi file belum tersedia.")

    response = await api.post(
        f"{URL}/{conversation_id}/chat",
        json={"message": "Ubah file ini ke template", "file_ids": [ref["id"]]},
    )

    meta = events(response)[0][1]
    assert meta["user_message"]["files"] == [ref]
    assert meta["conversation"]["title"] == "Konversi Rekap Invoice"
    assert meta["conversation"]["source_filename"] == "Rekap Invoice.xlsx"
    size_kb = round(ref["size_bytes"] / 1024)
    note = {"file_id": ref["id"], "nama": "Rekap Invoice.xlsx", "sheet": 2, "ukuran_kb": size_kb}
    assert fake_claude.body()["messages"][-1]["content"] == [
        today_note(),
        {"type": "text", "text": f"Lampiran: {json.dumps(note)}"},
        {"type": "text", "text": "Ubah file ini ke template"},
    ]
    user, _ = (await api.get(f"{URL}/{conversation_id}/messages")).json()["messages"]
    assert user["files"] == [ref]
    stored = await db_session.get_one(StoredFile, uuid.UUID(ref["id"]))
    assert str(stored.conversation_id) == conversation_id


async def test_a_file_cannot_be_attached_elsewhere_or_when_unknown(
    api: httpx2.AsyncClient, db_session: AsyncSession, fake_claude: FakeClaude
) -> None:
    file_id = (await upload(api, "rekap.csv", b"a,b\n1,2\n")).json()["id"]
    first = (await api.post(URL)).json()["id"]
    second = (await api.post(URL)).json()["id"]
    fake_claude.answer("Oke")
    attach = {"message": "Ini filenya", "file_ids": [file_id]}
    await api.post(f"{URL}/{first}/chat", json=attach)

    for body in (attach, {"message": "Ini filenya", "file_ids": [str(uuid.uuid4())]}):
        response = await api.post(f"{URL}/{second}/chat", json=body)
        assert (response.status_code, response.json()) == (400, {"error": ATTACHMENT_GONE})

    stored = await db_session.scalars(
        select(Message.seq).where(Message.conversation_id == uuid.UUID(second))
    )
    assert list(stored) == []
    # The refused message left no lock behind: the conversation still takes a message.
    fake_claude.answer("Halo")
    response = await api.post(f"{URL}/{second}/chat", json={"message": "Halo"})
    assert events(response)[-1][0] == "done"


async def test_deleting_a_conversation_deletes_its_files(
    api: httpx2.AsyncClient, fake_claude: FakeClaude, data_dir: Path
) -> None:
    file_id = (await upload(api, "rekap.csv", b"a,b\n1,2\n")).json()["id"]
    conversation_id = (await api.post(URL)).json()["id"]
    fake_claude.answer("Oke")
    await api.post(f"{URL}/{conversation_id}/chat", json={"message": "x", "file_ids": [file_id]})
    assert len(stored_paths(data_dir)) == 1

    assert (await api.delete(f"{URL}/{conversation_id}")).status_code == 204

    assert stored_paths(data_dir) == []
    assert (await api.get(f"{FILES}/{file_id}/download")).status_code == 404
