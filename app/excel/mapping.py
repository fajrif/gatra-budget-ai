"""Carry out a mapping: the rows of a user's sheet as rows of an import template.

The model plans the mapping from a sample of the file (inspect_file, read_rows); this code
applies it to every row, so the rows themselves never pass through the model. Each template
column comes from one column of the file, from several joined ("Tagihan {C} {D}"), or from one
value for every row. A value_map turns the file's own words into the template's ("Lunas" is
Kliring, or a name the user confirmed). normalize.py then reads each value as the backend wants
it; a value it cannot read becomes a problem of that cell, never a guess.

Rows that are not data are left out and reported: total rows, the header repeated (a list
printed over several pages), rows the mapping names, and rows with nothing in the mapped
columns. Empty rows are left out without a word, as read_rows does.

A cell merged down over several rows, or a column filled only on the first row of a group
(fill_down), gives its value to every row below it.
"""

import re
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Self

from pydantic import BaseModel, Field, field_validator, model_validator

from app.excel.inspect import (
    column_index,
    column_letter,
    column_names,
    first_data_row,
    is_total_row,
)
from app.excel.normalize import BadValue, DateOrder, DecimalMark, normalize, to_text
from app.excel.reader import Cell, Sheet
from app.excel.templates import Field as TemplateField
from app.excel.templates import Template
from app.excel.validate import Row, RowError, Values

_LETTERS = re.compile(r"^[A-Z]{1,3}$")
_PLACEHOLDER = re.compile(r"\{([A-Za-z]{1,3})\}")
_EXAMPLE = 40  # characters of a source value shown as an example


class MappingError(ValueError):
    """The mapping cannot be applied to this template or sheet; the message says why."""


def _letter(value: str) -> str:
    letter = value.strip().upper()
    if not _LETTERS.match(letter):
        raise ValueError(f"{value!r} bukan huruf kolom seperti C atau AB")
    return letter


class FieldRule(BaseModel):
    key: str = Field(description="Kolom template, mis. no_invoice.")
    column: str | None = Field(default=None, description="Huruf kolom di file, mis. C.")
    format: str | None = Field(
        default=None,
        description="Teks dari beberapa kolom, huruf kolom dalam kurung kurawal, mis. "
        "'Tagihan {B} periode {D}'. Hanya untuk kolom template teks.",
    )
    constant: str | None = Field(
        default=None, description="Nilai yang sama untuk semua baris, mis. Kontrak."
    )
    value_map: dict[str, str] = Field(
        default_factory=dict,
        description='Nilai di file -> nilai template, mis. {"Lunas": "Kliring"}, atau nama '
        "yang sudah dikonfirmasi user. Huruf besar/kecil diabaikan; nilai lain dibaca apa adanya.",
    )

    @field_validator("column")
    @classmethod
    def _column_letter(cls, value: str | None) -> str | None:
        return None if value is None else _letter(value)

    @model_validator(mode="after")
    def _one_source(self) -> Self:
        if [self.column, self.format, self.constant].count(None) != 2:
            raise ValueError(f"{self.key}: isi tepat satu dari column, format atau constant")
        return self

    def letters(self) -> list[str]:
        """The file columns this field reads."""
        if self.column:
            return [self.column]
        if self.format:
            return [letter.upper() for letter in _PLACEHOLDER.findall(self.format)]
        return []


class Mapping(BaseModel):
    """How one sheet becomes one template. Stored with the import job (and, later, as a saved
    format), so it holds column letters and rules only, never cell values beyond value_map."""

    sheet: str = Field(description="Nama sheet seperti di inspect_file.")
    header_row: int = Field(ge=1, description="Baris header seperti di inspect_file.")
    first_row: int | None = Field(
        default=None,
        ge=1,
        description="Baris data pertama. Kosong: tepat di bawah header (dua baris header "
        "dihitung).",
    )
    last_row: int | None = Field(default=None, ge=1, description="Baris data terakhir.")
    skip_rows: list[int] = Field(
        default_factory=list,
        description="Baris yang bukan data, mis. subjudul kelompok. Baris kosong, baris total "
        "dan header yang berulang sudah dilewati otomatis.",
    )
    fill_down: list[str] = Field(
        default_factory=list,
        description="Huruf kolom yang hanya diisi di baris pertama kelompoknya: sel kosong di "
        "bawahnya memakai nilai terakhir di atasnya.",
    )
    fields: list[FieldRule] = Field(min_length=1)
    date_order: DateOrder = Field(
        default="dmy",
        description="Urutan tanggal angka seperti 01/02/2026: dmy (hari dulu, umum di "
        "Indonesia), mdy atau ymd.",
    )
    decimal: DecimalMark | None = Field(
        default=None,
        description="Tanda desimal angka berupa teks bila tidak jelas dari contohnya: ',' "
        "(1.500,50) atau '.' (1,500.50). Kosong: ditebak per nilai.",
    )
    year: int | None = Field(
        default=None,
        ge=2000,
        le=2100,
        description="Tahun untuk periode yang ditulis tanpa tahun, mis. 'Januari'.",
    )

    @field_validator("fill_down")
    @classmethod
    def _fill_letters(cls, value: list[str]) -> list[str]:
        return [_letter(letter) for letter in value]


