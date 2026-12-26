"""list_projects: the projects (contract periods) with their contract status."""

from typing import Any, Literal

from pydantic import BaseModel, Field

from app.agent.tools.registry import Tool, ToolContext

MAX_ROWS = 50  # rows sent to the model; count and total still cover every project


class ListProjectsInput(BaseModel):
    contract_status: Literal["not_started", "ongoing", "expired"] | None = Field(
        default=None,
        description="not_started: belum mulai, ongoing: sedang berjalan, expired: sudah "
        "berakhir. Kosongkan untuk semua proyek.",
    )
    search: str | None = Field(default=None, description="Potongan No SP2K atau judul pekerjaan.")


async def list_projects(ctx: ToolContext, args: ListProjectsInput) -> dict[str, Any]:
    params = {"all": "true", **args.model_dump()}
    data = await ctx.backend.get("/api/projects", ctx.user.token, params=params)
    projects: list[dict[str, Any]] = data["projects"]
    return {
        "count": len(projects),
        "total_nilai_pekerjaan": sum(p["nilai_pekerjaan"] for p in projects),
        "projects": [_row(p) for p in projects[:MAX_ROWS]],
        "truncated": len(projects) > MAX_ROWS,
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
        "contract_status": project["contract_status"],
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
