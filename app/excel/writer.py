"""Write converted rows as an import template file.

The layout is the template the Import Excel dialog offers (downloadImportTemplate in
gatra-budget-frontend/src/utils/excelImport.ts): sheet Data with the keys in row 1 and a record
per row from row 2, sheet Petunjuk with the columns and the rules, sheet Referensi with the
master data names. parseImportFile reads it back as the backend expects, so the file can also
be imported through that dialog.

Dates are written as dates and amounts as numbers, so the file works in Excel like a filled-in
template; billing periods stay text. A cell that still has a problem is shaded, and a sheet
Masalah lists the problems; parseImportFile reads only the Data sheet.

No cell comments: ExcelJS, which the dialog reads files with, fails on the comments openpyxl
writes (it only finds them at xl/comments1.xml). The template's notes on the header cells are
written as input messages instead, shown when the cell is selected.
"""

import re
from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from datetime import date
from decimal import Decimal, InvalidOperation
from io import BytesIO
from typing import NamedTuple

from openpyxl import Workbook
from openpyxl.cell.cell import ILLEGAL_CHARACTERS_RE, Cell
from openpyxl.styles import Font, PatternFill
from openpyxl.utils import get_column_letter
from openpyxl.worksheet.datavalidation import DataValidation
from openpyxl.worksheet.worksheet import Worksheet

from app.excel.references import Entry, References
from app.excel.templates import DATA_SHEET, MAX_ROWS, Field, ImportKind, Reference, Template
from app.excel.validate import Row, RowError

XLSX_MIME = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"
GUIDE_SHEET = "Petunjuk"
REFERENCE_SHEET = "Referensi"
PROBLEM_SHEET = "Masalah"
DATE_FORMAT = "yyyy-mm-dd"
TEXT_FORMAT = "@"  # "2026-03" stays text; Excel would otherwise turn it into a date

HEADER_FILL = PatternFill("solid", fgColor="FFE0E0E0")
REQUIRED = "FFB00020"
PROBLEM_FILL = PatternFill("solid", fgColor="FFFFF2CC")

GUIDE_HEADER = ("Kolom (judul di sheet Data)", "Wajib?", "Keterangan", "Contoh")
GUIDE_WIDTHS = (24, 12, 60, 24)
GENERAL_RULES = (
    "Isi data mulai baris 2 di sheet Data; jangan ubah judul kolom di baris 1.",
    f"Maksimal {MAX_ROWS} baris per import.",
    "Seluruh baris divalidasi lebih dulu. Bila ada yang salah, tidak ada data yang disimpan: "
    "perbaiki file lalu import lagi.",
)
PROBLEM_RULE = (
    f"Sel berwarna kuning masih bermasalah; rinciannya ada di sheet {PROBLEM_SHEET}. "
    "Perbaiki dulu sebelum diimport."
)
PROBLEM_HEADER = ("Baris", "Baris di file asal", "Kolom", "Masalah")
PROBLEM_WIDTHS = (8, 18, 22, 100)
PROMPT = 255  # characters Excel allows in an input message
DROPDOWN_ERROR_TITLE = "Nilai tidak dikenal"
DROPDOWN_ERROR = "Pilih salah satu nilai dari daftar."
REFERENCE_WIDTH = 40
PROJECTS = "No SP2K (proyek yang sudah ada)"


@dataclass(frozen=True)
class ReferenceList:
    """A column of the Referensi sheet."""

    heading: str
    reference: Reference
    dropdown: bool = False  # the Data column of the same name offers this list


# As loadReferences in excelImport.ts lists them, in this order.
REFERENCE_LISTS: dict[ImportKind, tuple[ReferenceList, ...]] = {
    "projects": (
        ReferenceList("Klien", "client", dropdown=True),
        ReferenceList("Jenis Kontrak", "contract_type", dropdown=True),
        ReferenceList("Group Proyek", "project_group", dropdown=True),
    ),
    "transactions": (
        ReferenceList("Jenis Biaya", "cost_type", dropdown=True),
        ReferenceList(PROJECTS, "project"),
    ),
    "cost_operations": (ReferenceList("Jenis Beban Operasional", "operational_cost_type"),),
    "invoices": (ReferenceList(PROJECTS, "project"),),
}

