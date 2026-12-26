"""Pieces the data tools share: the month filter, money totals and group-by."""

from collections.abc import Iterable
from typing import Annotated, Any

from pydantic import Field

MAX_ROWS = 50  # rows sent to the model; counts, totals and the dataset cover every row

Month = Annotated[str, Field(pattern=r"^\d{4}-(0[1-9]|1[0-2])$", description="Format YYYY-MM.")]
Year = Annotated[int, Field(ge=2000, le=2100)]


def total(values: Iterable[float | int | None]) -> float:
    """A money sum. The backend sends numeric(20,2) as floats: rounding to sen keeps a sum
    like 0.1 + 0.2 from reaching the user as 0.30000000000000004."""
    return round(sum(value or 0 for value in values), 2)


def group_rows(rows: list[dict[str, Any]], by: str, *amounts: str) -> list[dict[str, Any]]:
    """One row per value of `by`: how many rows have it and the sum of each amount field.

    Months (keys starting with "bulan") stay in calendar order; anything else is sorted by the
    first sum, largest first, so "the biggest" is the first row.
    """
    groups: dict[Any, list[dict[str, Any]]] = {}
    for row in rows:
        groups.setdefault(row[by], []).append(row)
    result = [
        {
            by: key,
            "jumlah_baris": len(items),
            **{amount: total(item[amount] for item in items) for amount in amounts},
        }
        for key, items in groups.items()
    ]
    if by.startswith("bulan"):
        return sorted(result, key=lambda g: (g[by] is None, g[by] or ""))
    return sorted(result, key=lambda g: g[amounts[0]], reverse=True)


def in_year(month: str | None, year: int | None) -> bool:
    """Whether a "YYYY-MM" month falls in the year (always, when no year is asked)."""
    return year is None or (month or "").startswith(f"{year}-")
