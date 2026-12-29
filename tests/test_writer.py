"""The output file: the layout of the Import Excel dialog's template, read back by its
parseImportFile (dialog_text) as the values that passed the check."""

import json
import re
import shutil
import subprocess
from datetime import date, datetime
from io import BytesIO
from pathlib import Path
from typing import cast

import pytest
from openpyxl import load_workbook
from openpyxl.utils import get_column_letter
from openpyxl.worksheet.datavalidation import DataValidation
from openpyxl.worksheet.worksheet import Worksheet

from app.excel.normalize import normalize
from app.excel.reader import Cell
from app.excel.references import Entry, References
from app.excel.templates import DATA_SHEET, MAX_ROWS, TEMPLATES
from app.excel.validate import Row, RowError
from app.excel.writer import (
    DROPDOWN_ERROR,
    DROPDOWN_ERROR_TITLE,
    GENERAL_RULES,
    GUIDE_HEADER,
    PROBLEM_HEADER,
    PROBLEM_RULE,
    PROBLEM_SHEET,
    REFERENCE_LISTS,
    Written,
    cell_value,
    write_template,
)
from tests.test_templates import EXCEL_IMPORT, dialog_text

INVOICES = TEMPLATES["invoices"]
PROJECTS = TEMPLATES["projects"]

REFERENCES = References(
    {
        "project": [
            Entry("SP2K/DEMO/2026/001", "Jasa Tenaga Kerja Batam"),
            Entry("SP2K/DEMO/2026/002", "Jasa Tenaga Kerja Medan"),
        ],
        "deduction_type": [Entry("PPh Badan")],
        "client": [Entry("ICON+"), Entry("PLN")],
        "contract_type": [Entry("EOS"), Entry("TAD")],
        "project_group": [],
    }
)


def invoice(number: int, **changes: str | None) -> Row:
    values: dict[str, str | None] = {
        "no_sp2k": "SP2K/DEMO/2026/001",
        "no_invoice": f"INV/{number:03}",
        "nama_invoice": "Tagihan Januari",
        "tgl_tagihan": "2026-02-10",
        "status": "Kliring",
        "metode_pembayaran": "SPR",
        "periode_tagihan": "2026-01, 2026-02",
        "tgl_bayar": "2026-02-20",
        "nilai": "7501266.74",
        "nilai_penerimaan": "7351241.41",
        "nilai_ppn": "0",
        "jenis_potongan": "PPh Badan",
        "manajemen_fee": "150000",
        "description": None,
    }
    return Row(number, values | changes)


def written(output: Written) -> dict[str, Worksheet]:
    workbook = load_workbook(BytesIO(output.data))
    assert len(workbook.sheetnames) == output.sheet_count
    sheets: dict[str, Worksheet] = {}
    for sheet in workbook.worksheets:
        assert isinstance(sheet, Worksheet)  # a written file has no chart sheets
        sheets[sheet.title] = sheet
    # No cell comments anywhere: ExcelJS cannot open a file with openpyxl's comments.
    for sheet in sheets.values():
        assert not any(cell.comment for row in sheet.iter_rows() for cell in row)
    return sheets


def lists(sheet: Worksheet) -> dict[str, DataValidation]:
    """The dropdowns of a sheet, by range."""
    return {str(v.sqref): v for v in sheet.data_validations.dataValidation if v.type == "list"}


def test_the_layout_is_the_import_dialogs_template() -> None:
    sheets = written(write_template(INVOICES, [invoice(7)], [], REFERENCES))

    assert list(sheets) == [DATA_SHEET, "Petunjuk", "Referensi"]
    data = sheets[DATA_SHEET]
    header = data[1]
    assert tuple(cell.value for cell in header) == INVOICES.keys
    assert data.freeze_panes == "A2"
    for column, (cell, field) in enumerate(zip(header, INVOICES.fields, strict=True), start=1):
        assert cell.font.b
        assert (cell.font.color is not None and cell.font.color.rgb == "FFB00020") == field.required
        assert data.column_dimensions[get_column_letter(column)].width == field.width
    # The template's note on each header cell, shown when the cell is selected.
    notes = {
        str(v.sqref): (v.promptTitle, v.prompt)
        for v in data.data_validations.dataValidation
        if v.showInputMessage and v.type is None
    }
    assert notes == {
        f"{get_column_letter(column)}1": ("Wajib" if field.required else "Opsional", field.note)
        for column, field in enumerate(INVOICES.fields, start=1)
    }

    guide = [[cell.value for cell in row] for row in sheets["Petunjuk"].iter_rows()]
    fields = len(INVOICES.fields)
    assert tuple(guide[0]) == GUIDE_HEADER
    assert guide[1] == ["no_sp2k", "Ya", INVOICES.fields[0].note, INVOICES.fields[0].example]
    assert guide[fields + 1] == [None] * 4
    assert guide[fields + 2][0] == "Aturan"
    rules = [row[0] for row in guide[fields + 3 :]]
    assert rules == [f"• {rule}" for rule in (*GENERAL_RULES, *INVOICES.rules)]

    reference = [[cell.value for cell in row] for row in sheets["Referensi"].iter_rows()]
    assert reference == [
        ["No SP2K (proyek yang sudah ada)"],
        ["SP2K/DEMO/2026/001 — Jasa Tenaga Kerja Batam"],
        ["SP2K/DEMO/2026/002 — Jasa Tenaga Kerja Medan"],
    ]

    dropdowns = lists(data)
    assert set(dropdowns) == {f"E2:E{MAX_ROWS + 1}", f"F2:F{MAX_ROWS + 1}"}
    assert dropdowns["E2:E1001"].formula1 == '"Submit,Kliring"'
    assert dropdowns["F2:F1001"].formula1 == '"Kontrak,SPR"'
    assert dropdowns["E2:E1001"].error == DROPDOWN_ERROR


