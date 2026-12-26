"""The data tools on their own: a handler, the fake backend, and what the model would read."""

from collections.abc import AsyncIterator
from typing import Any

import pytest
from pydantic import BaseModel

from app.agent.tools import TOOLS
from app.agent.tools.registry import ToolContext
from app.clients.backend import BackendClient
from app.core.security import CurrentUser
from tests.auth import USER_ID, make_token
from tests.fake_backend import FakeBackend


@pytest.fixture
async def ctx(fake_backend: FakeBackend) -> AsyncIterator[ToolContext]:
    async with fake_backend.client() as http:
        user = CurrentUser(USER_ID, "budi@example.com", "user", make_token())
        yield ToolContext(BackendClient(http), user, call_id="toolu_1")


async def run(ctx: ToolContext, name: str, **tool_input: Any) -> dict[str, Any]:
    tool = TOOLS[name]
    args: BaseModel = tool.input_model.model_validate(tool_input)
    return await tool.handler(ctx, args)


def transaction(id: str, date: str, cost_type: str, amount: float, project: str) -> dict[str, Any]:
    return {
        "id": id,
        "tanggal_transaksi": date,
        "bulan_realisasi": date[:7],
        "project": {"judul_pekerjaan": project, "no_sp2k": "SP2K/001"},
        "cost_type": {"nama_biaya": cost_type},
        "deskripsi_realisasi": "Gaji",
        "jumlah_realisasi": amount,
        "created_by": "admin@example.com",
    }


TRANSACTIONS = [
    transaction("t1", "2026-02-10", "Gaji", 0.1, "Proyek A"),
    transaction("t2", "2026-01-15", "Gaji", 0.2, "Proyek A"),
    transaction("t3", "2026-01-20", "ATK", 5_000_000, "Proyek B"),
    transaction("t4", "2025-12-30", "Gaji", 7_000_000, "Proyek B"),
]


async def test_transactions_are_filtered_by_year_and_totalled_to_the_sen(
    ctx: ToolContext, fake_backend: FakeBackend
) -> None:
    fake_backend.reply("/api/transactions", {"transactions": TRANSACTIONS})

    output = await run(ctx, "list_transactions", year=2026, search="gaji")

    sent = fake_backend.requests[0].url.params
    assert (sent["all"], sent["search"]) == ("true", "gaji")
    assert "year" not in sent  # the backend has no year filter: it is applied here
    assert output["count"] == 3
    assert output["total_jumlah"] == 5_000_000.3  # not 5000000.300000001
    assert "created_by" not in output["transactions"][0]
    assert ctx.datasets["toolu_1"] == output["transactions"]


async def test_group_by_month_is_in_calendar_order_and_becomes_the_dataset(
    ctx: ToolContext, fake_backend: FakeBackend
) -> None:
    fake_backend.reply("/api/transactions", {"transactions": TRANSACTIONS})

    output = await run(ctx, "list_transactions", group_by="bulan")

    assert output["groups"] == [
        {"bulan": "2025-12", "jumlah_baris": 1, "jumlah": 7_000_000},
        {"bulan": "2026-01", "jumlah_baris": 2, "jumlah": 5_000_000.2},
        {"bulan": "2026-02", "jumlah_baris": 1, "jumlah": 0.1},
    ]
    assert ctx.datasets["toolu_1"] == output["groups"]  # show_table shows the groups


async def test_other_groups_put_the_largest_first(
    ctx: ToolContext, fake_backend: FakeBackend
) -> None:
    fake_backend.reply("/api/transactions", {"transactions": TRANSACTIONS})

    output = await run(ctx, "list_transactions", group_by="jenis_biaya")

    assert [g["jenis_biaya"] for g in output["groups"]] == ["Gaji", "ATK"]


async def test_cost_operations_group_by_type(ctx: ToolContext, fake_backend: FakeBackend) -> None:
    items = [
        {
            "id": f"c{i}",
            "tanggal_transaksi": date,
            "bulan_realisasi": date[:7],
            "operational_cost_type": {"nama_biaya": kind},
            "deskripsi": None,
            "jumlah": amount,
        }
        for i, (date, kind, amount) in enumerate(
            [("2026-01-05", "Sewa", 10), ("2026-01-06", "Listrik", 30), ("2026-02-01", "Sewa", 25)]
        )
    ]
    fake_backend.reply("/api/cost-operations", {"cost_operations": items})

    output = await run(ctx, "list_cost_operations", month="2026-01", group_by="jenis_beban")

    assert fake_backend.requests[0].url.params["month"] == "2026-01"
    assert output["groups"][0] == {"jenis_beban": "Sewa", "jumlah_baris": 2, "jumlah": 35}
    assert output["total_jumlah"] == 65


async def test_invoices_group_by_payment_month_skips_unpaid_ones(
    ctx: ToolContext, fake_backend: FakeBackend
) -> None:
    def invoice(status: str, billed: str, paid: str | None, nilai: int, received: int | None):
        return {
            "id": billed,
            "no_invoice": f"INV-{billed}",
            "nama_invoice": "Tagihan",
            "project": {},
            "nilai": nilai,
            "status": status,
            "tgl_tagihan": billed,
            "tgl_bayar": paid,
            "nilai_penerimaan": received,
            "metode_pembayaran": "Kontrak",
            "periode_tagihan": [billed[:7]],
        }

    invoices = [
        invoice("Kliring", "2026-01-05", "2026-02-10", 100, 98),
        invoice("Kliring", "2026-01-20", "2026-02-25", 200, 200),
        invoice("Submit", "2026-02-03", None, 300, None),
    ]
    fake_backend.reply("/api/invoices", {"invoices": invoices})

    output = await run(ctx, "list_invoices", periode_year=2026, group_by="bulan_bayar")

    assert output["groups"] == [
        {"bulan_bayar": "2026-02", "jumlah_baris": 2, "nilai": 200 + 100, "nilai_penerimaan": 298}
    ]
    assert (output["total_belum_dibayar"], output["total_penerimaan"]) == (300, 298)
    assert "group_by" not in fake_backend.requests[0].url.params


async def test_master_data_never_returns_client_contacts(
    ctx: ToolContext, fake_backend: FakeBackend
) -> None:
    client = {"id": "k1", "name": "ICON+", "contact_name": "Budi", "phone": "0812", "address": "X"}
    fake_backend.reply("/api/clients", {"clients": [client]})

    output = await run(ctx, "list_master_data", kind="klien")

    assert output["items"] == [{"id": "k1", "nama": "ICON+"}]


async def test_project_groups_carry_their_totals(
    ctx: ToolContext, fake_backend: FakeBackend
) -> None:
    group = {"id": "g1", "nama": "EOS Sumut", "project_count": 3, "total_nilai": 2_000_000_000}
    fake_backend.reply("/api/project-groups", {"project_groups": [group]})

    output = await run(ctx, "list_project_groups")

    assert output["project_groups"][0]["jumlah_proyek"] == 3
    assert output["total_nilai"] == 2_000_000_000
