"""Turn the cells of a user's file into the text the backend import accepts.

The backend reads every import value as text: a date as YYYY-MM-DD, a number as a plain decimal
("1500000.5", no thousands separators), billing months as "2026-03, 2026-04", and Submit/Kliring,
Kontrak/SPR. Files written by hand hold "15/01/2026", "15 Januari 2026", "Rp 1.500.000,00" or
"Januari - Maret 2026"; this module reads those. A value it cannot read raises BadValue with a
message for the user, never a guess: "Jan-26" is not a date, and "01/02/2026" is 1 February
unless the mapping says the file writes the month first.

A cell that holds only a dash ("-", "Rp -") is empty: Indonesian sheets use it for "nothing".
"""

import math
import re
from datetime import date, datetime, time, timedelta
from decimal import Decimal
from typing import Literal

from app.excel.reader import Cell
from app.excel.templates import Field

type DateOrder = Literal["dmy", "mdy", "ymd"]  # how a numeric date like 01/02/2026 is written
type DecimalMark = Literal[",", "."]

MIN_YEAR = 1950
MAX_YEAR = 2100
MAX_PERIOD_MONTHS = 36  # a longer range is a mistake, not a billing period
EXCEL_EPOCH = date(1899, 12, 30)  # serial 1 is 1900-01-01; Excel's fake 1900-02-29 is serial 60

_BLANK = re.compile(r"^[\s\-–—]*$")
_SHOWN = 40  # characters of a value quoted in a message


class BadValue(ValueError):
    """A cell that cannot be read as the field's type. The message is for the user."""


def normalize(
    field: Field,
    value: Cell,
    *,
    order: DateOrder = "dmy",
    decimal: DecimalMark | None = None,
    year: int | None = None,
) -> str | None:
    """value as the text the backend expects for field; None when the cell is empty."""
    match field.type:
        case "text":
            return to_text(value)
        case "date":
            return to_date(value, order)
        case "number":
            return to_number(value, decimal)
        case "integer":
            return to_integer(value, decimal)
        case "periods":
            return to_periods(value, order, year)
        case "choice":
            return to_choice(value, field.choices)


# --- text -------------------------------------------------------------------------------------


def to_text(value: Cell) -> str | None:
    """Any cell as text: whole numbers without ".0", dates as YYYY-MM-DD, spaces collapsed."""
    match value:
        case None:
            return None
        case str():
            text = re.sub(r"[^\S\n]+", " ", value).strip()
            return None if _BLANK.match(text) else text
        case bool():
            return "TRUE" if value else "FALSE"
        case int() | float():
            return _number_text(value)
        case datetime() if value.time() == time():
            return value.date().isoformat()
        case datetime():
            return value.isoformat(sep=" ", timespec="minutes")
        case date():
            return value.isoformat()
        case time():
            return value.isoformat(timespec="minutes")
        case timedelta():
            return str(value)


_SYNONYMS = {
    "belum dibayar": "Submit",
    "belum bayar": "Submit",
    "belum lunas": "Submit",
    "outstanding": "Submit",
    "unpaid": "Submit",
    "clearing": "Kliring",  # the old template's spelling
    "lunas": "Kliring",
    "sudah dibayar": "Kliring",
    "sudah bayar": "Kliring",
    "dibayar": "Kliring",
    "paid": "Kliring",
}


def to_choice(value: Cell, choices: tuple[str, ...]) -> str | None:
    """One of choices, matched without regard to case; a few plain words for a status too
    ("lunas" is Kliring, "belum dibayar" is Submit)."""
    text = to_text(value)
    if text is None:
        return None
    key = " ".join(text.lower().split())
    for choice in choices:
        if choice.lower() == key:
            return choice
    synonym = _SYNONYMS.get(key)
    if synonym in choices:
        return synonym
    raise BadValue(f"{_quoted(value)} harus salah satu dari: {', '.join(choices)}")


# --- numbers ----------------------------------------------------------------------------------

