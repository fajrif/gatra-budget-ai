"""Read an uploaded .xlsx, .xls or .csv into sheets of plain Python values.

Rows and columns keep their place in the file: rows[0][0] is cell A1, so row i is Excel row
i + 1. Empty cells are None, text is stripped, and whole numbers are int (Excel stores every
number as a float). Nothing is interpreted yet: "15/01/2026" stays text.
"""

import codecs
import csv
import io
from dataclasses import dataclass
from datetime import date, datetime, time, timedelta

from python_calamine import CalamineError, CalamineWorkbook, SheetTypeEnum, SheetVisibleEnum

type Cell = str | int | float | bool | date | datetime | time | timedelta | None
type Merge = tuple[tuple[int, int], tuple[int, int]]  # (first row, col), (last row, col); 0-based

CSV_SHEET = "CSV"  # the one sheet of a .csv file
CSV_DELIMITERS = ",;\t|"  # Excel in an Indonesian locale writes ";"


class UnreadableFile(Exception):
    """The file cannot be read; the message says why, in words for the user."""


@dataclass(frozen=True)
class Sheet:
    name: str
    hidden: bool
    rows: list[list[Cell]]  # no empty rows at the end; rows may differ in length
    merged: list[Merge]

    def cell(self, row: int, col: int) -> Cell:
        line = self.rows[row] if row < len(self.rows) else []
        return line[col] if col < len(line) else None


def read_workbook(data: bytes, extension: str) -> list[Sheet]:
    if extension == "csv":
        return [Sheet(CSV_SHEET, False, _trim([list(map(_clean, row)) for row in _csv(data)]), [])]
    try:
        book = CalamineWorkbook.from_filelike(io.BytesIO(data))
        sheets = []
        for meta in book.sheets_metadata:
            if meta.typ != SheetTypeEnum.WorkSheet:  # chart and macro sheets hold no cells
                continue
            sheet = book.get_sheet_by_name(meta.name)
            rows = [list(map(_clean, row)) for row in sheet.to_python(skip_empty_area=False)]
            hidden = meta.visible != SheetVisibleEnum.Visible
            sheets.append(Sheet(meta.name, hidden, _trim(rows), sheet.merged_cell_ranges or []))
    except (CalamineError, OSError, ValueError):
        raise UnreadableFile("File Excel ini rusak atau tidak bisa dibaca.") from None
    return sheets


def _csv(data: bytes) -> list[list[str]]:
    text = _decode(data)
    try:
        dialect = csv.Sniffer().sniff(text[:65536], delimiters=CSV_DELIMITERS)
        delimiter = dialect.delimiter
    except csv.Error:  # one column, or nothing to tell from
        delimiter = ","
    try:
        return list(csv.reader(io.StringIO(text, newline=""), delimiter=delimiter))
    except csv.Error:
        raise UnreadableFile("File CSV ini tidak bisa dibaca.") from None


def _decode(data: bytes) -> str:
    """UTF-8 (with or without BOM), else the Windows code page Excel uses for "CSV"."""
    if data.startswith(codecs.BOM_UTF8):
        data = data[len(codecs.BOM_UTF8) :]
    for encoding in ("utf-8", "cp1252"):
        try:
            return data.decode(encoding)
        except UnicodeDecodeError:
            continue
    return data.decode("latin-1")  # never fails


def _clean(value: Cell) -> Cell:
    if isinstance(value, str):
        return value.strip() or None
    if isinstance(value, float) and value.is_integer() and abs(value) < 2**53:
        return int(value)
    if isinstance(value, datetime) and value.time() == time(0):
        return value.date()  # a date typed into a date-time cell
    return value


def _trim(rows: list[list[Cell]]) -> list[list[Cell]]:
    """Without the empty rows at the end, and each row without its empty cells at the end."""
    trimmed = []
    for row in rows:
        end = len(row)
        while end and row[end - 1] is None:
            end -= 1
        trimmed.append(row[:end])
    while trimmed and not trimmed[-1]:
        trimmed.pop()
    return trimmed
