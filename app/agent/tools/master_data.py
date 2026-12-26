"""list_project_groups and list_master_data: the reference lists (names and ids).

The ids are what the other tools filter by, e.g. cost_type_id for list_transactions.
"""

from typing import Any, Literal

from pydantic import BaseModel, Field

from app.agent.tools.common import total
from app.agent.tools.registry import Tool, ToolContext


class ListProjectGroupsInput(BaseModel):
    search: str | None = Field(default=None, description="Potongan nama group.")


async def list_project_groups(ctx: ToolContext, args: ListProjectGroupsInput) -> dict[str, Any]:
    params = {"all": "true", **args.model_dump()}
    data = await ctx.backend.get("/api/project-groups", ctx.user.token, params=params)
    rows = [
        {
            "id": group["id"],
            "nama": group["nama"],
            "deskripsi": group.get("deskripsi"),
            "jumlah_proyek": group.get("project_count", 0),
            "total_nilai": group.get("total_nilai", 0),
        }
        for group in data["project_groups"]
    ]
    return {
        "dataset_id": ctx.save_dataset(rows),
        "count": len(rows),
        "total_nilai": total(row["total_nilai"] for row in rows),
        "project_groups": rows,
    }


LIST_PROJECT_GROUPS = Tool(
    name="list_project_groups",
    description="Group proyek: satu pekerjaan yang terbagi menjadi beberapa proyek (periode "
    "kontrak), dengan jumlah proyek dan total nilai pekerjaannya. Pakai id-nya untuk filter "
    "project_group_id di list_projects dan list_invoices.",
    input_model=ListProjectGroupsInput,
    handler=list_project_groups,
    label="Data group proyek",
)


# kind -> (path, key in the response, field that holds the name)
MASTER = {
    "klien": ("/api/clients", "clients", "name"),
    "jenis_kontrak": ("/api/contract-types", "contract_types", "name"),
    "jenis_biaya": ("/api/cost-types", "cost_types", "nama_biaya"),
    "jenis_beban_operasional": (
        "/api/operational-cost-types",
        "operational_cost_types",
        "nama_biaya",
    ),
    "jenis_potongan": ("/api/deduction-types", "deduction_types", "nama"),
}


class ListMasterDataInput(BaseModel):
    kind: Literal[
        "klien", "jenis_kontrak", "jenis_biaya", "jenis_beban_operasional", "jenis_potongan"
    ]


async def list_master_data(ctx: ToolContext, args: ListMasterDataInput) -> dict[str, Any]:
    path, key, name = MASTER[args.kind]
    data = await ctx.backend.get(path, ctx.user.token, params={"all": "true"})
    # Only id and name: a client's contact person, phone and address never leave the backend.
    rows = [{"id": item["id"], "nama": item[name]} for item in data[key]]
    return {"dataset_id": ctx.save_dataset(rows), "count": len(rows), "items": rows}


LIST_MASTER_DATA = Tool(
    name="list_master_data",
    description="Master data (nama dan id): klien, jenis kontrak, jenis biaya (transaksi "
    "proyek), jenis beban operasional, atau jenis potongan (Kliring).",
    input_model=ListMasterDataInput,
    handler=list_master_data,
    label="Master data",
)
