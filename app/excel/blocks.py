"""Wide sheets: one row per project, and the same group of columns again for every month.

    Nama Pekerjaan | Februari 2024             | Maret 2024                | ...
                   | Tagihan | Dibayar | Tgl   | Tagihan | Dibayar | Tgl   | ...

Each group is a block. detect() finds them for inspect_file; resolve() lists the blocks a
mapping reads, so mapping.py can turn one sheet row into one template row per block. A block
may be a single column ("Jan 2026 | Feb 2026 | ..."), titled by its own header.
"""

from dataclasses import dataclass

from app.excel.normalize import BadValue, to_periods, to_text
from app.excel.reader import Cell, Sheet

MIN_BLOCKS = 3  # fewer repetitions are not taken for a pattern


@dataclass(frozen=True)
class Block:
    offset: int  # columns to the right of the first block
    title: Cell


@dataclass(frozen=True)
class Pattern:
    """Blocks found in a sheet (0-based columns)."""

    start: int
    width: int
    titles: list[Cell]

    @property
    def end(self) -> int:
        """The last column of the last block."""
        return self.start + self.width * len(self.titles) - 1


def fold(value: Cell) -> str:
    return " ".join((to_text(value) or "").split()).casefold()


def title_periods(value: Cell, year: int | None = None) -> str | None:
    """The billing months a block title names, with the words before them left out:
    "Perkiraan Tagihan Januari 2026" is 2026-01. Raises BadValue."""
    try:
        return to_periods(value, "dmy", year)
    except BadValue:
        words = value.split() if isinstance(value, str) else []
        for first in range(1, len(words)):
            try:
                return to_periods(" ".join(words[first:]), "dmy", year)
            except BadValue:
                continue
        raise


def block_name(name: str) -> str:
    """A column of a block without its block's title: "Februari 2024 / Tagihan" is "Tagihan"
    (column_names joins the two header rows). A name of one part stays."""
    return name.split(" / ", 1)[-1]


def is_month(value: Cell) -> bool:
    """Whether a title names a month (with or without its year). A plain number does not,
    though to_periods would read it as an Excel date."""
    if value is None or isinstance(value, bool | int | float):
        return False
    try:
        return title_periods(value, 2000) is not None
    except BadValue:
        return False


def names_at(row: list[Cell], start: int, width: int) -> list[str]:
    return [fold(row[col]) if col < len(row) else "" for col in range(start, start + width)]


def title_at(row: list[Cell], start: int, width: int) -> Cell:
    return next((value for value in row[start : start + width] if value is not None), None)


def repeating(titles: list[Cell], below: list[Cell]) -> Pattern | None:
    """The longest run of blocks of 2 or more columns: titles at equal distances, over the
    same names in the row below."""
    starts = [col for col, value in enumerate(titles) if value is not None]
    best: Pattern | None = None
    for index, start in enumerate(starts[:-1]):
        width = starts[index + 1] - start
        names = names_at(below, start, width)
        if width < 2 or sum(map(bool, names)) < 2:
            continue
        found = [titles[start]]
        for title in starts[index + 1 :]:
            expected = start + width * len(found)
            if title != expected or names_at(below, title, width) != names:
                break
            found.append(titles[title])
        if len(found) >= MIN_BLOCKS and (best is None or len(found) > len(best.titles)):
            best = Pattern(start, width, found)
    return best


def month_columns(header: list[Cell]) -> Pattern | None:
    """The longest run of single columns whose headers are months."""
    best: Pattern | None = None
    start = 0
    for col in range(len(header) + 1):
        if col < len(header) and is_month(header[col]):
            continue
        if col - start >= MIN_BLOCKS and (best is None or col - start > len(best.titles)):
            best = Pattern(start, 1, header[start:col])
        start = col + 1
    return best


def detect(sheet: Sheet, header: int, sub_header: bool) -> Pattern | None:
    """The blocks under a header row (0-based), if the sheet is a wide one."""
    if sub_header:
        return repeating(sheet.rows[header], sheet.rows[header + 1])
    return month_columns(sheet.rows[header])


def resolve(
    sheet: Sheet, title_row: int, name_row: int | None, first: int, width: int, last: int | None
) -> list[Block]:
    """The blocks from the first one to the column last, or as far as the pattern goes: a
    block has a title (a month, when the first one is a month) and the first block's names.
    Raises ValueError when a block up to last breaks the pattern: its columns would be read
    as something they are not."""
    titles = sheet.rows[title_row] if title_row < len(sheet.rows) else []
    below = sheet.rows[name_row] if name_row is not None and name_row < len(sheet.rows) else []
    names = names_at(below, first, width)
    months = is_month(title_at(titles, first, width))
    blocks: list[Block] = []
    start = first
    while last is None or start <= last:
        title = title_at(titles, start, width)
        same = title is not None and names_at(below, start, width) == names
        if not same or (months and not is_month(title)):
            if last is None:
                break
            shown = to_text(title) or "tanpa judul"
            raise ValueError(f"blok {len(blocks) + 1} ({shown}) tidak sama dengan blok pertama")
        blocks.append(Block(start - first, title))
        start += width
    if not blocks:
        raise ValueError("blok pertama tidak punya judul")
    return blocks
