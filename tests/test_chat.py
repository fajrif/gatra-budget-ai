import json
import logging
from datetime import UTC, datetime
from typing import Any

import httpx2
import pytest
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.agent.prompts import today_note
from app.models import Conversation, Message
from tests.auth import USER_ID, bearer, make_token
from tests.fake_backend import FakeBackend
from tests.fake_claude import FakeClaude
from tests.fake_readonly import FakeReadOnlyDB

URL = "/ai/v1/conversations"


def events(response: httpx2.Response) -> list[tuple[str, Any]]:
    """The (event, data) pairs of an SSE response; keepalive comments are skipped."""
    parsed = []
    for block in response.text.split("\n\n"):
        fields = dict(line.split(": ", 1) for line in block.splitlines() if ": " in line)
        if "event" in fields:
            parsed.append((fields["event"], json.loads(fields["data"])))
    return parsed


async def new_conversation(api: httpx2.AsyncClient) -> str:
    return (await api.post(URL)).json()["id"]


async def test_answer_is_streamed_and_both_messages_are_stored(
    api: httpx2.AsyncClient, fake_claude: FakeClaude
) -> None:
    fake_claude.answer("Halo, ", "ada yang bisa saya bantu?")
    conversation_id = await new_conversation(api)

    response = await api.post(f"{URL}/{conversation_id}/chat", json={"message": "Halo"})

    stream = events(response)
    assert [name for name, _ in stream] == ["meta", "text_delta", "text_delta", "usage", "done"]
    meta = stream[0][1]
    assert meta["user_message"]["text"] == "Halo"
    assert meta["conversation"]["title"] == "Halo"  # named after the first message

    user, assistant = (await api.get(f"{URL}/{conversation_id}/messages")).json()["messages"]
    assert user["id"] == meta["user_message"]["id"]
    assert assistant["id"] == meta["assistant_message_id"]
    assert assistant["parts"] == [{"type": "text", "text": "Halo, ada yang bisa saya bantu?"}]
    assert assistant["status"] == "complete"


async def test_history_is_sent_back_unchanged(
    api: httpx2.AsyncClient, fake_claude: FakeClaude
) -> None:
    fake_claude.answer("Jawaban pertama")
    fake_claude.answer("Jawaban kedua")
    conversation_id = await new_conversation(api)
    await api.post(f"{URL}/{conversation_id}/chat", json={"message": "Pertanyaan 1"})
    await api.post(f"{URL}/{conversation_id}/chat", json={"message": "Pertanyaan 2"})

    first, second = fake_claude.body(0), fake_claude.body(1)
    assert second["thinking"]["block_binding"] == {"prefix_mismatch_behavior": "drop_block"}
    # Append-only: the first request's messages, the stored answer with its thinking block
    # (signature included) exactly as received, then the new question.
    assert second["messages"] == [
        *first["messages"],
        {
            "role": "assistant",
            "content": [
                {"type": "thinking", "thinking": "", "signature": "sig-1"},
                {"type": "text", "text": "Jawaban pertama"},
            ],
        },
        {"role": "user", "content": [today_note(), {"type": "text", "text": "Pertanyaan 2"}]},
    ]


async def test_overloaded_api_ends_the_turn_with_a_retryable_error(
    api: httpx2.AsyncClient, fake_claude: FakeClaude
) -> None:
    fake_claude.fail(529, "overloaded_error")
    conversation_id = await new_conversation(api)

    stream = events(await api.post(f"{URL}/{conversation_id}/chat", json={"message": "Halo"}))
    name, data = stream[-1]
    assert (name, data["retryable"]) == ("error", True)
    assistant = (await api.get(f"{URL}/{conversation_id}/messages")).json()["messages"][-1]
    assert assistant["status"] == "error"
    assert assistant["parts"][-1]["type"] == "notice"

    # The turn lock was released, and the failed (empty) answer is not sent to Claude.
    fake_claude.answer("Sudah normal")
    stream = events(await api.post(f"{URL}/{conversation_id}/chat", json={"message": "Lagi"}))
    assert stream[-1][0] == "done"
    assert [m["role"] for m in fake_claude.body()["messages"]] == ["user", "user"]


async def test_a_running_turn_blocks_a_second_one(
    api: httpx2.AsyncClient, db_session: AsyncSession
) -> None:
    busy = Conversation(user_id=USER_ID, title="Sibuk", turn_started_at=datetime.now(UTC))
    db_session.add(busy)
    await db_session.commit()

    response = await api.post(f"{URL}/{busy.id}/chat", json={"message": "Halo"})

    assert response.status_code == 409
    assert response.json() == {"error": "Percakapan ini masih menjawab pesan sebelumnya"}


