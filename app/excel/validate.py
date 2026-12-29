"""Checks the rows of an import before anything is uploaded.

Three steps, each reported per row and column the way the backend reports a failed import
({row, field, message}, row as numbered in the source sheet):

1. references: every name or No SP2K is matched to the system (references.py);
2. local rules: the backend's own import rules, copied from handlers/*_import.go, on the same
   fields and mostly in its words (clearer where its message is not, e.g. "wajib diisi" for a
   zero nilai_pekerjaan). They show every problem of a row at once; the backend stops at the
   first;
3. the backend itself, with ?dry_run=true: the rows without a problem are imported inside a
   transaction that is always rolled back. It has the last word, and says how many rows
   would be created and updated.

The values are the text normalize.py makes (YYYY-MM-DD, plain decimals, "2026-03, 2026-04");
a rule skips a value it cannot read and leaves it to the backend.
"""

import re
from collections.abc import Iterable, Iterator, Sequence
from dataclasses import dataclass, field
from datetime import date
from decimal import ROUND_HALF_UP, Decimal, InvalidOperation
from typing import Any, Literal

from app.clients.backend import BackendClient, BackendError
from app.excel.ppn import PPN_THRESHOLD, inclusive_ppn
from app.excel.references import Candidate, Match, References, load_references
from app.excel.templates import MAX_ROWS, Reference, Template

type Values = dict[str, str | None]


@dataclass(frozen=True)
class Row:
    number: int  # the row in the source sheet, as Excel numbers it; sent as the backend's "row"
    values: Values  # by template key; None (or "") is an empty cell
    # Where the row is in the source sheet when its number does not say: one row of a wide
    # sheet becomes several ("baris 3, Juli 2024").
    origin: str | None = None


@dataclass(frozen=True)
class RowError:
    row: int
    field: str
    message: str


@dataclass(frozen=True)
class Lookup:
    """A value of a reference column that the system does not have exactly as written."""

    field: str
    value: str
    status: Literal["auto", "ask", "missing"]
    name: str | None  # what an "auto" value was replaced with
    candidates: tuple[Candidate, ...]
    rows: tuple[int, ...]


@dataclass(frozen=True)
class DryRun:
    created: int = 0
    updated: int = 0
    errors: tuple[RowError, ...] = ()


@dataclass(frozen=True)
class Validation:
    rows: tuple[Row, ...]  # with names and codes as the system spells them
    errors: tuple[RowError, ...]
    lookups: tuple[Lookup, ...]
    checked: int  # rows without a local problem, sent to the backend's dry run
    created: int | None = None  # what importing those rows would do; None when it did not run
    updated: int | None = None
    updated_keys: tuple[str, ...] = ()  # the No SP2K / No Invoice of the rows that update
    # The master data the rows were matched to, for the Referensi sheet of the output file.
    references: References | None = field(default=None, compare=False, repr=False)

    @property
    def ok(self) -> bool:
        """Every row passed, the backend's dry run included."""
        return not self.errors and self.created is not None


NOT_FOUND: dict[Reference, str] = {
    "project": "proyek dengan No SP2K '{}' tidak ditemukan",
    "client": "klien '{}' tidak ditemukan",
    "contract_type": "jenis kontrak '{}' tidak ditemukan",
    "project_group": "group proyek '{}' tidak ditemukan",
    "cost_type": "jenis biaya '{}' tidak ditemukan",
    "operational_cost_type": "jenis beban operasional '{}' tidak ditemukan",
    "deduction_type": "jenis potongan '{}' tidak ditemukan di master potongan",
}

MIN_EXPENSE = Decimal(100_000)  # transactions and operational expenses: more than this
KLIRING_WITHOUT_DATE = "wajib diisi bila status Kliring"  # tgl_bayar


