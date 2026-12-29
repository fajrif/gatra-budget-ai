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

A wide sheet (blocks: the same columns again for every month) gives one template row per
block that holds anything. A field may then come from the block's title, and any sheet may
have fields computed from other fields: a date some days before another, a status from whether
a date is filled, a running number. Those rows are numbered from 2 on, as in the file the card
offers for download, and keep where they came from (Row.origin).

A cell merged down over several rows, or a column filled only on the first row of a group
(fill_down), gives its value to every row below it.
"""

import calendar
import re
from collections.abc import Callable, Iterable, Iterator
from dataclasses import dataclass, field
from datetime import date, timedelta
from decimal import Decimal
from typing import Literal, Self

from pydantic import BaseModel, Field, field_validator, model_validator

from app.excel.blocks import Block, resolve, title_periods
from app.excel.inspect import (
    column_index,
    column_letter,
    column_names,
    first_data_row,
    is_total_row,
)
from app.excel.normalize import (
    MONTH_LABELS,
    BadValue,
    DateOrder,
    DecimalMark,
    normalize,
    to_text,
)
from app.excel.ppn import inclusive_ppn
from app.excel.reader import Cell, Sheet
from app.excel.templates import Field as TemplateField
from app.excel.templates import Template
from app.excel.validate import Row, RowError, Values

_LETTERS = re.compile(r"^[A-Z]{1,3}$")
_PLACEHOLDER = re.compile(r"\{([A-Za-z]{1,3})\}")
_TOKEN = re.compile(r"\{(periode|nama_bulan|urut)\}")
_UNKNOWN_TOKEN = re.compile(r"\{[A-Za-z_]{4,}\}")
_ANY_PLACE = re.compile(r"\{(periode|nama_bulan|urut|[A-Za-z]{1,3})\}")
RUNNING = "\x00"  # stands for {urut} until number(); no cell of a file holds it
RUNNING_DIGITS = 3
_EXAMPLE = 40  # characters of a source value shown as an example


type Existing = Literal["skip", "update", "new"]


class MappingError(ValueError):
    """The mapping cannot be applied to this template or sheet; the message says why."""


def _letter(value: str) -> str:
    letter = value.strip().upper()
    if not _LETTERS.match(letter):
        raise ValueError(f"{value!r} bukan huruf kolom seperti C atau AB")
    return letter


class DateFrom(BaseModel):
    """A date computed from another field of the same row."""

    field: str = Field(description="Kolom template sumber: tanggal, atau periode_tagihan.")
    months: int = Field(default=0, ge=-24, le=24, description="Geser bulan, mis. -1.")
    day: int | None = Field(
        default=None, ge=1, le=31, description="Tanggal dalam bulan itu, mis. 10."
    )
    days: int = Field(default=0, ge=-366, le=366, description="Geser hari, mis. -25.")


class IfFilled(BaseModel):
    """One of two values, by whether another field of the row holds anything."""

    field: str = Field(description="Kolom template yang dilihat, mis. tgl_bayar.")
    filled: str = Field(description="Nilai bila terisi, mis. Kliring.")
    empty: str = Field(description="Nilai bila kosong, mis. Submit.")


class Fallback(BaseModel):
    """Where a field comes from when its own source is empty."""

    column: str | None = None
    constant: str | None = None
    date_from: DateFrom | None = None

    @field_validator("column")
    @classmethod
    def _column_letter(cls, value: str | None) -> str | None:
        return None if value is None else _letter(value)

    @model_validator(mode="after")
    def _one_source(self) -> Self:
        if [self.column, self.constant, self.date_from].count(None) != 2:
            raise ValueError("fallback: isi tepat satu dari column, constant atau date_from")
        return self


class Blocks(BaseModel):
    """A group of columns that repeats to the right, one per month."""

    first: str = Field(
        description="kolom_pertama dari blok_berulang di inspect_file. Huruf kolom di fields "
        "selalu huruf di blok pertama ini, juga bila start diisi."
    )
    width: int = Field(ge=1, le=100, description="lebar dari blok_berulang.")
    start: str | None = Field(
        default=None,
        description="Huruf awal blok pertama yang diambil (kunci di judul). Kosong: dari first.",
    )
    last: str | None = Field(
        default=None,
        description="Huruf awal blok terakhir yang diambil (kunci di judul). Kosong: sampai habis.",
    )
    title_row: int | None = Field(
        default=None, ge=1, description="Baris judul blok. Kosong: sama dengan header_row."
    )

    once: bool = Field(
        default=False,
        description="true: tiap baris sheet menjadi satu baris template, hanya bila ada blok "
        "terpilih yang terisi. Untuk membuat proyek dari sheet tagihan: pilih blok satu tahun.",
    )

    @field_validator("first", "start", "last")
    @classmethod
    def _letters(cls, value: str | None) -> str | None:
        return None if value is None else _letter(value)

    @model_validator(mode="after")
    def _aligned(self) -> Self:
        first = column_index(self.first)
        begin = column_index(self.start) if self.start else first
        end = column_index(self.last) if self.last else begin
        for col in (begin, end):
            if col < first or (col - first) % self.width:
                raise ValueError(f"kolom {column_letter(col)} bukan awal blok")
        if end < begin:
            raise ValueError("last tidak boleh sebelum start")
        return self


class FieldRule(BaseModel):
    key: str = Field(description="Kolom template, mis. no_invoice.")
    column: str | None = Field(default=None, description="Huruf kolom di file, mis. C.")
    format: str | None = Field(
        default=None,
        description="Teks dari beberapa kolom, huruf kolom dalam kurung kurawal, mis. "
        "'Tagihan {B} periode {D}'. Hanya untuk kolom template teks. Juga bisa: {periode} "
        "(2026-01) dan {nama_bulan} (Januari 2026) dari periode_tagihan baris itu, dan {urut}, "
        "nomor urut 001, 002, ... yang melanjutkan nomor di sistem, mis. 'INV-{periode}-{urut}'.",
    )
    constant: str | None = Field(
        default=None, description="Nilai yang sama untuk semua baris, mis. Kontrak."
    )
    block_title: bool = Field(
        default=False, description="Ambil dari judul blok (mis. periode_tagihan). Perlu blocks."
    )
    date_from: DateFrom | None = Field(
        default=None, description="Tanggal yang dihitung dari kolom template lain."
    )
    if_filled: IfFilled | None = Field(
        default=None, description="Nilai tergantung kolom template lain terisi atau kosong."
    )
    fallback: Fallback | None = Field(
        default=None, description="Sumber pengganti bila sumber utama kosong di suatu baris."
    )
    contains: dict[str, str] = Field(
        default_factory=dict,
        description='Kata di dalam nilai -> nilai template, mis. {"EOS": "EOS", "SDM": "TAD"}; '
        "yang pertama cocok dipakai, tanpa kata yang cocok kosong (lalu fallback).",
    )
    only_if_short: bool = Field(
        default=False,
        description="Hanya untuk jenis_potongan: isi hanya di baris yang nilai_penerimaan-nya "
        "(ditambah PPN) lebih kecil dari nilai.",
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
        sources = [self.column, self.format, self.constant, self.date_from, self.if_filled]
        if sum(source is not None for source in sources) + self.block_title != 1:
            raise ValueError(
                f"{self.key}: isi tepat satu dari column, format, constant, block_title, "
                "date_from atau if_filled"
            )
        return self

    def letters(self) -> list[str]:
        """The file columns this field reads."""
        letters = [self.column] if self.column else []
        if self.format:
            letters = [letter.upper() for letter in _PLACEHOLDER.findall(self.format)]
        if self.fallback and self.fallback.column:
            letters.append(self.fallback.column)
        return letters

    def needs(self) -> set[str]:
        """The template fields this one is computed from."""
        found = {source.field for source in (self.date_from, self.if_filled) if source}
        if self.fallback and self.fallback.date_from:
            found.add(self.fallback.date_from.field)
        if self.format and {"periode", "nama_bulan"} & set(_TOKEN.findall(self.format)):
            found.add("periode_tagihan")
        if self.only_if_short:
            found |= {"nilai", "nilai_penerimaan"}
        return found

    @property
    def numbered(self) -> bool:
        """Whether its values carry a running number."""
        return self.format is not None and "urut" in _TOKEN.findall(self.format)

    @property
    def computed(self) -> bool:
        """Whether the file does not hold the value itself: it was worked out."""
        return bool(self.needs()) or self.numbered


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
    blocks: Blocks | None = Field(
        default=None,
        description="Untuk sheet melebar (blok_berulang di inspect_file): tiap blok yang terisi "
        "di suatu baris menjadi satu baris template.",
    )
    stop_at_total: bool | None = Field(
        default=None,
        description="Biasanya kosong: dengan blocks, data berakhir di baris total. Isi false "
        "hanya bila read_rows memperlihatkan data proyek berlanjut di bawah baris total; catatan "
        "atau rekap uang masuk bukan data. true: berhenti di sana juga tanpa blocks.",
    )
    existing: Existing | None = Field(
        default=None,
        description="Hanya untuk nomor {urut}: invoice yang proyek dan periodenya sudah punya "
        "invoice di sistem, atau proyek yang judul dan masa kontraknya sudah ada. skip: "
        "lewati. update: perbarui yang di sistem masih Submit (nomornya "
        "tetap), lewati yang sudah Kliring. new: tetap buat baru. update hanya untuk invoice. "
        "Isi hanya sesuai jawaban user.",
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
    origin: str | None = None  # as in Row: set when row is not a row of the sheet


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
    _check_blocks(mapping)
    in_order(mapping)
    for rule in mapping.fields:
        target = template.field(rule.key)
        _check_computed(template, rule, keys)
        if rule.format is not None:
            if target.type != "text":
                raise MappingError(
                    f"format hanya untuk kolom teks; {rule.key} bertipe {target.type}"
                )
            if unknown_token := _UNKNOWN_TOKEN.search(_TOKEN.sub("", rule.format)):
                raise MappingError(f"format {rule.key}: {unknown_token[0]} tidak dikenal")
            if not rule.letters() and not _TOKEN.search(rule.format):
                raise MappingError(f"format {rule.key} tidak memakai kolom file; pakai constant")
        if rule.contains and rule.value_map:
            raise MappingError(f"{rule.key}: pakai contains atau value_map, tidak keduanya")
        fixed = [
            *rule.contains.values(),
            rule.constant,
            rule.fallback.constant if rule.fallback else None,
        ]
        if rule.if_filled:
            fixed += [rule.if_filled.filled, rule.if_filled.empty]
        for value in [text for text in fixed if text] + list(rule.value_map.values()):
            try:
                read(target, value, None, mapping)
            except BadValue as exc:
                raise MappingError(f"{rule.key}: {exc}") from None


def _check_blocks(mapping: Mapping) -> None:
    blocks = mapping.blocks
    letters = {letter for rule in mapping.fields for letter in rule.letters()}
    if blocks is None:
        if any(rule.block_title for rule in mapping.fields):
            raise MappingError("block_title perlu blocks")
        return
    first = column_index(blocks.first)
    inside = {letter for letter in letters if 0 <= column_index(letter) - first < blocks.width}
    if blocks.once:
        if inside or any(rule.block_title for rule in mapping.fields):
            raise MappingError("once: satu baris mewakili semua blok; petakan kolom di luar blok")
        return
    if not inside:
        raise MappingError("blocks diisi, tetapi tidak ada kolom blok pertama yang dipetakan")
    if set(mapping.fill_down) & inside:
        raise MappingError("fill_down hanya untuk kolom di luar blok")


def _check_computed(template: Template, rule: FieldRule, keys: list[str]) -> None:
    for key in sorted(rule.needs()):
        if key not in keys:
            raise MappingError(f"{rule.key} dihitung dari {key}, yang belum dipetakan")
    sources = [rule.date_from, rule.fallback.date_from if rule.fallback else None]
    for source in filter(None, sources):
        if template.field(rule.key).type != "date":
            raise MappingError(f"date_from hanya untuk kolom tanggal, bukan {rule.key}")
        if template.field(source.field).type not in ("date", "periods"):
            raise MappingError(f"date_from {rule.key}: {source.field} bukan tanggal atau periode")
    if rule.only_if_short and rule.key != "jenis_potongan":
        raise MappingError("only_if_short hanya untuk jenis_potongan")
    if rule.numbered and rule.key not in ("no_invoice", "no_sp2k", "no_perjanjian"):
        raise MappingError("{urut} hanya untuk kolom nomor")


def _after(rule: FieldRule) -> set[str]:
    """What must be worked out first: what the rule needs, and for only_if_short also the
    PPN, when the file has it (it is not required)."""
    return rule.needs() | ({"nilai_ppn"} if rule.only_if_short else set())


def in_order(mapping: Mapping) -> list[FieldRule]:
    """The rules, each after the ones it is computed from."""
    ordered: list[FieldRule] = []
    waiting = list(mapping.fields)
    while waiting:
        pending = {rule.key for rule in waiting}
        ready = [rule for rule in waiting if not _after(rule) & pending]
        if not ready:
            raise MappingError(f"Kolom saling bergantung: {', '.join(sorted(pending))}")
        ordered += ready
        waiting = [rule for rule in waiting if _after(rule) & pending]
    return ordered


@dataclass(frozen=True)
class _Line:
    """What becomes one template row: a sheet row, or one block of it."""

    index: int  # the sheet row, 0-based
    cells: dict[int, Cell]  # by column, as the mapping names it (in the first block)
    block: Block | None


def apply(sheet: Sheet, template: Template, mapping: Mapping) -> Mapped:
    """Every data row of the sheet as a row of the template (keys of fields not mapped are
    None). Call check() first, and number() after when a field has a running number."""
    header = mapping.header_row - 1
    if header >= len(sheet.rows) or all(value is None for value in sheet.rows[header]):
        raise MappingError(f"Baris {mapping.header_row} di sheet {sheet.name} kosong")
    below = first_data_row(sheet, header)
    amounts = {
        column_index(letter)
        for rule in mapping.fields
        if template.field(rule.key).type == "number"
        for letter in rule.letters()
    }
    names = {
        column_letter(col): name
        for col, name in column_names(sheet, header, below == header + 2).items()
    }
    skipped: list[Skipped] = []
    blocks = _blocks(sheet, mapping, below == header + 2)
    first, last = _data_range(sheet, mapping, below, skipped)
    order = in_order(mapping)
    rows: list[Row] = []
    errors: list[RowError] = []
    examples: dict[str, tuple[str, str]] = {}
    for line in _lines(sheet, mapping, header, first, last, blocks, names, amounts, skipped):
        number, origin = line.index + 1, None
        if line.block is not None:
            number, origin = len(rows) + 2, _origin(mapping, line.index, line.block)
        values: Values = dict.fromkeys(template.keys)
        unread: set[str] = set()
        for rule in order:
            try:
                raw, value = _value(template, rule, line, values, unread, mapping)
            except BadValue as exc:
                unread.add(rule.key)
                errors.append(RowError(number, rule.key, str(exc)))
                continue
            values[rule.key] = value
            shown = to_text(raw)
            if rule.key in examples or rule.value_map or rule.contains or rule.constant is not None:
                continue
            if shown is not None and value is not None and value != shown:
                examples[rule.key] = (_cut(shown), value)
        rows.append(Row(number, values, origin))
    return Mapped(rows, errors, skipped, names, examples)


def _origin(mapping: Mapping, index: int, block: Block) -> str:
    """Where a block's row is, so that the user finds it: "baris 3, Juli 2024 (kolom AB-AF)"."""
    assert mapping.blocks is not None
    left = column_index(mapping.blocks.first) + block.offset
    right = left + mapping.blocks.width - 1
    letters = column_letter(left) + (f"-{column_letter(right)}" if right > left else "")
    return f"baris {index + 1}, {title_text(block.title)} (kolom {letters})"