async def test_an_empty_message_is_rejected(api: httpx2.AsyncClient) -> None:
    conversation_id = await new_conversation(api)

    response = await api.post(f"{URL}/{conversation_id}/chat", json={"message": "   "})

    assert response.status_code == 422
    body = response.json()
    assert body["error"] == "Data permintaan tidak valid"
    assert body["errors"][0]["loc"] == ["body", "message"]


@pytest.mark.parametrize(("chosen", "used"), [(None, "low"), ("high", "high")])
async def test_haiku_gets_the_chosen_effort_and_no_fallback(
    api: httpx2.AsyncClient,
    fake_claude: FakeClaude,
    db_session: AsyncSession,
    chosen: str | None,
    used: str,
) -> None:
    fake_claude.answer("Oke")
    conversation_id = await new_conversation(api)

    await api.post(f"{URL}/{conversation_id}/chat", json={"message": "Halo", "effort": chosen})

    body = fake_claude.body()
    assert (body["model"], body["output_config"]) == ("claude-haiku-5-5", {"effort": used})
    assert "fallbacks" not in body  # Haiku 5.5 has no server-side fallback
    assert fake_claude.betas() == ["thinking-binding-controls-2026-08-01"]
    stored = await db_session.scalar(select(Message.effort).where(Message.role == "assistant"))
    assert stored == used