async def validate(
    backend: BackendClient,
    token: str,
    template: Template,
    rows: Sequence[Row],
    errors: Iterable[RowError] = (),
) -> Validation:
    """Check rows for one import. `errors` are problems already found while reading the
    cells (normalize.BadValue); they win over anything found later for the same cell."""
    if len(rows) > MAX_ROWS:
        raise ValueError(f"at most {MAX_ROWS} rows per import, got {len(rows)}")
    wanted: set[Reference] = {f.reference for f in template.fields if f.reference}
    references = await load_references(backend, token, wanted)
    resolved, lookups, reference_errors = resolve_references(template, rows, references)
    found = merge(
        template, [*errors, *reference_errors, *check_rows(template, resolved, references)]
    )

    flagged = {error.row for error in found}
    clean = [row for row in resolved if row.number not in flagged]
    created = updated = None
    keys: tuple[str, ...] = ()
    if clean:
        result = await dry_run(backend, token, template, clean)
        if result.errors:
            found = merge(template, [*found, *result.errors])
        else:
            created, updated = result.created, result.updated
            if updated:
                keys = await existing_keys(backend, token, template, clean)
    return Validation(
        tuple(resolved),
        found,
        tuple(lookups),
        len(clean),
        created,
        updated,
        keys,
        references=references,
    )


def resolve_references(
    template: Template, rows: Iterable[Row], references: References
) -> tuple[list[Row], list[Lookup], list[RowError]]:
    """Put in the system's spelling of every name and code it has; report the rest."""
    columns: list[tuple[str, Reference]] = [
        (f.key, f.reference) for f in template.fields if f.reference
    ]
    matches: dict[tuple[str, str, tuple[str, ...]], Match] = {}
    seen: dict[tuple[str, str, Match], list[int]] = {}
    resolved: list[Row] = []
    errors: list[RowError] = []
    for row in rows:
        values = dict(row.values)
        months = row_months(values)
        for key, reference in columns:
            value = values.get(key)
            if not value:
                continue
            if (key, value, months) not in matches:
                matches[key, value, months] = references.match(reference, value, months)
            match = matches[key, value, months]
            seen.setdefault((key, value, match), []).append(row.number)
            if match.name is not None:
                values[key] = match.name
            else:
                message = not_found(reference, value, match.candidates)
                errors.append(RowError(row.number, key, message))
        resolved.append(Row(row.number, values, row.origin))

    lookups = [
        Lookup(key, value, match.status, match.name, match.candidates, tuple(numbers))
        for (key, value, match), numbers in seen.items()
        if match.status != "exact"
    ]
    return resolved, lookups, errors


def row_months(values: Values) -> tuple[str, ...]:
    """The billing months of an invoice row: they tell the periods of one contract apart when
    the file names the project by its title. Empty for the other templates."""
    months = _PERIOD_SPLIT.split(values.get("periode_tagihan") or "")
    return tuple(month for month in months if month)


def not_found(reference: Reference, value: str, candidates: tuple[Candidate, ...]) -> str:
    """The problem of a value the system does not have, with what it might have meant."""
    message = NOT_FOUND[reference].format(value)
    if not candidates:
        return message
    names = [f"'{c.name}'" for c in candidates]
    listed = names[0] if len(names) == 1 else f"{', '.join(names[:-1])} atau {names[-1]}"
    return f"{message}; mungkin maksudnya {listed}"


def check_rows(template: Template, rows: Sequence[Row], references: References) -> list[RowError]:
    rules = RULES[template.kind]
    errors = duplicates(template, rows)
    for row in rows:
        values = row.values
        for f in template.fields:
            if f.required and not values.get(f.key):
                errors.append(RowError(row.number, f.key, "wajib diisi"))
        errors.extend(RowError(row.number, f, m) for f, m in rules(values, references))
    return errors


def duplicates(template: Template, rows: Iterable[Row]) -> list[RowError]:
    """Rows whose No SP2K (projects) or No Invoice (invoices) an earlier row already has."""
    unique = UNIQUE.get(template.kind)
    if unique is None:
        return []
    key, compared = unique
    first: dict[str, int] = {}
    errors: list[RowError] = []
    for row in rows:
        if value := row.values.get(key):
            seen_at = first.setdefault(compared(value), row.number)
            if seen_at != row.number:
                message = f"duplikat dengan baris {seen_at} di file yang sama"
                errors.append(RowError(row.number, key, message))
    return errors


def merge(template: Template, errors: Iterable[RowError]) -> tuple[RowError, ...]:
    """One error per cell (the first one found), by row and then template column."""
    order = {key: i for i, key in enumerate(template.keys)}
    first: dict[tuple[int, str], RowError] = {}
    for error in errors:
        first.setdefault((error.row, error.field), error)
    return tuple(
        sorted(first.values(), key=lambda e: (e.row, order.get(e.field, len(order)), e.field))
    )


