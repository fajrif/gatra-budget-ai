"""Wide sheets: a row per project and the same columns again for every month."""

import io
import json
from collections.abc import Sequence
from datetime import date
from pathlib import Path
from typing import Any

import pytest
from openpyxl import Workbook
from openpyxl.worksheet.worksheet import Worksheet
from pydantic import ValidationError
from sqlalchemy.ext.asyncio import AsyncSession

from app.agent.tools.registry import ToolContext, ToolError
from app.excel.blocks import title_periods
from app.excel.inspect import describe
from app.excel.mapping import (
    Blocks,
    DateFrom,
    FieldRule,
    Mapping,
    MappingError,
    apply,
    check,
    number,
)
from app.excel.reader import Sheet, read_workbook
from app.excel.references import Entry, References
from app.excel.templates import INVOICES
from app.excel.validate import Row
from app.files.attached import AttachedFiles
from app.imports import mappings
from app.models import Conversation, ImportMapping
from tests.auth import USER_ID
from tests.fake_backend import FakeBackend
from tests.import_setup import dry_run, run, stored_file

COLUMNS = ["Tagihan - PPH", "Status", "Sudah dibayar", "Tgl Bayar / Jumlah"]
MONTHS = ["Desember 2025", date(2026, 1, 1), "Perkiraan Tagihan Februari 2026"]
ROWS: list[list[Any]] = [
    ["EOS Klaten", 1]
    + [7_000_000, None, 7_000_000, "05 Januari 2026"]
    + [7_000_000, None, 6_900_000, "10 Februari 2026"]
    + [7_000_000, None, None, None],
    ["EOS Bali", 2]
    + [None, None, None, None]
    + [None, None, 5_000_000, date(2026, 3, 1)]
    + [5_000_000, "Proses", None, None],
    ["Belum ada tagihan", 1],
]


def wide_xlsx(months: Sequence[Any] = MONTHS, merge: bool = True, notes: bool = True) -> bytes:
    book = Workbook()
    sheet: Worksheet = book.active  # pyright: ignore[reportAssignmentType]
    sheet.title = "Monitor"
    top: list[Any] = ["Nama Pekerjaan", "Jumlah"]
    for month in months:
        top += [month, None, None, None]
    sheet.append(top)
    sheet.append([None, None, *COLUMNS * len(months)])
    for row in ROWS:
        extra = [6_000_000, None, None, None] if len(months) > 3 and len(row) > 2 else []
        sheet.append(row + extra)
    if merge:
        for index in range(len(months)):
            left = 3 + index * 4
            sheet.merge_cells(start_row=1, end_row=1, start_column=left, end_column=left + 3)
    if notes:
        sheet.append(["Total :", 3, 14_000_000])
        # A payment log under the total, in the columns of a block.
        sheet.append(["12 Februari 2026", 646_907_259, 646_907_259])
    buffer = io.BytesIO()
    book.save(buffer)
    return buffer.getvalue()


def wide(**options: Any) -> Sheet:
    (sheet,) = read_workbook(wide_xlsx(**options), "xlsx")
    return sheet


FIELDS: list[dict[str, Any]] = [
    {"key": "no_sp2k", "column": "A"},
    {"key": "no_invoice", "format": "INV-{periode}-{urut}"},
    {"key": "nama_invoice", "format": "Tagihan {nama_bulan}"},
    {
        "key": "tgl_tagihan",
        "date_from": {"field": "tgl_bayar", "days": -25},
        "fallback": {"date_from": {"field": "periode_tagihan", "months": -1, "day": 10}},
    },
    {
        "key": "status",
        "if_filled": {"field": "tgl_bayar", "filled": "Kliring", "empty": "Submit"},
    },
    {"key": "metode_pembayaran", "constant": "Kontrak"},
    {"key": "periode_tagihan", "block_title": True},
    {"key": "tgl_bayar", "column": "F"},
    {"key": "nilai", "column": "C", "fallback": {"column": "E"}},
    {"key": "nilai_penerimaan", "column": "E"},
    {"key": "nilai_ppn", "constant": "0"},
    {"key": "jenis_potongan", "constant": "PPh Badan", "only_if_short": True},
]
WIDE: dict[str, Any] = {
    "sheet": "Monitor",
    "header_row": 1,
    "blocks": {"first": "C", "width": 4},
    "stop_at_total": True,
    "fields": FIELDS,
}


def mapping(**changes: Any) -> Mapping:
    return Mapping.model_validate(WIDE | changes)