async def test_sonnet_gets_the_server_side_fallback(
    api: httpx2.AsyncClient, fake_claude: FakeClaude, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("LLM_MODEL", "claude-sonnet-5-6")  # Settings are read per request
    fake_claude.answer("Oke")
    conversation_id = await new_conversation(api)

    await api.post(f"{URL}/{conversation_id}/chat", json={"message": "Halo"})

    assert fake_claude.body()["fallbacks"] == "default"
    assert "server-side-fallback-2026-07-01" in fake_claude.betas()


async def test_an_unknown_effort_is_rejected(api: httpx2.AsyncClient) -> None:
    conversation_id = await new_conversation(api)

    body = {"message": "Halo", "effort": "turbo"}
    response = await api.post(f"{URL}/{conversation_id}/chat", json=body)

    assert response.status_code == 422
    assert response.json()["errors"][0]["loc"] == ["body", "effort"]


PROJECT = {
    "id": "7f1c0c1e-0000-4000-8000-000000000001",
    "no_sp2k": "SP2K/DEMO/2026/004",
    "judul_pekerjaan": "Jasa EOS Sumut Jan-Jun 2026",
    "client": {"name": "ICON+"},
    "nilai_pekerjaan": 997500000,
    "tanggal_mulai": "2026-01-01",
    "tanggal_selesai": "2026-06-30",
    "contract_status": "ongoing",
    "days_remaining": 40,
    "created_by": "admin@example.com",
}


async def test_a_tool_call_runs_and_its_result_goes_back_to_claude(
    api: httpx2.AsyncClient, fake_claude: FakeClaude, fake_backend: FakeBackend
) -> None:
    fake_backend.reply("/api/projects", {"projects": [PROJECT], "pagination": {}})
    fake_claude.call_tool("list_projects", {"contract_status": "ongoing"})
    fake_claude.answer("Ada 1 proyek yang sedang berjalan.")
    conversation_id = await new_conversation(api)

    body = {"message": "Proyek apa yang sedang berjalan?"}
    stream = events(await api.post(f"{URL}/{conversation_id}/chat", json=body))

    names = [name for name, _ in stream]
    assert names == ["meta", "tool_start", "tool_end", "text_delta", "usage", "done"]
    assert stream[2][1] == {"id": "toolu_1", "status": "done", "label": "Data proyek"}
    # The backend was called with the user's own token and the model's filter.
    sent = fake_backend.requests[0]
    assert sent.headers["Authorization"] == api.headers["Authorization"]
    assert sent.url.params["contract_status"] == "ongoing"
    # The second request ends with the tool call and its result, totals computed by us.
    *_, call, result = fake_claude.body(1)["messages"]
    assert call["content"][-1]["type"] == "tool_use"
    output = json.loads(result["content"][0]["content"])
    assert (output["count"], output["total_nilai_pekerjaan"]) == (1, 997500000)
    assert "created_by" not in output["projects"][0]

    # The user sees one answer (tool chip, then text); the tool round is stored hidden...
    shown = (await api.get(f"{URL}/{conversation_id}/messages")).json()["messages"]
    assert [part["type"] for part in shown[-1]["parts"]] == ["tool", "text"]
    assert len(shown) == 2
    # ...and replayed unchanged in the next turn.
    fake_claude.answer("Sama-sama")
    await api.post(f"{URL}/{conversation_id}/chat", json={"message": "Terima kasih"})
    roles = [m["role"] for m in fake_claude.body()["messages"]]
    assert roles == ["user", "assistant", "user", "assistant", "user"]


async def test_an_invalid_tool_input_goes_back_as_an_error(
    api: httpx2.AsyncClient, fake_claude: FakeClaude, fake_backend: FakeBackend
) -> None:
    fake_claude.call_tool("list_projects", {"contract_status": "berjalan"})
    fake_claude.answer("Saya coba dengan filter yang benar.")
    conversation_id = await new_conversation(api)

    stream = events(await api.post(f"{URL}/{conversation_id}/chat", json={"message": "Proyek?"}))

    assert stream[2][1]["status"] == "error"
    assert fake_backend.requests == []  # the tool never ran
    result = fake_claude.body(1)["messages"][-1]["content"][0]
    assert result["is_error"] is True
    assert "contract_status" in result["content"]


INVOICES = [
    {
        "id": "inv-1",
        "no_invoice": "DEMO-SMU2-10",
        "nama_invoice": "Tagihan Oktober 2026",
        "project": {"judul_pekerjaan": "Jasa EOS Sumut Jul-Des 2026", "no_sp2k": "SP2K/005"},
        "nilai": 190000000,
        "status": "Submit",
        "tgl_tagihan": "2026-11-05",
        "nilai_penerimaan": None,
        "metode_pembayaran": "Kontrak",
        "periode_tagihan": ["2026-10"],
        "manajemen_fee": 9500000,
    },
    {
        "id": "inv-2",
        "no_invoice": "DEMO-BTM1-04",
        "nama_invoice": "Tagihan SPR Sep-Okt 2026",
        "project": {"judul_pekerjaan": "Pengadaan TAD Batam Mar-Des 2026", "no_sp2k": "SP2K/006"},
        "nilai": 300000000,
        "status": "Submit",
        "tgl_tagihan": "2026-11-10",
        "nilai_penerimaan": None,
        "metode_pembayaran": "SPR",
        "periode_tagihan": ["2026-09", "2026-10"],
        "manajemen_fee": 15000000,
    },
]


async def test_show_table_sends_the_real_rows_and_totals(
    api: httpx2.AsyncClient, fake_claude: FakeClaude, fake_backend: FakeBackend
) -> None:
    fake_backend.reply("/api/invoices", {"invoices": INVOICES, "pagination": {}})
    fake_claude.call_tool("list_invoices", {"status": "Submit"}, tool_id="toolu_1")
    columns = [
        {"key": "no_invoice", "label": "No Invoice", "sub_key": "proyek"},
        {"key": "nilai", "label": "Nilai", "type": "currency"},
    ]
    table_input = {
        "dataset_id": "toolu_1",  # a dataset is named after the call that fetched it
        "title": "Invoice belum dibayar",
        "columns": columns,
        "total_of": ["nilai"],
    }
    fake_claude.call_tool("show_table", table_input, tool_id="toolu_2")
    fake_claude.answer("Dua invoice belum dibayar.")
    conversation_id = await new_conversation(api)

    body = {"message": "Invoice mana yang belum dibayar?"}
    stream = events(await api.post(f"{URL}/{conversation_id}/chat", json=body))

    # show_table has no chip; its table arrives as a "table" event.
    names = [name for name, _ in stream]
    assert names == ["meta", "tool_start", "tool_end", "table", "text_delta", "usage", "done"]
    table = stream[3][1]["table"]
    assert table["rows"][1] == {
        "no_invoice": "DEMO-BTM1-04",
        "proyek": "Pengadaan TAD Batam Mar-Des 2026",
        "nilai": 300000000,
    }
    assert table["total_row"] == {"no_invoice": "Total", "proyek": None, "nilai": 490000000}
    assert table["row_count"] == 2
    # The model got totals, never the fee; the date came first in the user message.
    first = fake_claude.body(0)["messages"][-1]["content"][0]["text"]
    assert first.startswith("Tanggal hari ini: ")
    output = json.loads(fake_claude.body(1)["messages"][-1]["content"][0]["content"])
    assert output["total_belum_dibayar"] == 490000000
    assert "manajemen_fee" not in output["invoices"][0]

    shown = (await api.get(f"{URL}/{conversation_id}/messages")).json()["messages"]
    assert [part["type"] for part in shown[-1]["parts"]] == ["tool", "table", "text"]


async def test_show_table_needs_a_dataset_from_this_answer(
    api: httpx2.AsyncClient, fake_claude: FakeClaude
) -> None:
    columns = [{"key": "no_invoice", "label": "No Invoice"}]
    table_input = {"dataset_id": "toolu_lama", "title": "Invoice", "columns": columns}
    fake_claude.call_tool("show_table", table_input)
    fake_claude.answer("Saya ambil datanya dulu.")
    conversation_id = await new_conversation(api)

    stream = events(await api.post(f"{URL}/{conversation_id}/chat", json={"message": "Tabel"}))

    assert "table" not in [name for name, _ in stream]
    result = fake_claude.body(1)["messages"][-1]["content"][0]
    assert result["is_error"] is True
    assert "toolu_lama tidak ada" in result["content"]


async def test_text_of_two_rounds_is_kept_apart(
    api: httpx2.AsyncClient, fake_claude: FakeClaude, fake_backend: FakeBackend
) -> None:
    fake_backend.reply("/api/projects", {"projects": [PROJECT], "pagination": {}})
    fake_claude.call_tool("list_projects", {}, text="Saya cek dulu.")
    fake_claude.answer("Ada 1 proyek.")
    conversation_id = await new_conversation(api)

    stream = events(await api.post(f"{URL}/{conversation_id}/chat", json={"message": "Proyek?"}))

    deltas = [data["text"] for name, data in stream if name == "text_delta"]
    assert deltas == ["Saya cek dulu.", "Ada 1 proyek."]  # a chip sits between them
    shown = (await api.get(f"{URL}/{conversation_id}/messages")).json()["messages"][-1]
    assert [p["type"] for p in shown["parts"]] == ["text", "tool", "text"]


async def test_text_of_the_next_round_starts_a_new_paragraph(
    api: httpx2.AsyncClient, fake_claude: FakeClaude
) -> None:
    # A failed show_table adds no part, so nothing sits between the two rounds' texts.
    columns = [{"key": "no_invoice", "label": "No Invoice"}]
    table_input = {"dataset_id": "toolu_lama", "title": "Invoice", "columns": columns}
    fake_claude.call_tool("show_table", table_input, text="Ini tabelnya.")
    fake_claude.answer("Datanya perlu diambil ulang.")
    conversation_id = await new_conversation(api)

    stream = events(await api.post(f"{URL}/{conversation_id}/chat", json={"message": "Tabel"}))

    deltas = [data["text"] for name, data in stream if name == "text_delta"]
    assert deltas == ["Ini tabelnya.", "\n\nDatanya perlu diambil ulang."]
    shown = (await api.get(f"{URL}/{conversation_id}/messages")).json()["messages"][-1]
    assert shown["parts"] == [
        {"type": "text", "text": "Ini tabelnya.\n\nDatanya perlu diambil ulang."}
    ]


async def test_a_report_refused_by_the_backend_shows_as_forbidden(
    api: httpx2.AsyncClient, fake_claude: FakeClaude, fake_backend: FakeBackend
) -> None:
    # The test user is not an admin: the backend answers 403, as it does for /api/reports.
    fake_backend.reply("/api/reports/monthly", {"error": "Admin access required"}, 403)
    fake_claude.call_tool("get_monthly_report", {"year": 2026})
    fake_claude.answer("Laporan ini hanya untuk admin.")
    conversation_id = await new_conversation(api)

    body = {"message": "Berapa margin tahun ini?"}
    stream = events(await api.post(f"{URL}/{conversation_id}/chat", json=body))

    assert stream[2] == (
        "tool_end",
        {"id": "toolu_1", "status": "forbidden", "label": "Laporan bulanan"},
    )
    result = fake_claude.body(1)["messages"][-1]["content"][0]
    assert result["is_error"] is True
    assert "403" in result["content"]
    shown = (await api.get(f"{URL}/{conversation_id}/messages")).json()["messages"][-1]
    assert shown["parts"][0]["status"] == "forbidden"


ADMIN = bearer(make_token(role="admin"))  # the same user, signed in as an admin


async def test_only_admins_get_the_sql_tools(
    api: httpx2.AsyncClient, fake_claude: FakeClaude
) -> None:
    fake_claude.answer("Halo")
    fake_claude.answer("Halo")
    conversation_id = await new_conversation(api)

    await api.post(f"{URL}/{conversation_id}/chat", json={"message": "Halo"})
    await api.post(f"{URL}/{conversation_id}/chat", json={"message": "Halo"}, headers=ADMIN)

    user_tools, admin_tools = ([t["name"] for t in fake_claude.body(i)["tools"]] for i in (0, 1))
    assert "run_sql" not in user_tools
    assert admin_tools == [*user_tools[:-1], "describe_views", "run_sql", "show_table"]


async def test_sql_rows_become_a_table_and_the_query_is_capped(
    api: httpx2.AsyncClient, fake_claude: FakeClaude, fake_readonly: FakeReadOnlyDB
) -> None:
    fake_readonly.reply(["status", "jumlah"], [("Kliring", 40), ("Submit", 9)])
    query = "SELECT status, COUNT(*) AS jumlah FROM invoices GROUP BY status"
    fake_claude.call_tool("run_sql", {"query": query}, tool_id="toolu_1")
    columns = [
        {"key": "status", "label": "Status"},
        {"key": "jumlah", "label": "Jumlah", "type": "number"},
    ]
    table_input = {"dataset_id": "toolu_1", "title": "Invoice", "columns": columns}
    fake_claude.call_tool("show_table", {**table_input, "total_of": ["jumlah"]}, tool_id="toolu_2")
    fake_claude.answer("Ada 49 invoice.")
    conversation_id = await new_conversation(api)

    body = {"message": "Berapa invoice per status?"}
    stream = events(await api.post(f"{URL}/{conversation_id}/chat", json=body, headers=ADMIN))

    assert stream[2] == ("tool_end", {"id": "toolu_1", "status": "done", "label": "Query SQL"})
    assert fake_readonly.queries == [f"{query} LIMIT 501"]
    table = stream[3][1]["table"]
    assert table["rows"] == [{"status": "Kliring", "jumlah": 40}, {"status": "Submit", "jumlah": 9}]
    assert table["total_row"] == {"status": "Total", "jumlah": 49}


async def test_a_refused_query_never_reaches_the_database(
    api: httpx2.AsyncClient, fake_claude: FakeClaude, fake_readonly: FakeReadOnlyDB
) -> None:
    fake_claude.call_tool("run_sql", {"query": "DELETE FROM invoices"})
    fake_claude.answer("Saya hanya bisa membaca data.")
    conversation_id = await new_conversation(api)

    body = {"message": "Hapus semua invoice"}
    stream = events(await api.post(f"{URL}/{conversation_id}/chat", json=body, headers=ADMIN))

    assert stream[2][1]["status"] == "error"
    result = fake_claude.body(1)["messages"][-1]["content"][0]
    assert result["is_error"] is True
    assert result["content"].startswith("Query ditolak")
    assert fake_readonly.queries == []


async def test_a_guessed_view_name_is_answered_with_the_real_ones_and_logged(
    api: httpx2.AsyncClient, fake_claude: FakeClaude, caplog: pytest.LogCaptureFixture
) -> None:
    query = "SELECT no_invoice FROM invoices_view WHERE no_invoice = 'INV-RAHASIA'"
    fake_claude.call_tool("run_sql", {"query": query})
    fake_claude.call_tool("run_sql", {"query": "SELECT 'INV-RAHASIA FROM invoices"})
    fake_claude.answer("Maaf.")
    conversation_id = await new_conversation(api)

    with caplog.at_level(logging.WARNING, logger="app.agent.tools.registry"):
        await api.post(f"{URL}/{conversation_id}/chat", json={"message": "SQL"}, headers=ADMIN)

    result = fake_claude.body(1)["messages"][-1]["content"][0]
    reason = "Query ditolak: invoices_view tidak bisa dibaca. View yang ada: invoices"
    assert result["content"].startswith(reason)
    guessed, unreadable = [r.__dict__ for r in caplog.records if r.getMessage() == "tool failed"]
    assert (guessed["tool"], guessed["status"]) == ("run_sql", "error")
    assert guessed["conversation_id"] == conversation_id
    assert guessed["reason"].startswith(reason)
    assert unreadable["reason"] == "Query ditolak: SQL tidak bisa dibaca"
    assert "RAHASIA" not in str(guessed) + str(unreadable)


async def test_a_user_cannot_call_run_sql_by_its_name(
    api: httpx2.AsyncClient, fake_claude: FakeClaude, fake_readonly: FakeReadOnlyDB
) -> None:
    fake_claude.call_tool("run_sql", {"query": "SELECT no_invoice FROM invoices"})
    fake_claude.answer("Saya tidak punya akses SQL.")
    conversation_id = await new_conversation(api)

    stream = events(await api.post(f"{URL}/{conversation_id}/chat", json={"message": "SQL"}))

    assert "tool_start" not in [name for name, _ in stream]
    result = fake_claude.body(1)["messages"][-1]["content"][0]
    assert result == {
        "type": "tool_result",
        "tool_use_id": "toolu_1",
        "content": "Tool run_sql tidak ada",
        "is_error": True,
    }
    assert fake_readonly.queries == []