async def dry_run(
    backend: BackendClient, token: str, template: Template, rows: Iterable[Row]
) -> DryRun:
    """POST the rows to the import endpoint with ?dry_run=true. A 422 comes back as errors;
    any other failure raises BackendError."""
    try:
        data = await backend.post(
            f"/api{template.path}",
            token,
            json=import_body(template, rows),
            params={"dry_run": "true"},
        )
    except BackendError as exc:
        if exc.status_code == 422 and exc.errors:
            return DryRun(errors=row_errors(exc))
        raise
    return DryRun(created=int(data["created"]), updated=int(data["updated"]))


async def existing_keys(
    backend: BackendClient, token: str, template: Template, rows: Iterable[Row]
) -> tuple[str, ...]:
    """The keys of the rows that would update a record already in the system: projects by No
    SP2K (ignoring case, as the backend matches it), invoices by No Invoice (exactly). The dry
    run only counts them; the user is shown which ones before an upload overwrites them."""
    found: list[str] = []
    if template.kind == "projects":
        references = await load_references(backend, token, ["project"])
        for row in rows:
            entry = references.entry("project", row.values.get("no_sp2k") or "")
            if entry is not None:
                found.append(entry.name)
    elif template.kind == "invoices":
        data = await backend.get("/api/invoices", token, params={"all": "true"})
        known = {invoice["no_invoice"] for invoice in data["invoices"]}
        for row in rows:
            number = (row.values.get("no_invoice") or "").strip()
            if number in known:
                found.append(number)
    return tuple(dict.fromkeys(found))


def import_body(template: Template, rows: Iterable[Row]) -> dict[str, Any]:
    """The JSON of POST /api/<kind>/import: every template column as text, "" when empty, and
    the source row number, which the backend uses in its errors."""
    return {
        "rows": [
            {"row": r.number, **{k: r.values.get(k) or "" for k in template.keys}} for r in rows
        ]
    }


def row_errors(exc: BackendError) -> tuple[RowError, ...]:
    """The row errors of an import's 422."""
    return tuple(_row_error(error) for error in exc.errors)


def _row_error(error: dict[str, object]) -> RowError:
    row = error.get("row")
    return RowError(
        row if isinstance(row, int) else 0, str(error.get("field") or ""), str(error["message"])
    )


# The rules: (values, references) -> (field, message) for each problem.


def _projects(values: Values, references: References) -> Iterator[tuple[str, str]]:
    nilai = _amount(values.get("nilai_pekerjaan"))
    if nilai is not None and nilai <= 0:
        yield "nilai_pekerjaan", "harus lebih dari 0"
    mulai = _date(values.get("tanggal_mulai"))
    selesai = _date(values.get("tanggal_selesai"))
    perjanjian = _date(values.get("tanggal_perjanjian"))
    if mulai and selesai and selesai <= mulai:
        yield "tanggal_selesai", "harus setelah tanggal_mulai"
    if mulai and perjanjian and perjanjian > mulai:
        yield "tanggal_perjanjian", "tidak boleh setelah tanggal_mulai"


def _transactions(values: Values, references: References) -> Iterator[tuple[str, str]]:
    jumlah = _amount(values.get("jumlah_realisasi"))
    if jumlah is not None and jumlah <= MIN_EXPENSE:
        yield "jumlah_realisasi", "harus lebih dari 100.000"


def _cost_operations(values: Values, references: References) -> Iterator[tuple[str, str]]:
    jumlah = _amount(values.get("jumlah"))
    if jumlah is not None and jumlah <= MIN_EXPENSE:
        yield "jumlah", "harus lebih dari 100.000"


