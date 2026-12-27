"""Describe a sheet for the model: where its header is, what each column holds, how many rows.

Free-form files often start with a title ("REKAP INVOICE 2026"), sometimes have a header over
two rows (a merged "Periode" over "Mulai" and "Selesai"), and end with a total row. The guess
here is a starting point: the model can read the rows itself (read_rows) and name another
header row. Row numbers and column letters are Excel's, as the user sees them.
"""

import math
import re
from collections import Counter
from datetime import date, datetime, time, timedelta
from typing import Any

from app.excel.blocks import Pattern, detect, repeating
from app.excel.reader import Cell, Sheet

HEADER_SCAN = 30  # the header is looked for in the first rows only
WIDTH_SCAN = 200  # rows that tell how wide the table is
MAX_COLUMNS = 60
SAMPLES = 5
SAMPLE_LENGTH = 60  # characters of a sample value
TITLE_LINES = 5

_MONTH = r"(jan|feb|mar|apr|mei|may|jun|jul|agu|agt|aug|sep|okt|oct|nov|des|dec)[a-z]*\.?"
_DATE_TEXT = re.compile(
    rf"^(\d{{4}}-\d{{1,2}}-\d{{1,2}}|\d{{1,2}}[/.-]\d{{1,2}}[/.-]\d{{2,4}}"
    rf"|\d{{1,2}}[\s-]+{_MONTH}[\s-]+\d{{2,4}})$",
    re.IGNORECASE,
)
_MONTH_TEXT = re.compile(rf"^(\d{{4}}-\d{{1,2}}|{_MONTH}[\s-]+\d{{2,4}})$", re.IGNORECASE)
_NUMBER_TEXT = re.compile(r"^(rp\.?\s*)?[-(]?\d[\d.,\s]*\)?$", re.IGNORECASE)
_TOTAL_TEXT = re.compile(r"^((grand|sub)\s*)?total\b|^jumlah\b", re.IGNORECASE)


def column_letter(index: int) -> str:
    """0 is A, 25 is Z, 26 is AA."""
    letters = ""
    index += 1
    while index:
        index, rest = divmod(index - 1, 26)
        letters = chr(ord("A") + rest) + letters
    return letters


def column_index(letter: str) -> int:
    """A is 0, Z is 25, AA is 26: the inverse of column_letter."""
    index = 0
    for char in letter:
        index = index * 26 + ord(char) - ord("A") + 1
    return index - 1


def cell_json(value: Cell, max_length: int) -> Any:
    """A cell as JSON: dates as ISO text, long text cut off."""
    match value:
        case None | bool() | int():
            return value
        case float():
            return value if math.isfinite(value) else str(value)
        case datetime():
            return value.isoformat(sep=" ", timespec="seconds" if value.second else "minutes")
        case date():
            return value.isoformat()
        case time():
            return value.isoformat(timespec="seconds" if value.second else "minutes")
        case timedelta():
            return str(value)
        case str():
            return value if len(value) <= max_length else value[: max_length - 1] + "…"


def kind_of(value: Cell) -> str:
    """What a value looks like: angka, tanggal, bulan, waktu, boolean or teks. Text that looks
    like an amount or a date counts as one (a CSV has nothing but text)."""
    match value:
        case bool():
            return "boolean"
        case int() | float():
            return "angka"
        case date():  # datetime too
            return "tanggal"
        case time() | timedelta():
            return "waktu"
        case str() if _DATE_TEXT.match(value):
            return "tanggal"
        case str() if _MONTH_TEXT.match(value):
            return "bulan"
        case str() if _NUMBER_TEXT.match(value):
            return "angka"
        case _:
            return "teks"


def _is_label(value: Cell) -> bool:
    return isinstance(value, str) and kind_of(value) in ("teks", "bulan")


def _filled(row: list[Cell]) -> list[Cell]:
    return [value for value in row if value is not None]


def find_header(sheet: Sheet) -> int | None:
    """The first row (0-based) of labels as wide as the table: at least two, mostly text,
    covering most of the widest row. A title or a "Klien: ..." line above it is too narrow.
    When its names repeat under the titles of the row above (a wide sheet), that row is the
    header and this one its second row."""
    width = max((len(_filled(row)) for row in sheet.rows[:WIDTH_SCAN]), default=0)
    for index, row in enumerate(sheet.rows[:HEADER_SCAN]):
        filled = _filled(row)
        labels = sum(map(_is_label, filled))
        if labels >= 2 and labels >= 0.6 * width and labels >= 0.8 * len(filled):
            if index > 0 and repeating(sheet.rows[index - 1], row) is not None:
                return index - 1
            return index
    return None


def _merge_at(sheet: Sheet, row: int, col: int) -> tuple[int, int, int, int] | None:
    for (top, left), (bottom, right) in sheet.merged:
        if top <= row <= bottom and left <= col <= right:
            return top, left, bottom, right
    return None


def _sub_header(sheet: Sheet, header: int) -> bool:
    """Whether the row under the header is a second header row: only labels, each under a
    header cell merged across columns (a "Periode" over "Mulai" and "Selesai") or under an
    empty header cell; or the same labels repeated under each title, merged or not."""
    below = sheet.rows[header + 1] if header + 1 < len(sheet.rows) else []
    filled = [(col, v) for col, v in enumerate(below) if v is not None]
    if not filled or not all(_is_label(v) for _, v in filled):
        return False
    if repeating(sheet.rows[header], below) is not None:
        return True
    spans = False
    for col, _ in filled:
        merge = _merge_at(sheet, header, col)
        if merge is not None and merge[3] > merge[1]:
            spans = True
        elif sheet.cell(header, col) is not None:
            return False
    return spans