def test_master_data_dropdowns_point_at_the_referensi_sheet() -> None:
    row = Row(2, dict.fromkeys(PROJECTS.keys))
    sheets = written(write_template(PROJECTS, [row], [], REFERENCES))

    headings = [cell.value for cell in sheets["Referensi"][1]]
    assert headings == ["Klien", "Jenis Kontrak", "Group Proyek"]
    dropdowns = {key: v.formula1 for key, v in lists(sheets[DATA_SHEET]).items()}
    # client and contract_type; the empty Group Proyek list offers no dropdown.
    assert dropdowns == {"I2:I1001": "Referensi!$A$2:$A$3", "J2:J1001": "Referensi!$B$2:$B$3"}


def test_the_dialog_reads_back_the_checked_values() -> None:
    rows = [
        invoice(7),
        invoice(8, status="Submit", metode_pembayaran="Kontrak", periode_tagihan="2026-03"),
        invoice(9, tgl_bayar=None, nilai_penerimaan=None, jenis_potongan=None, nilai="1500000"),
        invoice(12, no_invoice="001", description="=SUM(A1:A2) bukan rumus"),
    ]
    data = written(write_template(INVOICES, rows, [], REFERENCES))[DATA_SHEET]

    assert data.max_row == len(rows) + 1
    for index, row in enumerate(rows, start=2):
        for column, field in enumerate(INVOICES.fields, start=1):
            value = cast(Cell, data.cell(index, column).value)
            expected = row.values[field.key] or ""
            assert dialog_text(field.key, value) == expected, (index, field.key)
            # What the dialog sends is what apply_mapping would read from it.
            assert (normalize(field, value) or "") == expected
    assert isinstance(data["D2"].value, datetime)  # a date, as a typed-in template has
    assert data["D2"].number_format == "yyyy-mm-dd"
    assert data["I2"].value == 7501266.74
    assert data["G2"].data_type == "s"
    assert data["G2"].number_format == "@"
    assert data["N5"].data_type == "s"  # text, never a formula


def test_cells_with_a_problem_are_marked() -> None:
    rows = [invoice(7, no_sp2k="SP2K-BATAM-07"), invoice(8, tgl_tagihan=None), invoice(9)]
    problems = [
        RowError(7, "no_sp2k", "proyek dengan No SP2K 'SP2K-BATAM-07' tidak ditemukan"),
        RowError(8, "tgl_tagihan", "'kemarin' bukan tanggal"),
        RowError(8, "tgl_tagihan", "wajib diisi"),
        RowError(9, "row", "baris ini ditolak sistem"),  # of no single column
        RowError(40, "nilai", "baris lain"),  # not in this file
    ]
    sheets = written(write_template(INVOICES, rows, problems, REFERENCES))
    data = sheets[DATA_SHEET]

    shaded = {
        cell.coordinate
        for row in data.iter_rows(min_row=2)
        for cell in row
        if cell.fill.fill_type == "solid" and cell.fill.fgColor.rgb == "FFFFF2CC"
    }
    assert shaded == {"A2", "D3", "A4"}
    assert data["A2"].value == "SP2K-BATAM-07"
    listed = [[cell.value for cell in row] for row in sheets[PROBLEM_SHEET].iter_rows()]
    assert listed == [
        list(PROBLEM_HEADER),
        [2, 7, "no_sp2k", "proyek dengan No SP2K 'SP2K-BATAM-07' tidak ditemukan"],
        [3, 8, "tgl_tagihan", "'kemarin' bukan tanggal"],
        [3, 8, "tgl_tagihan", "wajib diisi"],
        [4, 9, "no_sp2k", "baris ini ditolak sistem"],
    ]
    rules = [row[0].value for row in sheets["Petunjuk"].iter_rows()]
    assert rules[-1] == f"• {PROBLEM_RULE}"


def test_a_file_without_problems_has_no_masalah_sheet() -> None:
    sheets = written(write_template(INVOICES, [invoice(7)], [], REFERENCES))
    assert PROBLEM_SHEET not in sheets
    rules = [row[0].value for row in sheets["Petunjuk"].iter_rows()]
    assert f"• {PROBLEM_RULE}" not in rules


