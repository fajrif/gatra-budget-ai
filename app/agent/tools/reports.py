"""The admin-only reports: monthly figures, per-project budget and margin, operational totals.

They read /api/reports, which the backend serves to admins only. For anyone else it answers
403: run_tool turns that into a "forbidden" chip and the model explains that the data is for
admins. The backend decides; these tools do not check the role themselves.
"""

import uuid
from typing import Any, Literal

from pydantic import BaseModel, Field

from app.agent.tools.common import Year, total
from app.agent.tools.projects import CONTRACT_STATUS
from app.agent.tools.registry import Tool, ToolContext

ADMIN_ONLY = " Hanya untuk admin."

MONTHLY_FIGURES = (
    "pengeluaran",
    "operasional",
    "total_pengeluaran",
    "tagihan",
    "penerimaan",
    "ppn",
    "penerimaan_ppn",
    "potongan",
    "manajemen_fee",
    "selisih",
)


class MonthlyReportInput(BaseModel):
    year: Year = Field(description="Tahun laporan.")
    basis: Literal["kas", "periode"] = Field(
        default="kas",
        description="kas: tagihan per tanggal tagihan, penerimaan per tanggal bayar (arus kas). "
        "periode: tiap invoice dihitung di bulan periode tagihannya.",
    )
    project_id: uuid.UUID | None = Field(
        default=None, description="Batasi ke satu proyek (beban operasional jadi 0)."
    )


async def get_monthly_report(ctx: ToolContext, args: MonthlyReportInput) -> dict[str, Any]:
    params = args.model_dump(mode="json")
    data = await ctx.backend.get("/api/reports/monthly", ctx.user.token, params=params)
    rows = [{"bulan": row["month"], **{k: row[k] for k in MONTHLY_FIGURES}} for row in data["rows"]]
    return {
        "dataset_id": ctx.save_dataset(rows),
        "year": data["year"],
        "basis": args.basis,
        "totals": {k: data["totals"][k] for k in MONTHLY_FIGURES},
        "months": rows,
    }


GET_MONTHLY_REPORT = Tool(
    name="get_monthly_report",
    description="Laporan Tahunan per bulan (12 baris): pengeluaran proyek, beban operasional, "
    "total pengeluaran, tagihan, penerimaan (tanpa PPN), ppn, penerimaan_ppn, potongan, "
    "manajemen fee, dan selisih (penerimaan "
    "dikurangi total pengeluaran), beserta totalnya setahun. Angka sama dengan halaman Laporan "
    "Tahunan." + ADMIN_ONLY,
    input_model=MonthlyReportInput,
    handler=get_monthly_report,
    label="Laporan bulanan",
)


SUMMED = (
    "nilai_pekerjaan",
    "total_realisasi",
    "sisa_anggaran",
    "total_invoice",
    "total_penerimaan",
    "total_ppn",
    "total_potongan",
    "total_outstanding",
    "total_manajemen_fee",
    "profit_margin",
)


def _summary(item: dict[str, Any]) -> dict[str, Any]:
    return {
        "project_id": item["project_id"],
        "no_sp2k": item["no_sp2k"],
        "judul_pekerjaan": item["judul_pekerjaan"],
        "status_kontrak": CONTRACT_STATUS.get(item["contract_status"]),
        "nilai_pekerjaan": item["nilai_pekerjaan"],
        "total_realisasi": item["total_realisasi"],
        "sisa_anggaran": item["remaining_budget"],
        "serapan_pct": round(item["absorption_pct"], 1),
        "serapan_di_atas_80": item["absorption_alert"],
        "total_invoice": item["total_invoice"],
        "total_kliring": item["total_kliring"],
        "total_penerimaan": item["total_penerimaan"],
        "total_ppn": item["total_ppn"],
        "total_potongan": item["total_potongan"],
        "total_outstanding": item["total_outstanding"],
        "total_manajemen_fee": item["total_manajemen_fee"],
        "profit_margin": item["profit_margin"],
    }


class ProjectsSummaryInput(BaseModel):
    contract_status: Literal["not_started", "ongoing", "expired"] | None = Field(
        default=None, description="Kosongkan untuk semua proyek."
    )


async def get_projects_summary(ctx: ToolContext, args: ProjectsSummaryInput) -> dict[str, Any]:
    params = {"all": "true", **args.model_dump()}
    data = await ctx.backend.get("/api/reports/projects-summary", ctx.user.token, params=params)
    rows = [_summary(item) for item in data["projects_summary"]]
    return {
        "dataset_id": ctx.save_dataset(rows),
        "count": len(rows),
        "totals": {key: total(row[key] for row in rows) for key in SUMMED},
        "projects": rows,
    }


GET_PROJECTS_SUMMARY = Tool(
    name="get_projects_summary",
    description="Ringkasan anggaran per proyek: nilai pekerjaan, realisasi, sisa anggaran, "
    "serapan (%), invoice, penerimaan, PPN, potongan, outstanding (belum dibayar), manajemen fee "
    "dan profit margin, beserta totalnya." + ADMIN_ONLY,
    input_model=ProjectsSummaryInput,
    handler=get_projects_summary,
    label="Ringkasan proyek",
)


class ProjectSummaryInput(BaseModel):
    project_id: uuid.UUID = Field(description="id dari list_projects.")


async def get_project_summary(ctx: ToolContext, args: ProjectSummaryInput) -> dict[str, Any]:
    path = f"/api/reports/projects/{args.project_id}/summary"
    data = await ctx.backend.get(path, ctx.user.token)
    return {"project": _summary(data["project_summary"])}


GET_PROJECT_SUMMARY = Tool(
    name="get_project_summary",
    description="Ringkasan anggaran satu proyek (isi sama dengan get_projects_summary)."
    + ADMIN_ONLY,
    input_model=ProjectSummaryInput,
    handler=get_project_summary,
    label="Ringkasan proyek",
)


class OperationalSummaryInput(BaseModel):
    year: Year = Field(description="Tahun.")


async def get_operational_summary(
    ctx: ToolContext, args: OperationalSummaryInput
) -> dict[str, Any]:
    params = args.model_dump()
    data = await ctx.backend.get("/api/reports/operational-summary", ctx.user.token, params=params)
    rows = [{"jenis_beban": row["nama_biaya"], "total": row["total"]} for row in data["rows"]]
    return {
        "dataset_id": ctx.save_dataset(rows),
        "year": data["year"],
        "total": data["total"],
        "types": rows,
    }


GET_OPERATIONAL_SUMMARY = Tool(
    name="get_operational_summary",
    description="Total beban operasional setahun per jenis beban." + ADMIN_ONLY,
    input_model=OperationalSummaryInput,
    handler=get_operational_summary,
    label="Ringkasan beban operasional",
)
