"""list_transactions: project expenses (realisasi), with totals and an optional group-by."""

import uuid
from typing import Any, Literal

from pydantic import BaseModel, Field

from app.agent.tools.common import MAX_ROWS, Month, Year, group_rows, in_year, total
from app.agent.tools.registry import Tool, ToolContext


class ListTransactionsInput(BaseModel):
    project_id: uuid.UUID | None = Field(default=None, description="id dari list_projects.")
    cost_type_id: uuid.UUID | None = Field(
        default=None, description="id jenis biaya dari list_master_data(jenis_biaya)."
    )
    month: Month | None = Field(default=None, description="Bulan realisasi, YYYY-MM.")
    year: Year | None = Field(default=None, description="Tahun realisasi.")
    search: str | None = Field(default=None, description="Potongan deskripsi realisasi.")
    group_by: Literal["bulan", "jenis_biaya", "proyek"] | None = Field(
        default=None,
        description="Kelompokkan: hasil dan dataset-nya menjadi satu baris per kelompok "
        "(jumlah_baris dan total jumlah).",
    )


async def list_transactions(ctx: ToolContext, args: ListTransactionsInput) -> dict[str, Any]:
    params = {"all": "true", **args.model_dump(mode="json", exclude={"year", "group_by"})}
    data = await ctx.backend.get("/api/transactions", ctx.user.token, params=params)
    rows = [_row(t) for t in data["transactions"] if in_year(t.get("bulan_realisasi"), args.year)]
    result: dict[str, Any] = {"count": len(rows), "total_jumlah": total(r["jumlah"] for r in rows)}
    if args.group_by:
        groups = group_rows(rows, args.group_by, "jumlah")  # same names as the row keys
        return {"dataset_id": ctx.save_dataset(groups), **result, "groups": groups}
    return {
        "dataset_id": ctx.save_dataset(rows),
        **result,
        "transactions": rows[:MAX_ROWS],
        "truncated": len(rows) > MAX_ROWS,
    }


def _row(transaction: dict[str, Any]) -> dict[str, Any]:
    project = transaction.get("project") or {}
    return {
        "id": transaction["id"],
        "tanggal": transaction["tanggal_transaksi"],
        "bulan": transaction.get("bulan_realisasi"),
        "proyek": project.get("judul_pekerjaan"),
        "no_sp2k": project.get("no_sp2k"),
        "jenis_biaya": (transaction.get("cost_type") or {}).get("nama_biaya"),
        "deskripsi": transaction.get("deskripsi_realisasi"),
        "jumlah": transaction["jumlah_realisasi"],
        "tenaga_kerja": transaction.get("jumlah_tenaga_kerja"),
    }


LIST_TRANSACTIONS = Tool(
    name="list_transactions",
    description="Transaksi: pengeluaran (realisasi) proyek, dengan tanggal, bulan realisasi, "
    "proyek, jenis biaya, deskripsi dan jumlah. Tidak termasuk beban operasional. Hasilnya "
    "memuat jumlah baris dan total yang sudah dihitung; group_by memberi total per bulan, "
    "jenis biaya atau proyek.",
    input_model=ListTransactionsInput,
    handler=list_transactions,
    label="Data transaksi",
)