def test_the_blocks_are_described_once() -> None:
    info = describe(wide())
    assert (info["baris_header"], info["baris_header_kedua"]) == (1, 2)
    assert info["baris_setelah_total"] == 1
    blocks = info["blok_berulang"]
    assert (blocks["kolom_pertama"], blocks["lebar"], blocks["jumlah"]) == ("C", 4, 3)
    assert blocks["judul"] == {
        "C": "Desember 2025",
        "G": "2026-01-01",
        "K": "Perkiraan Tagihan Februari 2026",
    }
    assert [(c["kolom"], c["nama"]) for c in info["kolom"]] == [
        ("A", "Nama Pekerjaan"),
        ("B", "Jumlah"),
        *zip("CDEF", COLUMNS, strict=True),
    ]


def test_titles_that_are_not_merged_are_found_too() -> None:
    assert describe(wide(merge=False)) == describe(wide())


def test_a_block_may_be_one_column() -> None:
    sheet = Sheet(
        "S", False, [["Proyek", "Jan 2026", "Feb 2026", "Mar 2026", "Total"], ["A", 1, 2, 3, 6]], []
    )
    assert describe(sheet)["blok_berulang"]["jumlah"] == 3
    fields = [
        {"key": "no_sp2k", "column": "A"},
        {"key": "periode_tagihan", "block_title": True},
        {"key": "nilai", "column": "B"},
    ]
    rule = Mapping.model_validate(
        {"sheet": "S", "header_row": 1, "blocks": {"first": "B", "width": 1}, "fields": fields}
    )
    rows = apply(sheet, INVOICES, rule).rows
    assert [(r.values["periode_tagihan"], r.values["nilai"]) for r in rows] == [
        ("2026-01", "1"),
        ("2026-02", "2"),
        ("2026-03", "3"),
    ]


def test_an_ordinary_list_has_no_blocks() -> None:
    rows: list[Any] = [["Nama", "Status", "Nilai"], ["Budi", "Lunas", 1], ["Ani", "Belum", 2]]
    info = describe(Sheet("S", False, rows, []))
    assert "blok_berulang" not in info
    assert info["baris_header"] == 1


def test_every_filled_block_becomes_a_row() -> None:
    check(INVOICES, mapping())
    mapped = apply(wide(), INVOICES, mapping())
    assert mapped.errors == []
    keys = ("no_sp2k", "no_invoice", "tgl_tagihan", "status", "tgl_bayar", "nilai")
    keys += ("nilai_penerimaan", "jenis_potongan", "nama_invoice")
    rows = number(mapped.rows, ["INV-2026-02-007", "INV-2026-02-x", "INV-2025-12"])
    assert [tuple(row.values[key] for key in keys) for row in rows] == [
        ("EOS Klaten", "INV-2025-12-001", "2025-12-11", "Kliring", "2026-01-05", "7000000")
        + ("7000000", None, "Tagihan Desember 2025"),
        ("EOS Klaten", "INV-2026-01-001", "2026-01-16", "Kliring", "2026-02-10", "7000000")
        + ("6900000", "PPh Badan", "Tagihan Januari 2026"),
        ("EOS Klaten", "INV-2026-02-008", "2026-01-10", "Submit", None, "7000000")
        + (None, None, "Tagihan Februari 2026"),
        # Nothing billed, only paid: the amount is the one received.
        ("EOS Bali", "INV-2026-01-002", "2026-02-04", "Kliring", "2026-03-01", "5000000")
        + ("5000000", None, "Tagihan Januari 2026"),
        ("EOS Bali", "INV-2026-02-009", "2026-01-10", "Submit", None, "5000000")
        + (None, None, "Tagihan Februari 2026"),
    ]
    assert [(row.number, row.origin) for row in rows][:2] == [
        (2, "baris 3, Desember 2025 (kolom C-F)"),
        (3, "baris 3, Januari 2026 (kolom G-J)"),
    ]
    assert [(s.row, s.reason) for s in mapped.skipped] == [
        (6, "baris total; baris 7-7 di bawahnya tidak dibaca"),
        (5, "semua blok kosong"),
    ]


def test_only_some_blocks_with_the_letters_of_the_first() -> None:
    blocks = {"first": "C", "width": 4, "start": "G", "last": "G"}
    rows = apply(wide(), INVOICES, mapping(blocks=blocks)).rows
    assert [row.values["periode_tagihan"] for row in rows] == ["2026-01", "2026-01"]