def _invoices(values: Values, references: References) -> Iterator[tuple[str, str]]:
    nilai = _amount(values.get("nilai"))
    if nilai is not None and nilai <= 0:
        yield "nilai", "harus lebih dari 0"

    months = _PERIOD_SPLIT.split(values.get("periode_tagihan") or "")
    months = [m for m in months if m]
    if values.get("metode_pembayaran") == "Kontrak" and len(months) > 1:
        yield "periode_tagihan", "harus tepat 1 bulan untuk metode Kontrak"
    project = references.entry("project", values.get("no_sp2k") or "")
    if project and project.months:
        start, end = project.months
        if outside := [m for m in months if not start <= m <= end]:
            listed = ", ".join(f"'{m}'" for m in outside)
            yield "periode_tagihan", f"{listed} di luar masa kontrak proyek ({start} s/d {end})"

    fee = _amount(values.get("manajemen_fee"))
    if fee is not None and fee < 0:
        yield "manajemen_fee", "tidak boleh negatif"
    elif fee is not None and nilai is not None and fee > nilai:
        yield "manajemen_fee", "tidak boleh melebihi nilai"

    status = values.get("status")
    if status == "Submit":
        if values.get("tgl_bayar"):
            yield "tgl_bayar", "harus kosong bila status Submit"
        if values.get("nilai_ppn") and _amount(values.get("nilai_ppn")) != 0:
            yield "nilai_ppn", "hanya diisi bila status Kliring"
        if values.get("nilai_penerimaan") or values.get("jenis_potongan"):
            yield "nilai_penerimaan", "hanya diisi bila status Kliring"
    elif status == "Kliring":
        yield from _kliring(values, nilai)


def _kliring(values: Values, nilai: Decimal | None) -> Iterator[tuple[str, str]]:
    tagihan = _date(values.get("tgl_tagihan"))
    bayar = _date(values.get("tgl_bayar"))
    if not values.get("tgl_bayar"):
        yield "tgl_bayar", KLIRING_WITHOUT_DATE
    elif tagihan and bayar and bayar <= tagihan:
        yield "tgl_bayar", "harus setelah tgl_tagihan"

    if nilai is None or nilai <= 0:
        return
    ppn = _amount(values.get("nilai_ppn")) if values.get("nilai_ppn") else inclusive_ppn(nilai)
    if ppn is None:
        return
    if ppn < 0:
        yield "nilai_ppn", "tidak boleh negatif"
        return
    if ppn > 0 and nilai >= PPN_THRESHOLD:
        yield "nilai_ppn", "hanya untuk tagihan di bawah Rp 10.000.000"
        return
    penerimaan = (
        _amount(values.get("nilai_penerimaan")) if values.get("nilai_penerimaan") else nilai - ppn
    )
    if penerimaan is None:
        return
    gap = _sen(nilai) - _sen(penerimaan) - _sen(ppn)  # the backend compares in sen
    if penerimaan < 0:
        yield "nilai_penerimaan", "tidak boleh negatif"
    elif gap < 0 and ppn > 0 and not values.get("nilai_ppn"):
        yield (
            "nilai_penerimaan",
            f"diisi tanpa PPN (PPN {ppn:.0f}); kosongkan atau kurangi PPN, "
            "atau isi nilai_ppn 0 bila tanpa PPN",
        )
    elif gap < 0:
        yield "nilai_penerimaan", "tidak boleh melebihi nilai"
    elif gap > 0 and not values.get("jenis_potongan"):
        yield "jenis_potongan", "wajib diisi bila nilai_penerimaan lebih kecil dari nilai"
    elif gap == 0 and values.get("jenis_potongan"):
        yield "jenis_potongan", "hanya diisi bila nilai_penerimaan lebih kecil dari nilai"


RULES = {
    "projects": _projects,
    "transactions": _transactions,
    "cost_operations": _cost_operations,
    "invoices": _invoices,
}

# The column that may appear once per file, and how the backend compares it: No SP2K ignoring
# case (it is matched that way to update a project), No Invoice exactly.
UNIQUE = {
    "projects": ("no_sp2k", lambda value: value.strip().lower()),
    "invoices": ("no_invoice", lambda value: value.strip()),
}

_PERIOD_SPLIT = re.compile(r"[,;\s]+")  # splitPeriods in invoice_import.go


def _amount(text: str | None) -> Decimal | None:
    if not text:
        return None
    try:
        value = Decimal(text)
    except InvalidOperation:
        return None
    return value if value.is_finite() else None


def _date(text: str | None) -> date | None:
    try:
        return date.fromisoformat(text or "")
    except ValueError:
        return None


def _sen(value: Decimal) -> int:
    """math.Round(v * 100) in Go: halves away from zero."""
    return int((value * 100).quantize(Decimal(1), rounding=ROUND_HALF_UP))