_CURRENCY = re.compile(r"^(rp\.?|idr)|(rp\.?|idr)$", re.IGNORECASE)
_SCIENTIFIC = re.compile(r"^\d+(\.\d+)?e[+-]?\d+$", re.IGNORECASE)  # 1.5E+06 from a CSV


def to_number(value: Cell, decimal: DecimalMark | None = None) -> str | None:
    """A plain decimal ("1500000", "-2500.5"). Text may carry Rp/IDR, thousands separators,
    ",-" or a minus in brackets. With one separator the guess suits Indonesian files: "1.500"
    and "1,500" are 1500, "1,5" and "0.500" are 1.5 and 0.5. decimal names the decimal mark
    when the file is known to use one ("1.500" is then 1.5 with decimal=".")."""
    match value:
        case None:
            return None
        case bool():
            raise BadValue(f"{_quoted(value)} bukan angka")
        case int():
            return str(value)
        case float() if math.isfinite(value):
            return _number_text(value)
        case str():
            number = _parse_amount(value, decimal)
            return None if number is None else _plain(number)
        case _:
            raise BadValue(f"{_quoted(value)} bukan angka")


def to_integer(value: Cell, decimal: DecimalMark | None = None) -> str | None:
    """A whole number that is not negative (a head count)."""
    text = to_number(value, decimal)
    if text is None:
        return None
    number = Decimal(text)
    if number != number.to_integral_value():
        raise BadValue(f"{_quoted(value)} harus bilangan bulat")
    if number < 0:
        raise BadValue(f"{_quoted(value)} tidak boleh negatif")
    return str(int(number))


def _parse_amount(text: str, decimal: DecimalMark | None) -> Decimal | None:
    s = re.sub(r"\s+", "", text)  # spaces used as thousands separators go too
    negative = False
    if s.startswith("(") and s.endswith(")"):
        negative, s = True, s[1:-1]
    s = _CURRENCY.sub("", s)
    if s[:1] in ("-", "−"):
        negative, s = not negative, s[1:]
    s = _CURRENCY.sub("", s)
    s = re.sub(r"[.,]-$", "", s)  # "1.500.000,-": no cents
    if _BLANK.match(s):  # "-", "Rp -"
        return None
    if _SCIENTIFIC.match(s):
        number = Decimal(s)
    elif re.fullmatch(r"\d[\d.,]*", s):
        number = _decimal(s, decimal or _guess_mark(s), text)
    else:
        raise BadValue(f"{_quoted(text)} bukan angka")
    return -number if negative else number


def _guess_mark(s: str) -> DecimalMark:
    """Which of "," and "." is the decimal mark, when the file does not say."""
    if "." in s and "," in s:
        return "." if s.rfind(".") > s.rfind(",") else ","
    if s.count(".") + s.count(",") != 1:  # none, or "1.500.000"
        return "," if "." in s else "."
    sep: DecimalMark = "." if "." in s else ","
    whole, fraction = s.split(sep)
    grouped = len(fraction) == 3 and 1 <= len(whole) <= 3 and whole != "0"  # 1.500, not 0.500
    if grouped:
        return "," if sep == "." else "."
    return sep


def _decimal(s: str, mark: DecimalMark, original: str) -> Decimal:
    group = "," if mark == "." else "."
    whole, _, fraction = s.rpartition(mark) if mark in s else (s, "", "")
    unclear = BadValue(f"{_quoted(original)} bukan angka yang jelas")
    if mark in whole or group in fraction:
        raise unclear
    if group in whole:
        first, *rest = whole.split(group)
        if not (1 <= len(first) <= 3 and all(len(part) == 3 for part in rest)):
            raise unclear
        whole = first + "".join(rest)
    return Decimal(f"{whole or 0}.{fraction or 0}")


def _number_text(value: int | float) -> str:
    if isinstance(value, int):
        return str(value)
    # 15 significant digits, as Excel shows it: 1650000.0000000002 from a formula is 1650000.
    return _plain(Decimal(f"{value:.15g}"))


def _plain(number: Decimal) -> str:
    if number == number.to_integral_value():
        return str(int(number))
    return format(number.normalize(), "f")