def test_notes_under_the_total_are_not_read() -> None:
    assert len(apply(wide(), INVOICES, mapping(stop_at_total=None)).rows) == 5
    # Read on when the data does continue: then the log is a row, as the mapping said.
    assert len(apply(wide(), INVOICES, mapping(stop_at_total=False)).rows) == 6
    sheet = wide()
    sheet.rows.append(["Total", None, 1])  # subtotals of groups, perhaps
    with pytest.raises(MappingError, match="beberapa baris total"):
        apply(sheet, INVOICES, mapping(stop_at_total=None))
    assert len(apply(sheet, INVOICES, mapping(stop_at_total=True)).rows) == 5


def test_an_amount_merged_over_two_projects_is_counted_once() -> None:
    sheet = wide()
    sheet.merged.extend(((2, col), (3, col)) for col in range(2, 6))  # C3:C4 to F3:F4
    mapped = apply(sheet, INVOICES, mapping())
    assert [r.origin for r in mapped.rows if r.values["periode_tagihan"] == "2025-12"] == [
        "baris 3, Desember 2025 (kolom C-F)"
    ]
    assert ("baris 4, Desember 2025 (kolom C-F)", 4) in [(s.origin, s.row) for s in mapped.skipped]
    # Only the date is shared: it belongs to both.
    sheet = wide()
    sheet.merged.append(((2, 9), (3, 9)))  # J3:J4
    sheet.rows[3][9] = None
    rows = apply(sheet, INVOICES, mapping()).rows
    paid = [r.values["tgl_bayar"] for r in rows if r.values["periode_tagihan"] == "2026-01"]
    assert paid == ["2026-02-10", "2026-02-10"]


def test_a_date_that_cannot_be_read_is_not_an_unpaid_invoice() -> None:
    sheet = wide()
    sheet.rows[2][5] = "24 Januari"
    mapped = apply(sheet, INVOICES, mapping())
    assert mapped.rows[0].values["status"] == "Kliring"
    assert [(e.row, e.field) for e in mapped.errors] == [(2, "tgl_bayar"), (2, "tgl_tagihan")]
    assert "tgl_bayar baris ini belum terbaca" in mapped.errors[1].message


@pytest.mark.parametrize(
    ("changes", "message"),
    [
        ({"blocks": None}, "block_title perlu blocks"),
        ({"blocks": {"first": "H", "width": 4}}, "tidak ada kolom blok pertama"),
        ({"fill_down": ["C"]}, "fill_down hanya untuk kolom di luar blok"),
        ({"fields": FIELDS[:7] + FIELDS[8:]}, "dihitung dari tgl_bayar"),
        (
            {"fields": [*FIELDS, {"key": "description", "format": "{A} {bulan}"}]},
            "{bulan} tidak dikenal",
        ),
        ({"fields": [*FIELDS, {"key": "description", "format": "{urut}"}]}, "kolom nomor"),
    ],
)
def test_a_mapping_that_cannot_work_is_refused(changes: dict[str, Any], message: str) -> None:
    with pytest.raises(MappingError, match=message):
        check(INVOICES, mapping(**changes))


def test_fields_computed_from_each_other_are_refused() -> None:
    fields = [dict(f) for f in FIELDS]
    fields[7] = {"key": "tgl_bayar", "date_from": {"field": "tgl_tagihan", "days": 25}}
    with pytest.raises(MappingError, match="saling bergantung"):
        check(INVOICES, mapping(fields=fields))


def test_a_letter_of_another_block_is_refused() -> None:
    fields = [*FIELDS, {"key": "description", "column": "H"}]
    with pytest.raises(MappingError, match="ada di blok lain"):
        apply(wide(), INVOICES, mapping(fields=fields))


def test_a_block_that_breaks_the_pattern_is_refused() -> None:
    sheet = wide()
    sheet.rows[1][8] = "PPN"
    blocks = {"first": "C", "width": 4, "last": "K"}
    with pytest.raises(MappingError, match="blok 2 .* tidak sama dengan blok pertama"):
        apply(sheet, INVOICES, mapping(blocks=blocks))
    with pytest.raises(ValidationError, match="bukan awal blok"):
        Blocks(first="C", width=4, last="L")


@pytest.mark.parametrize(
    ("title", "months"),
    [
        ("Perkiraan Pekerjaan Oktober 2025", "2025-10"),
        ("Okt 24", "2024-10"),
        (" April 2024", "2024-04"),
        (date(2024, 9, 1), "2024-09"),
        ("Tagihan Jan - Mar 2026", "2026-01, 2026-02, 2026-03"),
    ],
)
def test_months_in_titles(title: Any, months: str) -> None:
    assert title_periods(title) == months