def title_text(title: Cell) -> str:
    """A block's title as shown to the user: a date cell as its month."""
    if isinstance(title, date):
        return f"{MONTH_LABELS[title.month - 1]} {title.year}"
    return to_text(title) or ""


def _blocks(sheet: Sheet, mapping: Mapping, two_rows: bool) -> list[Block] | None:
    spec = mapping.blocks
    if spec is None:
        return None
    title_row = spec.title_row or mapping.header_row
    names_row = mapping.header_row if title_row < mapping.header_row else None
    if names_row is None and two_rows:
        names_row = mapping.header_row + 1
    first = column_index(spec.first)
    end = column_index(spec.last) if spec.last else None
    begin = column_index(spec.start) - first if spec.start else 0
    try:
        found = resolve(
            sheet, title_row - 1, names_row - 1 if names_row else None, first, spec.width, end
        )
    except ValueError as exc:
        raise MappingError(f"Blok mulai kolom {spec.first}: {exc}") from None
    chosen = [block for block in found if block.offset >= begin]
    if not chosen:
        raise MappingError(f"Tidak ada blok mulai kolom {spec.start}")
    outside = first + found[-1].offset + spec.width
    for rule in mapping.fields:
        for letter in rule.letters():
            if first + spec.width <= column_index(letter) < outside:
                raise MappingError(
                    f"{rule.key}: kolom {letter} ada di blok lain; pakai huruf di blok pertama "
                    f"({spec.first} dan seterusnya)"
                )
    return chosen


