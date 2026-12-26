"""list_invoices: invoices (billings) with their payment status, totals computed here."""

import uuid
from typing import Annotated, Any, Literal

from pydantic import BaseModel, Field

from app.agent.tools.registry import Tool, ToolContext

MAX_ROWS = 50  # rows sent to the model; counts, totals and the dataset cover every invoice
Month = Annotated[str, Field(pattern=r"^\d{4}-(0[1-9]|1[0-2])$", description="Format YYYY-MM.")]


class ListInvoicesInput(BaseModel):
    status: Literal["Submit", "Kliring"] | None = Field(
        default=None, description="Submit: belum dibayar. Kliring: sudah dibayar."
    )
    month: Month | None = Field(default=None, description="Bulan tanggal tagihan, YYYY-MM.")
    paid_month: Month | None = Field(default=None, description="Bulan tanggal bayar, YYYY-MM.")
    periode_year: int | None = Field(
        default=None, ge=2000, le=2100, description="Tahun periode tagihan (bulan pertamanya)."
    )
    project_id: uuid.UUID | None = Field(default=None, description="id dari list_projects.")
    project_group_id: uuid.UUID | None = None


async def list_invoices(ctx: ToolContext, args: ListInvoicesInput) -> dict[str, Any]:
    params = {"all": "true", **args.model_dump(mode="json")}
    data = await ctx.backend.get("/api/invoices", ctx.user.token, params=params)
    rows = [_row(invoice) for invoice in data["invoices"]]
    paid = [row for row in rows if row["status"] == "Kliring"]
    return {
        "dataset_id": ctx.save_dataset(rows),
        "count": len(rows),
        "total_nilai": sum(row["nilai"] for row in rows),
        "total_belum_dibayar": sum(row["nilai"] for row in rows if row["status"] == "Submit"),
        "total_penerimaan": sum(row["nilai_penerimaan"] or 0 for row in paid),
        "invoices": rows[:MAX_ROWS],
        "truncated": len(rows) > MAX_ROWS,
    }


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
        "metode_pembayaran": invoice["metode_pembayaran"],
        "periode_tagihan": ", ".join(invoice["periode_tagihan"]),  # a table cell is one value
    }


LIST_INVOICES = Tool(
    name="list_invoices",
    description="Daftar invoice (tagihan): nomor, proyek, nilai, status bayar, tanggal "
    "tagihan/bayar, nilai penerimaan, metode pembayaran (Kontrak/SPR) dan periode tagihan. "
    "Hasilnya memuat jumlah dan total yang sudah dihitung; pakai angka itu.",
    input_model=ListInvoicesInput,
    handler=list_invoices,
    label="Data invoice",
)