def test_a_day_past_the_end_of_the_month_is_its_last() -> None:
    fields = [dict(f) for f in FIELDS]
    fields[3] = {
        "key": "tgl_tagihan",
        "date_from": DateFrom(field="periode_tagihan", day=31).model_dump(),
    }
    rows = apply(wide(), INVOICES, mapping(fields=fields)).rows
    assert rows[2].values["tgl_tagihan"] == "2026-02-28"


def test_a_cell_is_never_taken_for_a_running_number() -> None:
    sheet = wide()
    sheet.rows[2][0] = "EOS {urut}"
    rule = FieldRule(key="nama_invoice", format="{A} {nama_bulan}")
    fields = [f for f in FIELDS if f["key"] != "nama_invoice"] + [rule.model_dump()]
    rows = number(apply(sheet, INVOICES, mapping(fields=fields)).rows, [])
    assert rows[0].values["nama_invoice"] == "EOS {urut} Desember 2025"


def test_a_title_shared_by_two_contracts_is_told_apart_by_the_month() -> None:
    references = References(
        {
            "project": [
                Entry("SP-1", "EOS Klaten", ("2025-01", "2025-12")),
                Entry("SP-2", "EOS  klaten", ("2026-01", "2026-12")),
                Entry("SP-3", "EOS Bali", ("2026-01", "2026-12")),
            ]
        }
    )
    assert references.match("project", "eos klaten", ("2025-12",)).name == "SP-1"
    assert references.match("project", "EOS Klaten", ("2026-01",)).name == "SP-2"
    for months in [(), ("2024-01",)]:
        match = references.match("project", "EOS Klaten", months)
        assert (match.status, len(match.candidates)) == ("ask", 2)
    # The only one of its title: found, and the contract rule reports the month.
    assert references.match("project", "EOS Bali", ("2024-01",)).name == "SP-3"


def test_running_numbers_of_ordinary_rows() -> None:
    rows = [Row(4, {"no_invoice": "A-\x00"}), Row(5, {"no_invoice": "B"})]
    assert [r.values["no_invoice"] for r in number(rows, [])] == ["A-001", "B"]


# --- through the tools ------------------------------------------------------------------------


def project(code: str, title: str) -> dict[str, Any]:
    return {
        "no_sp2k": code,
        "judul_pekerjaan": title,
        "tanggal_mulai": "2025-01-01",
        "tanggal_selesai": "2026-12-31",
    }


def invoice(no: str, code: str, month: str, status: str) -> dict[str, Any]:
    return {
        "no_invoice": no,
        "project": {"no_sp2k": code},
        "periode_tagihan": [month],
        "status": status,
        "nama_invoice": "Nama dari user",
        "tgl_tagihan": "2026-01-20",
        "manajemen_fee": 250_000,
    }


@pytest.fixture
async def file_id(
    ctx: ToolContext,
    db_session: AsyncSession,
    conversation: Conversation,
    tmp_path: Path,
    fake_backend: FakeBackend,
) -> str:
    stored = await stored_file(db_session, tmp_path, conversation.id, wide_xlsx())
    assert ctx.files is not None
    ctx.files = AttachedFiles(ctx.files.store, {stored.id: stored})
    projects = [project("SP-1", "EOS Klaten"), project("SP-2", "EOS Bali")]
    fake_backend.reply("/api/projects", {"projects": projects})
    fake_backend.reply("/api/deduction-types", {"deduction_types": [{"nama": "PPh Badan"}]})
    fake_backend.reply("/api/invoices", {"invoices": []})
    fake_backend.reply("/api/invoices/import", dry_run(5))
    return str(stored.id)


async def test_a_wide_file_through_apply_mapping(ctx: ToolContext, file_id: str) -> None:
    result = await run(ctx, "apply_mapping", file_id=file_id, template="invoices", **WIDE)
    assert (result["baris"], result["siap"]) == (5, 5)
    assert {a["menjadi"] for a in result["disesuaikan_otomatis"]} == {"SP-1", "SP-2"}
    card = ctx.take_parts()[0]["job"]
    shown = {item["target"]: item for item in card["mapping"]}
    assert shown["nilai"]["source"] == "Tagihan - PPH (C)"
    assert shown["periode_tagihan"]["source"] == "Judul blok"
    assert shown["tgl_tagihan"]["source"] == "Dihitung: tgl_bayar - 25 hari"
    assert shown["tgl_tagihan"]["note"] == (
        "bila kosong: tanggal 10, 1 bulan sebelum periode_tagihan"
    )