def _data_range(
    sheet: Sheet, mapping: Mapping, below: int, skipped: list[Skipped]
) -> tuple[int, int]:
    """The data rows, 0-based, the end exclusive."""
    first = mapping.first_row - 1 if mapping.first_row else below
    last = min(mapping.last_row or len(sheet.rows), len(sheet.rows))
    total = next((i for i in range(first, last) if is_total_row(sheet.rows[i])), None)
    if total is None or not any(sheet.rows[total + 1 : last]) or mapping.stop_at_total is False:
        return first, last
    undecided = mapping.stop_at_total is None and mapping.blocks is not None
    if undecided and any(is_total_row(row) for row in sheet.rows[total + 1 : last]):
        raise MappingError(
            f"Ada beberapa baris total (yang pertama baris {total + 1}). Lihat dengan read_rows, "
            "lalu isi stop_at_total: false bila itu subtotal kelompok, true bila data berakhir di "
            "yang pertama."
        )
    if mapping.stop_at_total or undecided:
        # Notes under the total fill the columns of a block as well: they would read as rows.
        reason = f"baris total; baris {total + 2}-{last} di bawahnya tidak dibaca"
        skipped.append(Skipped(total + 1, reason))
        return first, total
    return first, last


def _lines(
    sheet: Sheet,
    mapping: Mapping,
    header: int,
    first: int,
    last: int,
    blocks: list[Block] | None,
    names: dict[str, str],
    amounts: set[int],
    skipped: list[Skipped],
) -> Iterator[_Line]:
    """The lines to turn into template rows. In a block, an amount merged down over several
    rows is one bill for all of them: it counts on its first row only, never once per row."""
    reading = {column_index(letter) for rule in mapping.fields for letter in rule.letters()}
    inside: set[int] = set()
    if blocks is not None and mapping.blocks is not None:
        start = column_index(mapping.blocks.first)
        inside = {col for col in reading if start <= col < start + mapping.blocks.width}
    offsets = [block.offset for block in blocks or []] or [0]

    def places(col: int) -> list[int]:
        """The sheet columns a mapped column stands for."""
        return [col + offset for offset in offsets] if col in inside else [col]

    for col in sorted(reading):
        in_data = any(
            sheet.cell(index, place) is not None
            for place in places(col)
            for index in range(first, last)
        )
        if column_letter(col) not in names and not in_data:
            raise MappingError(f"Kolom {column_letter(col)} kosong di sheet {sheet.name}")

    everywhere = {place for col in reading for place in places(col)}
    merged = _merged_down(sheet, first)
    fill = {column_index(letter) for letter in mapping.fill_down}
    carried: dict[int, Cell] = {}
    skip = set(mapping.skip_rows)
    for index in range(first, last):
        line = sheet.rows[index]
        number = index + 1
        if all(value is None for value in line):
            continue
        reason = _not_data(line, number, sheet.rows[header], skip, everywhere)
        if reason:
            skipped.append(Skipped(number, reason))
            continue

        cells = {col: _cell(sheet, merged, index, col) for col in (reading - inside) | fill}
        for col in fill:
            if cells[col] is None:
                cells[col] = carried.get(col)
            else:
                carried[col] = cells[col]
        if blocks is not None and mapping.blocks is not None and mapping.blocks.once:
            first_col, width = column_index(mapping.blocks.first), mapping.blocks.width
            used = any(
                sheet.cell(index, first_col + block.offset + col) not in (None, 0)
                for block in blocks
                for col in range(width)
            )
            if not used:
                skipped.append(Skipped(number, "tidak terisi di blok yang dipilih"))
                continue
        if blocks is None or (mapping.blocks is not None and mapping.blocks.once):
            yield _Line(index, cells, None)
            continue
        filled = False
        for block in blocks:
            shared = [c for c in inside & amounts if (index, c + block.offset) in merged]
            if any(merged[index, col + block.offset] for col in shared):
                filled = True
                reason = "nilai satu sel gabungan dengan baris di atasnya: dihitung sekali"
                skipped.append(Skipped(number, reason, _origin(mapping, index, block)))
                continue
            own = {col: _cell(sheet, merged, index, col + block.offset) for col in inside}
            if any(value is not None and value != 0 for value in own.values()):
                filled = True
                yield _Line(index, cells | own, block)
        if not filled:
            skipped.append(Skipped(number, "semua blok kosong"))


