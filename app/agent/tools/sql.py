"""The admin SQL tools: describe_views and run_sql, over the read-only ai_ro views.

They are offered to admins only (app/agent/tools/__init__.py), for questions the other tools
cannot answer. A query passes the guard (sql_guard.py), then runs as role gatra_agent_ro in a
read-only transaction (app/db/readonly.py). Its rows become a dataset for show_table.
"""

from collections import Counter
from datetime import date, datetime, time
from decimal import Decimal
from typing import Any

import psycopg
from pydantic import BaseModel, Field
from sqlalchemy.exc import DBAPIError

from app.agent.tools.common import MAX_ROWS
from app.agent.tools.registry import Tool, ToolContext, ToolError
from app.agent.tools.sql_guard import MAX_SQL_ROWS, UnsafeQuery, guard_select
from app.db.readonly import ReadOnlyDB

# Named in run_sql's description, so that the model does not guess them (it once wrote
# invoices_view). A migration that adds a view adds it here; test_readonly_db.py compares.
VIEW_NAMES = (
    "clients",
    "contract_types",
    "cost_operations",
    "cost_types",
    "deduction_types",
    "invoice_deductions",
    "invoices",
    "operational_cost_types",
    "project_groups",
    "projects",
    "transactions",
)


def _db(ctx: ToolContext) -> ReadOnlyDB:
    if not ctx.user.is_admin:  # never offered to them; checked here too
        raise ToolError("Tool SQL hanya untuk admin")
    if ctx.readonly is None:
        raise ToolError("Tool SQL belum dikonfigurasi di server")
    return ctx.readonly


class DescribeViewsInput(BaseModel):
    pass


async def describe_views(ctx: ToolContext, args: DescribeViewsInput) -> dict[str, Any]:
    try:
        views = await _db(ctx).views()
    except (psycopg.Error, DBAPIError) as exc:
        raise ToolError("Database tidak terjangkau") from exc
    return {
        "views": {
            view.name: {"kolom": view.columns} | ({"catatan": view.note} if view.note else {})
            for view in views.values()
        }
    }


DESCRIBE_VIEWS = Tool(
    name="describe_views",
    description="Daftar view database yang bisa dibaca run_sql, dengan kolom dan tipenya. "
    "Panggil sebelum menulis query run_sql bila nama kolomnya belum diketahui.",
    input_model=DescribeViewsInput,
    handler=describe_views,
    label="Struktur data",
)


class RunSqlInput(BaseModel):
    query: str = Field(min_length=1, max_length=10_000, description="Satu query SELECT PostgreSQL.")


async def run_sql(ctx: ToolContext, args: RunSqlInput) -> dict[str, Any]:
    db = _db(ctx)
    try:
        sql = guard_select(args.query, (await db.views()).keys())
        columns, rows = await db.select(sql, max_rows=MAX_SQL_ROWS + 1)
    except UnsafeQuery as exc:
        raise ToolError(f"Query ditolak: {exc}", log=f"Query ditolak: {exc.log}") from exc
    except psycopg.errors.QueryCanceled as exc:
        seconds = db.timeout_ms / 1000
        raise ToolError(
            f"Query dihentikan: lebih dari {seconds:g} detik. Sederhanakan atau persempit."
        ) from exc
    except psycopg.Error as exc:
        # PostgreSQL may quote a value of the query: the log gets the kind of error only.
        kind = type(exc).__name__
        raise ToolError(
            f"Database menolak query: {_message(exc)}", log=f"Database menolak query: {kind}"
        ) from exc
    except DBAPIError as exc:  # no connection from the pool
        raise ToolError("Database tidak terjangkau") from exc

    duplicates = [name for name, n in Counter(columns).items() if n > 1]
    if duplicates:
        raise ToolError(f"Beri alias unik (AS ...) pada kolom: {', '.join(duplicates)}")
    records = [dict(zip(columns, map(_json, row), strict=True)) for row in rows[:MAX_SQL_ROWS]]
    return {
        "dataset_id": ctx.save_dataset(records),
        "columns": columns,
        "count": len(records),
        "limit_reached": len(rows) > MAX_SQL_ROWS,
        "rows": records[:MAX_ROWS],
        "truncated": len(records) > MAX_ROWS,
    }


RUN_SQL = Tool(
    name="run_sql",
    description="Jalankan satu query SELECT (PostgreSQL). View yang ada, dengan nama persis: "
    f"{', '.join(VIEW_NAMES)}. Kolomnya dari describe_views: panggil dulu bila belum. Pakai "
    "hanya bila tool lain tidak bisa menjawab, misalnya pertanyaan yang menggabungkan beberapa "
    "data atau butuh filter yang tidak ada di tool lain. Hanya membaca: satu SELECT (boleh WITH, "
    "JOIN, UNION, GROUP BY), tanpa fungsi sistem. Hitung total dan kelompok di query (SUM, "
    "COUNT, GROUP BY), dan beri alias yang jelas pada tiap kolom. Maksimal 500 baris "
    "(limit_reached: hasil terpotong) dan 5 detik. Hasilnya dataset untuk show_table: count "
    "adalah jumlah baris, rows hanya 50 baris pertama. Uang dalam rupiah. bulan_realisasi teks "
    "'YYYY-MM'; periode_tagihan array teks 'YYYY-MM' (pakai ANY). Status invoice Submit (belum "
    "dibayar) atau Kliring (sudah dibayar); penerimaan adalah nilai_penerimaan invoice Kliring "
    "(tanpa PPN; PPN di kolom nilai_ppn).",
    input_model=RunSqlInput,
    handler=run_sql,
    label="Query SQL",
)


def _message(exc: psycopg.Error) -> str:
    """PostgreSQL's own words (e.g. column "x" does not exist), and its hint if any."""
    diag = exc.diag
    message = diag.message_primary or str(exc).strip().splitlines()[0]
    return f"{message} ({diag.message_hint})" if diag.message_hint else message


def _json(value: Any) -> Any:
    """A database value as JSON: amounts as numbers, dates as ISO text."""
    if isinstance(value, Decimal):
        return int(value) if value == value.to_integral_value() else float(value)
    if isinstance(value, date | datetime | time):
        return value.isoformat()
    if isinstance(value, list):
        return [_json(item) for item in value]
    if value is None or isinstance(value, str | int | float | dict):
        return value
    return str(value)  # uuid, interval and the like