async def test_a_problem_says_where_it_is_in_the_sheet(
    ctx: ToolContext, file_id: str, fake_backend: FakeBackend
) -> None:
    fake_backend.reply("/api/projects", {"projects": [project("SP-1", "EOS Klaten")]})
    result = await run(ctx, "apply_mapping", file_id=file_id, template="invoices", **WIDE)
    assert result["masalah"][0]["asal"] == [
        "baris 4, Januari 2026 (kolom G-J)",
        "baris 4, Perkiraan Tagihan Februari 2026 (kolom K-N)",
    ]
    issue = ctx.take_parts()[0]["job"]["issues"][0]
    assert issue["message"].endswith("(asal: baris 4, Januari 2026 (kolom G-J))")
    # Correcting a cell keeps the origin of every row.
    patch = {"row": issue["row"], "field": "no_sp2k", "value": "SP-1"}
    result = await run(ctx, "patch_rows", job_id=result["job_id"], patches=[patch])
    assert result["masalah"][0]["asal"] == ["baris 4, Perkiraan Tagihan Februari 2026 (kolom K-N)"]


EXISTING = [
    invoice("INV-LAMA", "SP-1", "2025-12", "Kliring"),
    invoice("INV-2026-01-004", "SP-1", "2026-01", "Submit"),
]


async def test_invoices_already_in_the_system_are_the_users_choice(
    ctx: ToolContext, file_id: str, fake_backend: FakeBackend
) -> None:
    fake_backend.reply("/api/invoices", {"invoices": EXISTING})
    arguments = WIDE | {"file_id": file_id, "template": "invoices"}
    with pytest.raises(ToolError, match=r"2 dari 5 baris .* \(1 masih Submit\)"):
        await run(ctx, "apply_mapping", **arguments)

    result = await run(ctx, "apply_mapping", **arguments, existing="skip")
    assert result["baris"] == 3
    assert "dilewati_per_alasan" not in result  # few enough to be listed
    assert {
        "baris": "baris 3, Desember 2025 (kolom C-F)",
        "alasan": "sudah ada di sistem: INV-LAMA",
    } in (result["dilewati"])
    assert (await run(ctx, "apply_mapping", **arguments, existing="new"))["baris"] == 5


async def test_an_update_keeps_what_the_file_does_not_say(
    ctx: ToolContext, file_id: str, fake_backend: FakeBackend
) -> None:
    fake_backend.reply("/api/invoices", {"invoices": EXISTING})
    arguments = WIDE | {"file_id": file_id, "template": "invoices", "existing": "update"}
    result = await run(ctx, "apply_mapping", **arguments)
    assert result["baris"] == 4  # the one already Kliring is left alone
    row = ctx.take_parts()[0]["job"]["preview_rows"][0]
    assert (row["no_invoice"], row["tgl_tagihan"], row["status"]) == (
        "INV-2026-01-004",
        "2026-01-20",
        "Kliring",
    )
    sent = [r for r in fake_backend.requests if r.url.path == "/api/invoices/import"][-1]
    assert b'"manajemen_fee":"250000"' in sent.content.replace(b" ", b"")


PROJECT_FIELDS: list[dict[str, Any]] = [
    {"key": "no_sp2k", "format": "SP2K-ICON-2026-{urut}"},
    {"key": "judul_pekerjaan", "column": "A"},
    {"key": "tanggal_mulai", "constant": "2026-01-01"},
    {"key": "tanggal_selesai", "constant": "2026-12-31"},
    {"key": "nilai_pekerjaan", "constant": "100000000"},
    {
        "key": "contract_type",
        "column": "A",
        "contains": {"klaten": "EOS", "SDM": "TAD"},
        "fallback": {"constant": "Project"},
    },
]