def _value(
    template: Template,
    rule: FieldRule,
    line: _Line,
    values: Values,
    unread: set[str],
    mapping: Mapping,
) -> tuple[Cell, str | None]:
    """A field's source cell and its value. values and unread (the fields whose cell could
    not be read) hold what the row has so far. Raises BadValue."""
    target = template.field(rule.key)
    raw: Cell = None
    if rule.date_from is not None:
        value = _date_from(rule.date_from, values, unread)
    elif rule.if_filled is not None:
        source = rule.if_filled
        filled = values.get(source.field) is not None or source.field in unread
        value = read(target, source.filled if filled else source.empty, None, mapping)
    elif rule.block_title:
        raw = line.block.title if line.block else None
        if target.type == "periods" and not rule.value_map:
            value = title_periods(raw, mapping.year)
        else:
            value = read(target, raw, rule, mapping)
    else:
        raw = _raw(rule, line.cells, values)
        value = read(target, raw, rule, mapping)
    if value is None and rule.fallback is not None:
        other = rule.fallback
        if other.date_from is not None:
            value = _date_from(other.date_from, values, unread)
        elif other.column is not None:
            raw = line.cells[column_index(other.column)]
            value = read(target, raw, rule, mapping)
        else:
            value = read(target, other.constant, None, mapping)
    if rule.only_if_short and not _short(values):
        return None, None
    return raw, value