# --- dates ------------------------------------------------------------------------------------

_MONTH_NAMES = {
    1: ("januari", "january"),
    2: ("februari", "pebruari", "february"),
    3: ("maret", "march"),
    4: ("april",),
    5: ("mei", "may"),
    6: ("juni", "june"),
    7: ("juli", "july"),
    8: ("agustus", "august", "agt", "ags", "agst"),
    9: ("september",),
    10: ("oktober", "october"),
    11: ("november", "nopember"),
    12: ("desember", "december"),
}

MONTH_LABELS = tuple(names[0].capitalize() for names in _MONTH_NAMES.values())

_TIME = r"(?:[ T]\d{1,2}[:.]\d{2}(?:[:.]\d{2})?(?:\.\d+)?\s*(?:am|pm)?)?"
_ISO_DATE = re.compile(rf"^(\d{{4}})[-/.](\d{{1,2}})[-/.](\d{{1,2}}){_TIME}$", re.IGNORECASE)
_NUMERIC_DATE = re.compile(rf"^(\d{{1,2}})[-/.](\d{{1,2}})[-/.](\d{{2,4}}){_TIME}$", re.IGNORECASE)
_WORD_DATE = re.compile(r"^(\d{1,2})[\s.-]*([a-z]+)\.?[\s,.-]*(\d{4}|\d{2})$", re.IGNORECASE)
_WORD_DATE_MDY = re.compile(r"^([a-z]+)\.?\s+(\d{1,2}),?\s+(\d{4})$", re.IGNORECASE)
_COMPACT_DATE = re.compile(r"^(\d{4})(\d{2})(\d{2})$")  # 20260115
_SERIAL = re.compile(r"^\d{5}(\.\d+)?$")  # 46037: a date cell exported as its number
_WEEKDAY = re.compile(r"^[a-z']+,\s*", re.IGNORECASE)  # "Kamis, 15 Januari 2026"


def month_number(word: str) -> int | None:
    """1-12 for a month name in Indonesian or English, whole or cut to at least 3 letters
    ("Jan", "Sept", "Agt", "Des."); None for any other word."""
    word = word.lower().rstrip(".")
    if len(word) < 3:
        return None
    for number, names in _MONTH_NAMES.items():
        if any(name.startswith(word) for name in names):
            return number
    return None


def to_date(value: Cell, order: DateOrder = "dmy") -> str | None:
    """YYYY-MM-DD. Reads date cells, Excel serial numbers, ISO text, 15/01/2026 (order says
    which part is the day), 15 Januari 2026, 15-Jan-26, January 15, 2026 and 20260115."""
    match value:
        case None:
            return None
        case datetime():
            return _checked(value.date(), value).isoformat()
        case date():
            return _checked(value, value).isoformat()
        case bool() | time() | timedelta():
            raise BadValue(f"{_quoted(value)} bukan tanggal")
        case int() | float():
            return _from_serial(value, value).isoformat()
        case str():
            text = value.strip()
            return None if _BLANK.match(text) else _parse_date(text, order).isoformat()


def _parse_date(text: str, order: DateOrder) -> date:
    s = _WEEKDAY.sub("", text)
    if m := _ISO_DATE.match(s):
        return _date(m[1], m[2], m[3], text)
    if m := _NUMERIC_DATE.match(s):
        a, b, c = m[1], m[2], m[3]
        match order:
            case "dmy":
                return _date(c, b, a, text)
            case "mdy":
                return _date(c, a, b, text)
            case "ymd":
                return _date(a, b, c, text)
    if (m := _WORD_DATE.match(s)) and (month := month_number(m[2])):
        return _date(m[3], month, m[1], text)
    if (m := _WORD_DATE_MDY.match(s)) and (month := month_number(m[1])):
        return _date(m[3], month, m[2], text)
    if m := _COMPACT_DATE.match(s):
        return _date(m[1], m[2], m[3], text)
    if _SERIAL.match(s):
        return _from_serial(float(s), text)
    if _month_only(s) is not None:
        raise BadValue(f"{_quoted(text)} hanya bulan, tanpa tanggal")
    raise BadValue(f"{_quoted(text)} bukan tanggal")