async def test_projects_are_made_from_the_blocks_of_a_year(
    ctx: ToolContext, file_id: str, fake_backend: FakeBackend
) -> None:
    kinds = [{"name": "EOS"}, {"name": "TAD"}, {"name": "Project"}]
    fake_backend.reply("/api/contract-types", {"contract_types": kinds})
    fake_backend.reply("/api/clients", {"clients": []})
    fake_backend.reply("/api/project-groups", {"project_groups": None})  # as sent when empty
    fake_backend.reply("/api/projects/import", dry_run(2))
    old = project("SP2K-ICON-2026-004", "eos klaten") | {"tanggal_selesai": "2025-12-31"}
    fake_backend.reply("/api/projects", {"projects": [old]})
    arguments = WIDE | {"file_id": file_id, "template": "projects", "fields": PROJECT_FIELDS}
    arguments["blocks"] = {"first": "C", "width": 4, "start": "G", "once": True}

    result = await run(ctx, "apply_mapping", **arguments)
    assert (result["baris"], result["siap"]) == (2, 2)
    sent = [r for r in fake_backend.requests if r.url.path == "/api/projects/import"][-1]
    rows = json.loads(sent.content)["rows"]
    keys = ("row", "no_sp2k", "judul_pekerjaan", "contract_type")
    assert [tuple(row[key] for key in keys) for row in rows] == [
        (3, "SP2K-ICON-2026-005", "EOS Klaten", "EOS"),
        (4, "SP2K-ICON-2026-006", "EOS Bali", "Project"),
    ]
    # Only the projects billed in the chosen months: none but the first in December 2025.
    december = arguments | {"blocks": arguments["blocks"] | {"start": "C", "last": "C"}}
    assert (await run(ctx, "apply_mapping", **december))["baris"] == 1

    # The same title with a contract over the same months is the user's choice.
    fake_backend.reply("/api/projects", {"projects": [project("SP-9", "EOS Klaten")]})
    with pytest.raises(ToolError, match="1 dari 2 proyek sudah ada"):
        await run(ctx, "apply_mapping", **arguments)
    assert (await run(ctx, "apply_mapping", **arguments, existing="skip"))["baris"] == 1
    assert (await run(ctx, "apply_mapping", **arguments, existing="new"))["baris"] == 2


async def test_values_to_correct_are_listed_apart_from_missing_projects(
    ctx: ToolContext, file_id: str, fake_backend: FakeBackend
) -> None:
    fake_backend.reply("/api/projects", {"projects": [project("SP-2", "EOS Bali")]})
    fields = [f for f in FIELDS if f["key"] != "jenis_potongan"]
    arguments = WIDE | {"file_id": file_id, "template": "invoices", "fields": fields}
    result = await run(ctx, "apply_mapping", **arguments)
    assert result["perlu_diperbaiki"] == 3
    listed = result["data_perlu_dicek"]
    assert listed["isi"] == [
        {
            "baris": 3,
            "asal": "baris 3, Januari 2026 (kolom G-J)",
            "nama": "EOS Klaten",
            "kolom": "jenis_potongan",
            "masalah": "wajib diisi bila nilai_penerimaan lebih kecil dari nilai",
            "nilai": 7_000_000.0,
            "nilai_penerimaan": 6_900_000.0,
        }
    ]
    assert ctx.datasets[listed["dataset_id"]] == listed["isi"]
    assert ctx.take_parts()[0]["job"]["issues"][0]["field"] == "jenis_potongan"


# --- as a saved template ----------------------------------------------------------------------


def saved_template() -> ImportMapping:
    rule = mapping()
    names = mappings.headers_at(wide(), 1)
    return ImportMapping(
        name="Monitor",
        kind="invoices",
        sheet="Monitor",
        header_row=1,
        headers=[{"column": letter, "name": name} for letter, name in names.items()],
        rule=rule.model_dump(mode="json"),
        created_by_id=USER_ID,
    )


def test_a_template_fits_next_months_file() -> None:
    saved = saved_template()
    same = mappings.fit(saved, wide())
    assert isinstance(same, mappings.Fit)
    assert same.differences == []

    longer = wide(months=[*MONTHS, "Maret 2026"])
    found = mappings.fit(saved, longer)
    assert isinstance(found, mappings.Fit)
    assert found.differences == [
        "blok Desember 2025 s/d Maret 2026, di template Desember 2025 s/d "
        "Perkiraan Tagihan Februari 2026"
    ]
    rule = mappings.applied(saved, longer, found, None)
    assert len(apply(longer, INVOICES, rule).rows) == 7
    rule = mappings.applied(saved, longer, found, None, start="O", existing="skip")
    rows = apply(longer, INVOICES, rule).rows
    assert ({r.values["periode_tagihan"] for r in rows}, rule.existing) == ({"2026-03"}, "skip")


def test_a_template_does_not_fit_when_a_block_column_changed() -> None:
    sheet = wide()
    for col in (4, 8, 12):
        sheet.rows[1][col] = "Dibayar termasuk PPN"
    assert "kolom E seharusnya “Sudah dibayar”" in str(mappings.fit(saved_template(), sheet))