@dataclass(frozen=True)
class Skipped:
    row: int
    reason: str


@dataclass(frozen=True)
class Mapped:
    rows: list[Row]
    errors: list[RowError]  # cells that could not be read
    skipped: list[Skipped]
    names: dict[str, str]  # column letter -> header name, to show where a field comes from
    # The first value per field whose text changed, as written and as imported.
    examples: dict[str, tuple[str, str]] = field(default_factory=dict)


def check(template: Template, mapping: Mapping) -> None:
    """Problems of the mapping itself, before any row is read."""
    keys = [rule.key for rule in mapping.fields]
    unknown = [key for key in keys if key not in template.keys]
    if unknown:
        raise MappingError(
            f"Kolom template {template.kind} tidak punya {', '.join(unknown)}. "
            f"Kolomnya: {', '.join(template.keys)}"
        )
    twice = sorted({key for key in keys if keys.count(key) > 1})
    if twice:
        raise MappingError(f"Kolom template dipetakan lebih dari sekali: {', '.join(twice)}")
    missing = [f.key for f in template.fields if f.required and f.key not in keys]
    if missing:
        raise MappingError(
            f"Kolom wajib belum dipetakan: {', '.join(missing)}. Ambil dari kolom file, pakai "
            "constant, atau tanyakan nilainya ke user."
        )
    if mapping.last_row and mapping.first_row and mapping.last_row < mapping.first_row:
        raise MappingError("last_row tidak boleh sebelum first_row")
    for rule in mapping.fields:
        target = template.field(rule.key)
        if rule.format is not None:
            if target.type != "text":
                raise MappingError(
                    f"format hanya untuk kolom teks; {rule.key} bertipe {target.type}"
                )
            if not rule.letters():
                raise MappingError(f"format {rule.key} tidak memakai kolom file; pakai constant")
        for value in ([rule.constant] if rule.constant else []) + list(rule.value_map.values()):
            try:
                read(target, value, None, mapping)
            except BadValue as exc:
                raise MappingError(f"{rule.key}: {exc}") from None


def apply(sheet: Sheet, template: Template, mapping: Mapping) -> Mapped:
    """Every data row of the sheet as a row of the template (keys of fields not mapped are
    None). Call check() first."""
    header = mapping.header_row - 1
    if header >= len(sheet.rows) or all(value is None for value in sheet.rows[header]):
        raise MappingError(f"Baris {mapping.header_row} di sheet {sheet.name} kosong")
    below = first_data_row(sheet, header)
    first = mapping.first_row - 1 if mapping.first_row else below
    last = min(mapping.last_row or len(sheet.rows), len(sheet.rows))  # exclusive, 0-based
    names = {
        column_letter(col): name
        for col, name in column_names(sheet, header, below == header + 2).items()
    }

    reading = {column_index(letter) for rule in mapping.fields for letter in rule.letters()}
    for col in sorted(reading):
        in_data = any(sheet.cell(index, col) is not None for index in range(first, last))
        if column_letter(col) not in names and not in_data:
            raise MappingError(f"Kolom {column_letter(col)} kosong di sheet {sheet.name}")

    merged = _merged_down(sheet, first)
    fill = {column_index(letter) for letter in mapping.fill_down}
    carried: dict[int, Cell] = {}
    skip = set(mapping.skip_rows)
    rows: list[Row] = []
    errors: list[RowError] = []
    skipped: list[Skipped] = []
    examples: dict[str, tuple[str, str]] = {}
    for index in range(first, last):
        line = sheet.rows[index]
        number = index + 1
        if all(value is None for value in line):
            continue
        reason = _not_data(line, number, sheet.rows[header], skip, reading)
        if reason:
            skipped.append(Skipped(number, reason))
            continue

        cells = {col: _cell(sheet, merged, index, col) for col in reading | fill}
        for col in fill:
            if cells[col] is None:
                cells[col] = carried.get(col)
            else:
                carried[col] = cells[col]

        values: Values = dict.fromkeys(template.keys)
        for rule in mapping.fields:
            raw = _raw(rule, cells)
            try:
                values[rule.key] = value = read(template.field(rule.key), raw, rule, mapping)
            except BadValue as exc:
                errors.append(RowError(number, rule.key, str(exc)))
                continue
            shown = to_text(raw)
            if rule.key in examples or rule.value_map or rule.constant is not None:
                continue
            if shown is not None and value is not None and value != shown:
                examples[rule.key] = (_cut(shown), value)
        rows.append(Row(number, values))
    return Mapped(rows, errors, skipped, names, examples)