type CellValue = str | int | float | date | None
type Listed = tuple[int, int | str, str, str]  # row in Data, in the source, column, message


class Written(NamedTuple):
    data: bytes
    sheet_count: int


def write_template(
    template: Template,
    rows: Sequence[Row],
    problems: Iterable[RowError],
    references: References,
) -> Written:
    """The rows (values as validate() returns them) as an .xlsx import template. `problems`
    are keyed by the rows' own numbers; a problem of no single column marks the first cell."""
    if len(rows) > MAX_ROWS:
        raise ValueError(f"at most {MAX_ROWS} rows per file, got {len(rows)}")
    workbook = Workbook()
    data = workbook.active
    assert data is not None  # a new workbook always has one sheet
    data.title = DATA_SHEET
    guide = workbook.create_sheet(GUIDE_SHEET)
    reference = workbook.create_sheet(REFERENCE_SHEET)

    _header(data, template)
    notes = _notes(template, rows, problems)
    listed: list[Listed] = []
    for index, row in enumerate(rows, start=2):
        for column, field in enumerate(template.fields, start=1):
            cell = _put(data, index, column, cell_value(field, row.values.get(field.key)))
            if field.type == "date" and isinstance(cell.value, date):
                cell.number_format = DATE_FORMAT
            elif field.key == "periode_tagihan":
                cell.number_format = TEXT_FORMAT
            for message in notes.get((row.number, field.key), []):
                cell.fill = PROBLEM_FILL
                listed.append((index, row.origin or row.number, field.key, message))

    lists = _references(reference, template, references)
    _dropdowns(data, template, lists)
    _guide(guide, template, has_problems=bool(listed))
    if listed:
        _problems(workbook.create_sheet(PROBLEM_SHEET), listed)

    buffer = BytesIO()
    workbook.save(buffer)
    return Written(buffer.getvalue(), len(workbook.sheetnames))


def cell_value(field: Field, text: str | None) -> CellValue:
    """What to write for a value: a date or a number where the column holds one, as long as
    reading it back gives the same value; the text otherwise."""
    if text is None or text == "":
        return None
    if field.type == "date":
        try:
            return date.fromisoformat(text)
        except ValueError:
            return text
    if field.type in ("number", "integer"):
        try:
            number = Decimal(text)
        except InvalidOperation:
            return text
        if not number.is_finite():
            return text
        if number == number.to_integral_value():
            return int(number)
        written = float(number)
        return written if Decimal(repr(written)) == number else text
    return text


def _header(sheet: Worksheet, template: Template) -> None:
    """Row 1: the keys (the field names the server reports errors against), a note on each."""
    for column, field in enumerate(template.fields, start=1):
        cell = sheet.cell(1, column, field.key)
        cell.font = Font(bold=True, color=REQUIRED) if field.required else Font(bold=True)
        cell.fill = HEADER_FILL
        note = DataValidation(
            showInputMessage=True,
            showErrorMessage=False,
            promptTitle="Wajib" if field.required else "Opsional",
            prompt=field.note[:PROMPT],
        )
        note.add(cell.coordinate)
        sheet.add_data_validation(note)
        dimension = sheet.column_dimensions[get_column_letter(column)]
        dimension.width = field.width
        if field.type == "date":
            dimension.number_format = DATE_FORMAT
        elif field.key == "periode_tagihan":
            dimension.number_format = TEXT_FORMAT
    sheet.freeze_panes = "A2"


def _notes(
    template: Template, rows: Sequence[Row], problems: Iterable[RowError]
) -> dict[tuple[int, str], list[str]]:
    numbers = {row.number for row in rows}
    first = template.fields[0].key
    notes: dict[tuple[int, str], list[str]] = {}
    for problem in problems:
        if problem.row not in numbers:
            continue
        key = problem.field if problem.field in template.keys else first
        messages = notes.setdefault((problem.row, key), [])
        if problem.message not in messages:
            messages.append(problem.message)
    return notes


