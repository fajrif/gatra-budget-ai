"""list_projects: the projects (contract periods) with their contract status."""

import uuid
from typing import Any, Literal

from pydantic import BaseModel, Field

from app.agent.tools.common import MAX_ROWS, total
from app.agent.tools.registry import Tool, ToolContext

CONTRACT_STATUS = {"not_started": "Belum mulai", "ongoing": "Berjalan", "expired": "Berakhir"}


class ListProjectsInput(BaseModel):
    contract_status: Literal["not_started", "ongoing", "expired"] | None = Field(
        default=None,
        description="not_started: belum mulai, ongoing: sedang berjalan, expired: sudah "
        "berakhir. Kosongkan untuk semua proyek.",
    )
    search: str | None = Field(default=None, description="Potongan No SP2K atau judul pekerjaan.")
    project_group_id: uuid.UUID | None = Field(
        default=None, description="id dari list_project_groups."
    )


async def list_projects(ctx: ToolContext, args: ListProjectsInput) -> dict[str, Any]:
    params = {"all": "true", **args.model_dump(mode="json")}
    data = await ctx.backend.get("/api/projects", ctx.user.token, params=params)
    rows = [_row(p) for p in data["projects"]]
    return {
        "dataset_id": ctx.save_dataset(rows),
        "count": len(rows),
        "total_nilai_pekerjaan": total(row["nilai_pekerjaan"] for row in rows),
        "projects": rows[:MAX_ROWS],
        "truncated": len(rows) > MAX_ROWS,
    }


def _row(project: dict[str, Any]) -> dict[str, Any]:
    """Only the fields worth reading: fewer tokens, and nothing like created_by."""
    return {
        "id": project["id"],
        "no_sp2k": project["no_sp2k"],
        "judul_pekerjaan": project["judul_pekerjaan"],
        "klien": (project.get("client") or {}).get("name"),
        "group": (project.get("project_group") or {}).get("nama"),
        "nilai_pekerjaan": project["nilai_pekerjaan"],
        "tanggal_mulai": project["tanggal_mulai"],
        "tanggal_selesai": project["tanggal_selesai"],
        "status_kontrak": CONTRACT_STATUS.get(project["contract_status"]),
        "days_remaining": project["days_remaining"],
    }


LIST_PROJECTS = Tool(
    name="list_projects",
    description="Daftar proyek (periode kontrak) beserta klien, group, nilai pekerjaan, "
    "tanggal mulai/selesai dan status kontrak. Hasilnya memuat jumlah dan total nilai "
    "pekerjaan yang sudah dihitung; pakai angka itu, jangan menjumlah sendiri.",
    input_model=ListProjectsInput,
    handler=list_projects,
    label="Data proyek",
)