def read(target: TemplateField, raw: Cell, rule: FieldRule | None, mapping: Mapping) -> str | None:
    """One value as the backend wants it: through the rule's value_map, then normalize. Also
    used for a value the user corrects later (rule None: it is taken as written)."""
    if rule is not None and rule.value_map and raw is not None:
        mapped = _look_up(rule.value_map, raw)
        if mapped is not None:
            raw = mapped or None
    return normalize(
        target, raw, order=mapping.date_order, decimal=mapping.decimal, year=mapping.year
    )


def placeholders(text: str, name: Callable[[str], str]) -> str:
    """A format with each {C} replaced by {name of column C}, to show where it reads from."""
    return _PLACEHOLDER.sub(lambda m: "{" + name(m.group(1).upper()) + "}", text)


def _look_up(value_map: dict[str, str], raw: Cell) -> str | None:
    """The mapped value ("" maps to empty), or None when the value is not in the map."""
    text = to_text(raw)
    if text is None:
        return None
    if text in value_map:
        return value_map[text]
    folded = {_fold(key): value for key, value in value_map.items()}
    return folded.get(_fold(text))


def _fold(text: str) -> str:
    return " ".join(text.split()).casefold()


def _cell(sheet: Sheet, merged: dict[tuple[int, int], Cell], index: int, col: int) -> Cell:
    value = sheet.cell(index, col)
    return merged.get((index, col)) if value is None else value


def _raw(rule: FieldRule, cells: dict[int, Cell]) -> Cell:
    if rule.constant is not None:
        return rule.constant
    if rule.column is not None:
        return cells[column_index(rule.column)]
    assert rule.format is not None  # one of the three, checked by FieldRule
    parts = {letter: to_text(cells[column_index(letter)]) for letter in rule.letters()}
    if all(part is None for part in parts.values()):
        return None
    text = _PLACEHOLDER.sub(lambda m: parts[m.group(1).upper()] or "", rule.format)
    return " ".join(text.split())


def _not_data(
    line: list[Cell], number: int, header: list[Cell], skip: set[int], reading: set[int]
) -> str | None:
    if number in skip:
        return "dilewati sesuai mapping"
    if is_total_row(line):
        return "baris total"
    filled = [(col, value) for col, value in enumerate(line) if value is not None]
    if len(filled) >= 2 and all(
        col < len(header) and to_text(header[col]) == to_text(value) for col, value in filled
    ):
        return "header berulang"
    if reading and all(col >= len(line) or line[col] is None for col in reading):
        return "kolom yang dipetakan kosong"
    return None


def _merged_down(sheet: Sheet, first: int) -> dict[tuple[int, int], Cell]:
    """The value of a cell merged down over data rows, for each row under its first one."""
    values: dict[tuple[int, int], Cell] = {}
    for (top, left), (bottom, _) in sheet.merged:
        if top >= first and bottom > top:
            for index in range(top + 1, bottom + 1):
                values[index, left] = sheet.cell(top, left)
    return values


def _cut(text: str) -> str:
    return text if len(text) <= _EXAMPLE else text[: _EXAMPLE - 1] + "…"
