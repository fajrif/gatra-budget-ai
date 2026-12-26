"""list_cost_operations: Beban Operasional, expenses that belong to no project."""

import uuid
from typing import Any, Literal

from pydantic import BaseModel, Field

from app.agent.tools.common import MAX_ROWS, Month, Year, group_rows, in_year, total
from app.agent.tools.registry import Tool, ToolContext


class ListCostOperationsInput(BaseModel):
    operational_cost_type_id: uuid.UUID | None = Field(
        default=None, description="id dari list_master_data(jenis_beban_operasional)."
    )
    month: Month | None = Field(default=None, description="Bulan realisasi, YYYY-MM.")
    year: Year | None = Field(default=None, description="Tahun realisasi.")
    search: str | None = Field(default=None, description="Potongan deskripsi.")
    group_by: Literal["bulan", "jenis_beban"] | None = Field(
        default=None,
        description="Kelompokkan: hasil dan dataset-nya menjadi satu baris per kelompok "
        "(jumlah_baris dan total jumlah).",
    )


async def list_cost_operations(ctx: ToolContext, args: ListCostOperationsInput) -> dict[str, Any]:
    params = {"all": "true", **args.model_dump(mode="json", exclude={"year", "group_by"})}
    data = await ctx.backend.get("/api/cost-operations", ctx.user.token, params=params)
    rows = [
        _row(item)
        for item in data["cost_operations"]
        if in_year(item.get("bulan_realisasi"), args.year)
    ]
    result: dict[str, Any] = {"count": len(rows), "total_jumlah": total(r["jumlah"] for r in rows)}
    if args.group_by:
        groups = group_rows(rows, args.group_by, "jumlah")
        return {"dataset_id": ctx.save_dataset(groups), **result, "groups": groups}
    return {
        "dataset_id": ctx.save_dataset(rows),
        **result,
        "cost_operations": rows[:MAX_ROWS],
        "truncated": len(rows) > MAX_ROWS,
    }


def _row(item: dict[str, Any]) -> dict[str, Any]:
    return {
        "id": item["id"],
        "tanggal": item["tanggal_transaksi"],
        "bulan": item.get("bulan_realisasi"),
        "jenis_beban": (item.get("operational_cost_type") or {}).get("nama_biaya"),
        "deskripsi": item.get("deskripsi"),
        "jumlah": item["jumlah"],
    }


LIST_COST_OPERATIONS = Tool(
    name="list_cost_operations",
    description="Beban operasional: pengeluaran kantor yang tidak terkait proyek, dengan "
    "tanggal, bulan, jenis beban, deskripsi dan jumlah. Hasilnya memuat jumlah baris dan total "
    "yang sudah dihitung; group_by memberi total per bulan atau per jenis beban.",
    input_model=ListCostOperationsInput,
    handler=list_cost_operations,
    label="Data beban operasional",
)