def _date(year: str, month: str | int, day: str | int, shown: Cell) -> date:
    y = _full_year(year, shown)
    try:
        result = date(y, int(month), int(day))
    except ValueError:
        raise BadValue(f"{_quoted(shown)} bukan tanggal yang ada") from None
    return _checked(result, shown)


def _full_year(year: str, shown: Cell) -> int:
    """A year as written: two digits are 1970-2069 (26 is 2026), four are as they are."""
    if len(year) == 2:
        return int(year) + (2000 if int(year) < 70 else 1900)
    if len(year) != 4:
        raise BadValue(f"tahun di {_quoted(shown)} tidak lengkap")
    return int(year)


def _checked(day: date, shown: Cell) -> date:
    if not MIN_YEAR <= day.year <= MAX_YEAR:
        raise BadValue(f"tahun di {_quoted(shown)} di luar {MIN_YEAR}-{MAX_YEAR}")
    return day


def _from_serial(serial: float, shown: Cell) -> date:
    # Excel's own range, past its fake 1900-02-29; an amount mapped to a date fails here.
    if not 61 <= serial < 2958466:
        raise BadValue(f"{_quoted(shown)} bukan tanggal")
    day = EXCEL_EPOCH + timedelta(days=int(serial))
    if not MIN_YEAR <= day.year <= MAX_YEAR:
        raise BadValue(f"{_quoted(shown)} bukan tanggal")
    return day


# --- billing months ---------------------------------------------------------------------------

type Month = tuple[int | None, int]  # (year, or None when the text has none; month)

_YEAR_MONTH = re.compile(r"^(\d{4})[-/.](\d{1,2})$")  # 2026-03
_MONTH_YEAR = re.compile(r"^(\d{1,2})[-/.](\d{4})$")  # 03/2026
_COMPACT_MONTH = re.compile(r"^(\d{4})(\d{2})$")  # 202603
_WORD_MONTH = re.compile(r"^([a-z]+)\.?(?:[\s'’-]*(\d{4}|\d{2}))?$", re.IGNORECASE)  # Mar-26
_LIST = re.compile(r"\s*(?:[,;&+\n]|\s+dan\s+|\s+and\s+)\s*", re.IGNORECASE)
_RANGE = re.compile(
    r"\s+(?:-|s/d|s\.d\.?|sd|sampai(?:\s+dengan)?|hingga|to)\s+"  # "2026-01 - 2026-03"
    r"|\s*(?:–|—|s/d|s\.d\.)\s*"  # "Jan–Mar 2026", "Jan s/d Mar"
    r"|(?<=[a-z.])-(?=[a-z])",  # "Januari-Maret 2026"; "Mar-26" is one month
    re.IGNORECASE,
)
_LEAD = re.compile(r"^(?:bulan|bln\.?|periode)\s+", re.IGNORECASE)


def to_periods(value: Cell, order: DateOrder = "dmy", year: int | None = None) -> str | None:
    """Billing months as "2026-03, 2026-04", sorted, each once. Reads a date cell (Excel turns
    a typed 2026-03 into one), 2026-03, 03/2026, Mar-26, Maret 2026, a full date, lists
    ("Januari, Februari 2026") and ranges ("Januari - Maret 2026", "Jan s/d Mar 2026").

    A month written without a year belongs to the year of the month after it, the year before
    when its month is later ("November, Desember, Januari 2026" starts in 2025). When no month
    has a year, year (from the mapping) is the year of the last one."""
    match value:
        case None:
            return None
        case datetime():
            return _month_text(_checked(value.date(), value))
        case date():
            return _month_text(_checked(value, value))
        case bool() | time() | timedelta():
            raise BadValue(f"{_quoted(value)} bukan bulan")
        case int() | float():
            return _month_text(_from_serial(value, value))
        case str():
            text = value.strip()
            if _BLANK.match(text):
                return None
            months = _parse_periods(text, order, year)
            return ", ".join(f"{y:04d}-{m:02d}" for y, m in sorted(set(months)))