def _date_from(source: DateFrom, values: Values, unread: set[str]) -> str | None:
    if source.field in unread:
        raise BadValue(f"tidak bisa dihitung: {source.field} baris ini belum terbaca")
    text = values.get(source.field)
    if text is None:
        return None
    start = text.split(",")[0].strip()  # the first of several billing months
    day = date.fromisoformat(start if len(start) == 10 else f"{start}-01")
    month = day.year * 12 + day.month - 1 + source.months
    year, month = month // 12, month % 12 + 1
    wanted = min(source.day or day.day, calendar.monthrange(year, month)[1])
    return (date(year, month, wanted) + timedelta(days=source.days)).isoformat()


def _short(values: Values) -> bool:
    """Whether less was received (PPN included) than billed, to the sen like the backend."""
    billed, received = values.get("nilai"), values.get("nilai_penerimaan")
    if billed is None or received is None:
        return False
    nilai, ppn = Decimal(billed), values.get("nilai_ppn")
    paid = Decimal(received) + (Decimal(ppn) if ppn else inclusive_ppn(nilai))
    return round(paid, 2) < round(nilai, 2)


def number(rows: Iterable[Row], taken: Iterable[str]) -> list[Row]:
    """The rows with every running number filled in. Numbers with the same text around them
    ("INV-2026-01-") count together, on from the highest one already taken."""
    known = list(taken)
    highest: dict[tuple[str, str], int] = {}
    numbered: list[Row] = []
    for row in rows:
        values = dict(row.values)
        for key, value in values.items():
            if value is None or RUNNING not in value:
                continue
            before, after = value.split(RUNNING, 1)
            if (before, after) not in highest:
                pattern = re.compile(re.escape(before) + r"(\d{1,9})" + re.escape(after))
                found = (pattern.fullmatch(text.strip()) for text in known)
                highest[before, after] = max((int(m[1]) for m in found if m), default=0)
            highest[before, after] += 1
            values[key] = f"{before}{highest[before, after]:0{RUNNING_DIGITS}d}{after}"
        numbered.append(Row(row.number, values, row.origin))
    return numbered


