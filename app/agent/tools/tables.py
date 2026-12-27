"""show_table: show a dataset as a table card. The model picks the columns; the rows and the
totals come from the dataset itself, so no number in a table passes through the model."""

import re
from collections.abc import Callable
from typing import Any, Literal

from pydantic import BaseModel, Field

from app.agent.tools.common import total
from app.agent.tools.registry import Tool, ToolContext, ToolError

MAX_TABLE_ROWS = 500  # the card says "Menampilkan 500 dari N baris" beyond this


class Column(BaseModel):
    key: str = Field(description="Nama field di baris dataset.")
    label: str = Field(description="Judul kolom untuk user.")
    type: Literal["text", "currency", "number", "percent", "date", "month"] = "text"
    sub_key: str | None = Field(
        default=None, description="Field kedua yang tampil kecil di bawah nilai, mis. no_sp2k."
    )


class ShowTableInput(BaseModel):
    dataset_id: str = Field(description="dataset_id dari hasil tool data di jawaban ini.")
    title: str
    columns: list[Column] = Field(min_length=1, max_length=8)
    total_of: list[str] = Field(
        default_factory=list,
        description="Kunci kolom currency/number yang dijumlah di baris Total.",
    )


async def show_table(ctx: ToolContext, args: ShowTableInput) -> dict[str, Any]:
    rows = ctx.datasets.get(args.dataset_id)
    if rows is None:
        raise ToolError(
            f"Dataset {args.dataset_id} tidak ada. Ambil datanya lagi dengan tool data."
        )
    if not rows:
        raise ToolError("Dataset kosong. Jelaskan saja bahwa datanya tidak ada, tanpa tabel.")

    keys = [key for column in args.columns for key in (column.key, column.sub_key) if key]
    missing = [key for key in keys if key not in rows[0]]
    if missing:
        raise ToolError(f"Field tidak ada di dataset: {missing}. Yang ada: {list(rows[0])}")
    numeric = {c.key for c in args.columns if c.type in ("currency", "number")}
    if not set(args.total_of) <= numeric:
        raise ToolError("total_of hanya untuk kolom currency/number yang ditampilkan.")
    # The frontend formats by type: text such as "98.500.000,00" or "01/02/2026" from an
    # uploaded file would show as a wrong amount or date.
    for column in args.columns:
        check = _TYPE_CHECKS.get(column.type)
        if check and any(
            not check[0](row[column.key]) for row in rows if row[column.key] is not None
        ):
            raise ToolError(
                f"Kolom {column.key} berisi nilai yang bukan {check[1]}. Pakai type text."
            )

    total_row = None
    if args.total_of:
        total_row = dict.fromkeys(keys)
        total_row[args.columns[0].key] = "Total"
        for key in args.total_of:
            total_row[key] = total(row[key] for row in rows)

    table = {
        "id": f"tbl_{ctx.call_id}",
        "title": args.title,
        "columns": [column.model_dump(exclude_none=True) for column in args.columns],
        "rows": [{key: row[key] for key in keys} for row in rows[:MAX_TABLE_ROWS]],
        "total_row": total_row,
        "row_count": len(rows),
    }
    ctx.parts.append({"type": "table", "table": table})
    return {"shown": True, "row_count": len(rows)}


SHOW_TABLE = Tool(
    name="show_table",
    description="Tampilkan dataset sebagai tabel di jawaban, dengan kolom pilihan Anda. Server "
    "mengisi baris dan baris Total dari data asli. Jangan menulis ulang isi tabel di teks.",
    input_model=ShowTableInput,
    handler=show_table,
    label=None,  # no chip: the table itself is what the user sees
)


def _is_number(value: Any) -> bool:
    return isinstance(value, int | float) and not isinstance(value, bool)


def _is_iso_date(value: Any) -> bool:
    return isinstance(value, str) and bool(_ISO_DATE.match(value))


_ISO_DATE = re.compile(r"^\d{4}-\d{2}-\d{2}")
_TYPE_CHECKS: dict[str, tuple[Callable[[Any], bool], str]] = {
    "currency": (_is_number, "angka"),
    "number": (_is_number, "angka"),
    "percent": (_is_number, "angka"),
    "date": (_is_iso_date, "tanggal YYYY-MM-DD"),
}