def _month_text(day: date) -> str:
    return f"{day.year:04d}-{day.month:02d}"


def _parse_periods(text: str, order: DateOrder, default_year: int | None) -> list[tuple[int, int]]:
    parts: list[list[Month]] = []  # one month, or the two ends of a range
    for piece in _LIST.split(text):
        if not piece.strip():
            continue
        ends = _RANGE.split(piece)
        if len(ends) > 2:
            raise BadValue(f"{_quoted(text)} bukan periode yang jelas")
        part = []
        for end in ends:
            end = _LEAD.sub("", end.strip())
            month = _month_of(end, order)
            if month is None:
                raise BadValue(f"{_quoted(end or text)} bukan bulan")
            part.append(month)
        parts.append(part)
    if not parts:
        raise BadValue(f"{_quoted(text)} bukan bulan")

    filled = iter(_fill_years([month for part in parts for month in part], default_year, text))
    months: list[tuple[int, int]] = []
    for part in parts:
        if len(part) == 1:
            months.append(next(filled))
        else:
            months.extend(_expand(next(filled), next(filled), text))
    return months


def _fill_years(months: list[Month], default_year: int | None, text: str) -> list[tuple[int, int]]:
    years = [y for y, _ in months]
    if all(y is None for y in years):
        if default_year is None:
            raise BadValue(f"tahun di {_quoted(text)} tidak ada")
        years[-1] = default_year
    for k in range(len(months) - 2, -1, -1):  # before a month that has a year
        after = years[k + 1]
        if years[k] is None and after is not None:
            years[k] = after - (1 if months[k][1] > months[k + 1][1] else 0)
    for k in range(1, len(months)):  # after the last month that has one
        before = years[k - 1]
        if years[k] is None and before is not None:
            years[k] = before + (1 if months[k][1] < months[k - 1][1] else 0)
    result = []
    for y, (_, m) in zip(years, months, strict=True):
        if y is None or not MIN_YEAR <= y <= MAX_YEAR:
            raise BadValue(f"tahun di {_quoted(text)} di luar {MIN_YEAR}-{MAX_YEAR}")
        result.append((y, m))
    return result


def _expand(start: tuple[int, int], end: tuple[int, int], text: str) -> list[tuple[int, int]]:
    first = start[0] * 12 + start[1] - 1
    last = end[0] * 12 + end[1] - 1
    if last < first:
        raise BadValue(f"{_quoted(text)}: bulan akhir sebelum bulan awal")
    if last - first >= MAX_PERIOD_MONTHS:
        raise BadValue(f"{_quoted(text)} lebih dari {MAX_PERIOD_MONTHS} bulan")
    return [(n // 12, n % 12 + 1) for n in range(first, last + 1)]


def _month_only(text: str) -> Month | None:
    """The month text names when it names a month and no day: 2026-03, 03/2026, Maret 2026."""
    if (m := _YEAR_MONTH.match(text)) or (m := _COMPACT_MONTH.match(text)):
        return _month(int(m[1]), int(m[2]))
    if m := _MONTH_YEAR.match(text):
        return _month(int(m[2]), int(m[1]))
    if (m := _WORD_MONTH.match(text)) and (month := month_number(m[1])):
        return (_full_year(m[2], text) if m[2] else None), month
    return None


def _month_of(text: str, order: DateOrder) -> Month | None:
    """The month of a month or of a full date; None when text is neither."""
    if month := _month_only(text):
        return month
    try:
        day = _parse_date(text, order)
    except BadValue:
        return None
    return day.year, day.month


def _month(year: int, month: int) -> Month | None:
    return (year, month) if 1 <= month <= 12 else None


def _quoted(value: Cell) -> str:
    text = (value.strip() if isinstance(value, str) else to_text(value)) or ""
    if len(text) > _SHOWN:
        text = text[: _SHOWN - 1] + "…"
    return f'"{text}"'