@pytest.mark.parametrize(
    ("type_", "text", "value"),
    [
        ("date", "2026-02-10", date(2026, 2, 10)),
        ("date", "10/02/2026", "10/02/2026"),  # not checked yet: kept as it is
        ("number", "1500000", 1500000),
        ("number", "7501266.74", 7501266.74),
        ("number", "0.12345678901234567890", "0.12345678901234567890"),  # more than a float
        ("number", "Rp 1.500", "Rp 1.500"),
        ("integer", "12", 12),
        ("text", "001", "001"),
        ("text", "", None),
        ("text", None, None),
    ],
)
def test_cell_values(type_: str, text: str | None, value: object) -> None:
    field = next(f for t in TEMPLATES.values() for f in t.fields if f.type == type_)
    assert cell_value(field, text) == value
    assert type(cell_value(field, text)) is type(value)


def test_characters_a_file_cannot_hold_are_left_out() -> None:
    row = invoice(7, description="baris\x00 satu\x1f")
    data = written(write_template(INVOICES, [row], [], REFERENCES))[DATA_SHEET]
    assert data["N2"].value == "baris satu"


def test_at_most_one_import_per_file() -> None:
    rows = [invoice(n) for n in range(MAX_ROWS + 1)]
    with pytest.raises(ValueError, match="at most 1000"):
        write_template(INVOICES, rows, [], REFERENCES)


def test_the_texts_are_the_import_dialogs() -> None:
    if not EXCEL_IMPORT.exists():
        pytest.skip("gatra-budget-frontend is not checked out next to this repo")
    source = EXCEL_IMPORT.read_text()
    texts = [
        *(rule.replace(str(MAX_ROWS), "${MAX_ROWS}") for rule in GENERAL_RULES),
        *GUIDE_HEADER,
        DROPDOWN_ERROR_TITLE,
        DROPDOWN_ERROR,
        *(item.heading for lists in REFERENCE_LISTS.values() for item in lists),
    ]
    for text in texts:
        assert text in source, text
    mapping = re.search(r"const key = \{ (.*?) \}\[list\.heading\]", source)
    assert mapping, "the heading -> column map of the dropdowns not found in excelImport.ts"
    dropdowns = dict(re.findall(r"'?([\w ]+?)'?: '(\w+)'", mapping[1]))
    lists = [item for items in REFERENCE_LISTS.values() for item in items]
    ours = {item.heading: item.reference for item in lists if item.dropdown}
    assert dropdowns == ours


# ExcelJS reads the file in the Import Excel dialog. A copy of cellToText in excelImport.ts.
EXCELJS_READ = r"""
const ExcelJS = require(process.argv[1]);
const pad = (n) => String(n).padStart(2, '0');
const cellToText = (value) => {
  if (value === null || value === undefined) return '';
  if (value instanceof Date) {
    return `${value.getUTCFullYear()}-${pad(value.getUTCMonth() + 1)}-${pad(value.getUTCDate())}`;
  }
  if (typeof value === 'number' || typeof value === 'boolean') return String(value);
  if (typeof value === 'string') return value.trim();
  if ('richText' in value) return value.richText.map((part) => part.text).join('').trim();
  if ('result' in value) return cellToText(value.result);
  if ('text' in value) return String(value.text).trim();
  return '';
};
(async () => {
  const workbook = new ExcelJS.Workbook();
  await workbook.xlsx.readFile(process.argv[2]);
  const sheet = workbook.getWorksheet('Data');
  const rows = [];
  sheet.eachRow((row) => rows.push(Array.from(row.values.slice(1), cellToText)));
  console.log(JSON.stringify({ sheets: workbook.worksheets.map((s) => s.name), rows }));
})().catch((error) => { console.error(String(error)); process.exit(1); });
"""


def test_exceljs_opens_the_file(tmp_path: Path) -> None:
    """The import dialog's own reader. openpyxl reads things ExcelJS cannot (cell comments)."""
    exceljs = EXCEL_IMPORT.parents[2] / "node_modules/exceljs"
    node = shutil.which("node")
    if node is None or not exceljs.exists():
        pytest.skip("node, or the frontend's node_modules/exceljs, is not available")
    rows = [
        invoice(7, no_sp2k="SP2K-BATAM-07", tgl_bayar=None),  # an empty cell mid-row
        invoice(8, description="=1+1"),
    ]
    problems = [RowError(7, "no_sp2k", "proyek dengan No SP2K 'SP2K-BATAM-07' tidak ditemukan")]
    path = tmp_path / "out.xlsx"
    path.write_bytes(write_template(INVOICES, rows, problems, REFERENCES).data)

    done = subprocess.run(
        [node, "-e", EXCELJS_READ, str(exceljs), str(path)],
        capture_output=True,
        text=True,
        timeout=60,
        check=False,
    )

    assert done.returncode == 0, done.stderr
    read = json.loads(done.stdout)
    assert read["sheets"] == [DATA_SHEET, "Petunjuk", "Referensi", PROBLEM_SHEET]
    assert read["rows"][0] == list(INVOICES.keys)
    for values, row in zip(read["rows"][1:], rows, strict=True):
        assert values == [row.values[key] or "" for key in INVOICES.keys][: len(values)]
