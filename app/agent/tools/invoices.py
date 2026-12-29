"""list_invoices: invoices (billings) with their payment status, totals computed here."""

import uuid
from typing import Any, Literal

from pydantic import BaseModel, Field

from app.agent.tools.common import MAX_ROWS, Month, Year, group_rows, total
from app.agent.tools.registry import Tool, ToolContext

AMOUNTS = ("nilai", "nilai_penerimaan", "nilai_ppn")  # summed per group


class ListInvoicesInput(BaseModel):
    status: Literal["Submit", "Kliring"] | None = Field(
        default=None, description="Submit: belum dibayar. Kliring: sudah dibayar."
    )
    month: Month | None = Field(default=None, description="Bulan tanggal tagihan, YYYY-MM.")
    paid_month: Month | None = Field(default=None, description="Bulan tanggal bayar, YYYY-MM.")
    periode: Month | None = Field(
        default=None, description="Invoice yang menagih bulan ini (salah satu periode_tagihan)."
    )
    periode_year: Year | None = Field(
        default=None, description="Tahun periode tagihan (bulan pertamanya)."
    )
    metode_pembayaran: Literal["Kontrak", "SPR"] | None = None
    project_id: uuid.UUID | None = Field(default=None, description="id dari list_projects.")
    project_group_id: uuid.UUID | None = Field(
        default=None, description="id dari list_project_groups."
    )
    search: str | None = Field(default=None, description="Potongan nomor atau nama invoice.")
    group_by: Literal["bulan_tagihan", "bulan_bayar", "proyek", "status"] | None = Field(
        default=None,
        description="Kelompokkan: hasil dan dataset-nya menjadi satu baris per kelompok "
        "(jumlah_baris, total nilai, nilai_penerimaan dan nilai_ppn). "
        "bulan_bayar hanya untuk Kliring.",
    )


async def list_invoices(ctx: ToolContext, args: ListInvoicesInput) -> dict[str, Any]:
    params = {"all": "true", **args.model_dump(mode="json", exclude={"group_by"})}
    data = await ctx.backend.get("/api/invoices", ctx.user.token, params=params)
    rows = [_row(invoice) for invoice in data["invoices"]]
    result = {
        "count": len(rows),
        "total_nilai": total(row["nilai"] for row in rows),
        "total_belum_dibayar": total(row["nilai"] for row in rows if row["status"] == "Submit"),
        "total_penerimaan": total(r["nilai_penerimaan"] for r in rows if r["status"] == "Kliring"),
        "total_ppn": total(r["nilai_ppn"] for r in rows if r["status"] == "Kliring"),
    }
    if args.group_by:
        groups = group_rows(_with_months(rows, args.group_by), args.group_by, *AMOUNTS)
        return {"dataset_id": ctx.save_dataset(groups), **result, "groups": groups}
    return {
        "dataset_id": ctx.save_dataset(rows),
        **result,
        "invoices": rows[:MAX_ROWS],
        "truncated": len(rows) > MAX_ROWS,
    }


def _with_months(rows: list[dict[str, Any]], by: str) -> list[dict[str, Any]]:
    """The month to group by, cut from the date (only unpaid ones lack a payment month)."""
    if by == "bulan_tagihan":
        return [{**row, by: row["tgl_tagihan"][:7]} for row in rows]
    if by == "bulan_bayar":
        return [{**row, by: row["tgl_bayar"][:7]} for row in rows if row["tgl_bayar"]]
    return rows


def _row(invoice: dict[str, Any]) -> dict[str, Any]:
    """No manajemen_fee: fee and margin figures stay in the admin-only reports."""
    project = invoice.get("project") or {}
    return {
        "id": invoice["id"],
        "no_invoice": invoice["no_invoice"],
        "nama_invoice": invoice["nama_invoice"],
        "proyek": project.get("judul_pekerjaan"),
        "no_sp2k": project.get("no_sp2k"),
        "nilai": invoice["nilai"],
        "status": invoice["status"],
        "tgl_tagihan": invoice["tgl_tagihan"],
        "tgl_bayar": invoice.get("tgl_bayar"),
        "nilai_penerimaan": invoice.get("nilai_penerimaan"),
        "nilai_ppn": invoice.get("nilai_ppn", 0),
        "metode_pembayaran": invoice["metode_pembayaran"],
        "periode_tagihan": ", ".join(invoice["periode_tagihan"]),  # a table cell is one value
    }


LIST_INVOICES = Tool(
    name="list_invoices",
    description="Daftar invoice (tagihan): nomor, proyek, nilai, status bayar, tanggal "
    "tagihan/bayar, nilai penerimaan (tanpa PPN), nilai PPN, metode pembayaran (Kontrak/SPR) "
    "dan periode tagihan. "
    "Hasilnya memuat jumlah dan total yang sudah dihitung; pakai angka itu.",
    input_model=ListInvoicesInput,
    handler=list_invoices,
    label="Data invoice",
)