def _references(
    sheet: Worksheet, template: Template, references: References
) -> dict[ReferenceList, int]:
    """The Referensi sheet; how many names each list has."""
    counts: dict[ReferenceList, int] = {}
    for column, item in enumerate(REFERENCE_LISTS[template.kind], start=1):
        sheet.cell(1, column, item.heading).font = Font(bold=True)
        entries = references.entries(item.reference)
        for index, entry in enumerate(entries, start=2):
            _put(sheet, index, column, _listed(item.reference, entry))
        sheet.column_dimensions[get_column_letter(column)].width = REFERENCE_WIDTH
        counts[item] = len(entries)
    return counts


def _listed(reference: Reference, entry: Entry) -> str:
    return f"{entry.name} — {entry.label}" if reference == "project" else entry.name


def _dropdowns(sheet: Worksheet, template: Template, lists: dict[ReferenceList, int]) -> None:
    """Fixed values and master data names offered as a list in rows 2 to 1001."""
    formulas: dict[str, str] = {
        field.key: '"' + ",".join(field.choices) + '"' for field in template.fields if field.choices
    }
    for column, (item, count) in enumerate(lists.items(), start=1):
        if item.dropdown and count:
            letter = get_column_letter(column)
            formulas[item.reference] = f"{REFERENCE_SHEET}!${letter}$2:${letter}${count + 1}"
    for key, formula in formulas.items():
        if key not in template.keys:
            continue
        letter = get_column_letter(template.keys.index(key) + 1)
        validation = DataValidation(
            type="list",
            formula1=formula,
            allow_blank=True,
            showErrorMessage=True,
            errorTitle=DROPDOWN_ERROR_TITLE,
            error=DROPDOWN_ERROR,
        )
        validation.add(f"{letter}2:{letter}{MAX_ROWS + 1}")
        sheet.add_data_validation(validation)


def _guide(sheet: Worksheet, template: Template, has_problems: bool) -> None:
    for column, width in enumerate(GUIDE_WIDTHS, start=1):
        sheet.column_dimensions[get_column_letter(column)].width = width
    sheet.append(GUIDE_HEADER)
    _bold(sheet, sheet.max_row)
    for field in template.fields:
        sheet.append([field.key, "Ya" if field.required else "Tidak", field.note, field.example])
    sheet.append([])
    sheet.append(["Aturan"])
    _bold(sheet, sheet.max_row)
    rules = [*GENERAL_RULES, *template.rules, *([PROBLEM_RULE] if has_problems else [])]
    for rule in rules:
        sheet.append([f"• {rule}"])


def _problems(sheet: Worksheet, listed: list[Listed]) -> None:
    """One line per problem: the row in the Data sheet, the row in the source file (as the
    chat names it), the column and the message."""
    for column, width in enumerate(PROBLEM_WIDTHS, start=1):
        sheet.column_dimensions[get_column_letter(column)].width = width
    sheet.append(PROBLEM_HEADER)
    _bold(sheet, 1)
    for index, (row, source, key, message) in enumerate(listed, start=2):
        _put(sheet, index, 1, row)
        _put(sheet, index, 2, source)
        _put(sheet, index, 3, key)
        _put(sheet, index, 4, message)
    sheet.freeze_panes = "A2"


def _bold(sheet: Worksheet, row: int) -> None:
    for cell in sheet[row]:
        cell.font = Font(bold=True)


_FORMULA = re.compile(r"^\s*=")


def _put(sheet: Worksheet, row: int, column: int, value: CellValue) -> Cell:
    """Write a value as a value: text that starts with '=' is not a formula, and characters
    an xlsx file cannot hold are left out."""
    cell = sheet.cell(row, column)
    assert isinstance(cell, Cell)  # nothing is merged in a file written here
    if isinstance(value, str):
        value = ILLEGAL_CHARACTERS_RE.sub("", value)
        cell.value = value
        if _FORMULA.match(value):
            cell.data_type = "s"
        return cell
    cell.value = value
    return cell