def first_data_row(sheet: Sheet, header: int) -> int:
    """The first row (0-based) under the header: one further down when it has a second row."""
    return header + (2 if _sub_header(sheet, header) else 1)


def column_names(sheet: Sheet, header: int, sub_header: bool) -> dict[int, str]:
    """Each column's name. A cell merged across columns names all of them; with a second
    header row the two are joined: "Periode / Mulai"."""
    names: dict[int, str] = {}
    rows = sheet.rows[header : header + (2 if sub_header else 1)]
    merged = [right + 1 for (top, _), (bottom, right) in sheet.merged if top <= header <= bottom]
    width = max([len(row) for row in rows] + merged)
    blocks = detect(sheet, header, True) if sub_header else None
    for col in range(width):
        top = sheet.cell(header, col)
        merge = _merge_at(sheet, header, col)
        if top is None and merge is not None:
            top = sheet.cell(merge[0], merge[1])
        if top is None and blocks is not None and blocks.start <= col <= blocks.end:
            top = blocks.titles[(col - blocks.start) // blocks.width]  # a title not merged
        below = sheet.cell(header + 1, col) if sub_header else None
        parts = [str(cell_json(v, 200)) for v in (top, below) if v is not None]
        if parts:
            names[col] = " / ".join(dict.fromkeys(parts))  # a vertical merge: once
    return names


def _column_type(values: list[Cell]) -> str:
    kinds = Counter(map(kind_of, values))
    if not kinds:
        return "kosong"
    kind, count = kinds.most_common(1)[0]
    if count >= 0.8 * len(values):
        return kind
    return "campuran: " + ", ".join(f"{k} {n}" for k, n in kinds.most_common())


def is_total_row(row: list[Cell]) -> bool:
    """A row whose first value reads "Total", "Grand total", "Subtotal" or "Jumlah"."""
    filled = _filled(row)
    return bool(filled) and isinstance(filled[0], str) and bool(_TOTAL_TEXT.match(filled[0]))


def _describe_blocks(blocks: Pattern, header: int) -> dict[str, Any]:
    last = blocks.start + blocks.width * (len(blocks.titles) - 1)
    return {
        "kolom_pertama": column_letter(blocks.start),
        "lebar": blocks.width,
        "jumlah": len(blocks.titles),
        "baris_judul": header + 1,
        # Where each block starts, to map only some of them.
        "judul": {
            column_letter(blocks.start + i * blocks.width): cell_json(title, SAMPLE_LENGTH)
            for i, title in enumerate(blocks.titles)
        },
        "blok_terakhir_mulai": column_letter(last),
        "catatan": "kolom di bawah hanya blok pertama, dengan isi semua blok",
    }


def describe(sheet: Sheet, header_row: int | None = None) -> dict[str, Any]:
    """The sheet as the model reads it. header_row (an Excel row number) overrides the guess."""
    result: dict[str, Any] = {"sheet": sheet.name}
    if sheet.hidden:
        result["tersembunyi"] = True
    if not sheet.rows:
        return result | {"kosong": True}

    header = header_row - 1 if header_row is not None else find_header(sheet)
    sub_header = header is not None and _sub_header(sheet, header)
    names = column_names(sheet, header, sub_header) if header is not None else {}
    first_data = 0 if header is None else first_data_row(sheet, header)

    if header is not None:
        titles = [
            " | ".join(str(cell_json(v, 120)) for v in _filled(row))
            for row in sheet.rows[:header]
            if _filled(row)
        ]
        if titles:
            result["judul"] = titles[:TITLE_LINES]
        result["baris_header"] = header + 1
        if sub_header:
            result["baris_header_kedua"] = header + 2

    data = [(i, row) for i, row in enumerate(sheet.rows[first_data:], first_data) if _filled(row)]
    totals = [i for i, row in data if is_total_row(row)]
    values = [row for i, row in data if i not in totals]
    result["baris_data"] = {"jumlah": len(data) - len(totals)}  # not counting total rows
    if data:
        result["baris_data"] |= {"dari": data[0][0] + 1, "sampai": data[-1][0] + 1}
    if totals:
        result["baris_total"] = [i + 1 for i in totals[:10]]
        if after := sum(1 for i, _ in data if i > totals[0] and i not in totals):
            result["baris_setelah_total"] = after

    blocks = detect(sheet, header, sub_header) if header is not None else None
    if header is not None and blocks is not None:
        result["blok_berulang"] = _describe_blocks(blocks, header)
    width = max([len(row) for _, row in data] + [max(names, default=-1) + 1])
    columns = []
    for col in range(width):
        read = [col]
        name = names.get(col)
        if blocks is not None and blocks.start <= col <= blocks.end:
            if col >= blocks.start + blocks.width:
                continue  # as in the first block, which stands for all of them
            read = list(range(col, blocks.end + 1, blocks.width))
            if sub_header and header is not None:
                below = sheet.cell(header + 1, col)
                name = None if below is None else str(cell_json(below, 200))
        cells = [row[c] for c in read for row in values if c < len(row) and row[c] is not None]
        if name is None and not cells:
            continue
        samples = list(dict.fromkeys(cell_json(v, SAMPLE_LENGTH) for v in cells))[:SAMPLES]
        columns.append(
            {
                "kolom": column_letter(col),
                "nama": name,
                "tipe": _column_type(cells),
                "terisi": len(cells),
                "contoh": samples,
            }
        )
    result["kolom"] = columns[:MAX_COLUMNS]
    if len(columns) > MAX_COLUMNS:
        result["kolom_lain"] = len(columns) - MAX_COLUMNS
    return result