def read(target: TemplateField, raw: Cell, rule: FieldRule | None, mapping: Mapping) -> str | None:
    """One value as the backend wants it: through the rule's value_map, then normalize. Also
    used for a value the user corrects later (rule None: it is taken as written)."""
    if rule is not None and rule.value_map and raw is not None:
        mapped = _look_up(rule.value_map, raw)
        if mapped is not None:
            raw = mapped or None
    if rule is not None and rule.contains:
        text = _fold(to_text(raw) or "")
        raw = next((value for word, value in rule.contains.items() if _fold(word) in text), None)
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


def _raw(rule: FieldRule, cells: dict[int, Cell], values: Values) -> Cell:
    if rule.constant is not None:
        return rule.constant
    if rule.column is not None:
        return cells[column_index(rule.column)]
    assert rule.format is not None  # one of the three, checked by FieldRule
    letters = [letter.upper() for letter in _PLACEHOLDER.findall(rule.format)]
    parts = {letter: to_text(cells[column_index(letter)]) for letter in letters}
    if parts and all(part is None for part in parts.values()):
        return None
    tokens = {"urut": RUNNING}
    if "periode_tagihan" in rule.needs():
        months = values.get("periode_tagihan")
        if months is None:
            return None
        tokens["periode"] = months.split(",")[0]
        tokens["nama_bulan"] = ", ".join(
            f"{MONTH_LABELS[int(m[5:7]) - 1]} {m[:4]}" for m in months.split(", ")
        )
    # In one pass: a cell that holds "{urut}" itself stays as it is.
    text = _ANY_PLACE.sub(
        lambda m: tokens[m[1]] if m[1] in tokens else parts[m[1].upper()] or "", rule.format
    )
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
