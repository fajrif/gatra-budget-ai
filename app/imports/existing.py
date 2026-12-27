"""Rows whose invoice may already be in the system, and the running numbers of new ones.

An invoice is recognised by its No Invoice. When the file has none and the mapping makes one
({urut}), a second upload of the same bill would simply get the next number and be stored
twice. Such a row is therefore compared by project and billing months. What to do with a match
is the user's choice (Mapping.existing); without it the mapping is refused, with the counts.
"""

from collections.abc import Mapping as Dict
from dataclasses import dataclass
from typing import Any

from app.clients.backend import BackendClient
from app.excel.mapping import Mapped, Mapping, MappingError, Skipped, number
from app.excel.references import load_references
from app.excel.templates import Template
from app.excel.validate import Row, row_months

# Computed or left out by the mapping: an update keeps what the system has instead.
_KEPT = ("nama_invoice", "tgl_tagihan", "manajemen_fee", "description")

type Known = dict[tuple[str, tuple[str, ...]], list[Dict[str, Any]]]


@dataclass(frozen=True)
class Settled:
    rows: list[Row]
    skipped: list[Skipped]


async def settle(
    backend: BackendClient,
    token: str,
    template: Template,
    mapping: Mapping,
    mapped: Mapped,
    *,
    ask: bool,
) -> Settled:
    """The mapped rows with their running numbers, after the rows already in the system were
    left out or given the number they have there. ask: refuse when the user has not said what
    to do with those; a sample file is never uploaded, and nobody is there to ask. Raises
    MappingError, BackendError."""
    numbered = [rule for rule in mapping.fields if rule.numbered]
    if not numbered:
        return Settled(mapped.rows, mapped.skipped)
    rows, skipped = mapped.rows, mapped.skipped
    taken: list[str] = []
    if template.kind == "invoices":
        invoices = (await backend.get("/api/invoices", token, params={"all": "true"}))["invoices"]
        taken = [invoice["no_invoice"] for invoice in invoices]
        if (ask or mapping.existing) and any(rule.key == "no_invoice" for rule in numbered):
            known = _by_project_and_months(invoices)
            rows, left_out = await _match(backend, token, mapping, rows, known)
            skipped = [*skipped, *left_out]
    elif template.kind == "projects":
        projects = (await backend.get("/api/projects", token, params={"all": "true"}))["projects"]
        if (ask or mapping.existing) and any(rule.key == "no_sp2k" for rule in numbered):
            rows, left_out = await _match_projects(backend, token, mapping, rows)
            skipped = [*skipped, *left_out]
        taken = [p[key] for p in projects for key in ("no_sp2k", "no_perjanjian") if p.get(key)]
    return Settled(number(rows, taken), skipped)


def _by_project_and_months(invoices: list[dict[str, Any]]) -> Known:
    known: Known = {}
    for invoice in invoices:
        code = (invoice.get("project") or {}).get("no_sp2k")
        months = invoice.get("periode_tagihan")
        if code and months:
            known.setdefault((code, tuple(sorted(months))), []).append(invoice)
    return known


async def _match(
    backend: BackendClient, token: str, mapping: Mapping, rows: list[Row], known: Known
) -> tuple[list[Row], list[Skipped]]:
    references = await load_references(backend, token, ["project"])
    matched: dict[int, list[Dict[str, Any]]] = {}
    for row in rows:
        named, months = row.values.get("no_sp2k"), row_months(row.values)
        if not named or not months:
            continue
        code = references.match("project", named, months).name
        if code and (found := known.get((code, months))):
            matched[row.number] = found
    if not matched or mapping.existing == "new":
        return rows, []
    if mapping.existing is None:
        submit = sum(1 for found in matched.values() if found[0].get("status") == "Submit")
        raise MappingError(
            f"{len(matched)} dari {len(rows)} baris sudah punya invoice di sistem untuk proyek "
            f"dan periode yang sama ({submit} masih Submit). Belum ada yang dipetakan. Berhenti "
            "di sini dan tanyakan ke user, jangan memilih sendiri: dilewati (existing: skip), "
            "yang masih Submit diperbarui (update), atau tetap dibuat invoice baru (new)."
        )

    kept: list[Row] = []
    skipped: list[Skipped] = []
    computed = {rule.key for rule in mapping.fields if rule.computed}
    mapped_keys = {rule.key for rule in mapping.fields}
    for row in rows:
        found = matched.get(row.number)
        if found is None:
            kept.append(row)
            continue
        numbers = ", ".join(str(invoice["no_invoice"]) for invoice in found)
        if mapping.existing == "skip":
            reason = f"sudah ada di sistem: {numbers}"
        elif len(found) > 1:
            reason = f"ada beberapa invoice di sistem, perbarui sendiri: {numbers}"
        elif found[0].get("status") != "Submit":
            reason = f"sudah Kliring di sistem: {numbers}"
        else:
            values = dict(row.values) | {"no_invoice": found[0]["no_invoice"]}
            for key in _KEPT:
                if key in computed or key not in mapped_keys:
                    value = found[0].get(key)
                    values[key] = None if value in (None, "", 0) else str(value)[: _limit(key)]
            kept.append(Row(row.number, values, row.origin))
            continue
        skipped.append(Skipped(row.number, reason, row.origin))
    return kept, skipped


async def _match_projects(
    backend: BackendClient, token: str, mapping: Mapping, rows: list[Row]
) -> tuple[list[Row], list[Skipped]]:
    """New projects whose title the system already has for some of the same months."""
    references = await load_references(backend, token, ["project"])
    found: dict[int, str] = {}
    for row in rows:
        title = row.values.get("judul_pekerjaan") or ""
        start = (row.values.get("tanggal_mulai") or "")[:7]
        end = (row.values.get("tanggal_selesai") or "")[:7]
        for entry in references.titled(title):
            if start and end and entry.months and entry.months[0] <= end:
                if start <= entry.months[1]:
                    found[row.number] = entry.name
    if not found or mapping.existing == "new":
        return rows, []
    if mapping.existing != "skip":
        raise MappingError(
            f"{len(found)} dari {len(rows)} proyek sudah ada di sistem dengan judul dan masa "
            "kontrak yang sama. Belum ada yang dipetakan. Berhenti di sini dan tanyakan ke user, "
            "jangan memilih sendiri: dilewati (existing: skip) atau tetap dibuat proyek baru (new)."
        )
    skipped = [
        Skipped(row.number, f"sudah ada di sistem: {found[row.number]}", row.origin)
        for row in rows
        if row.number in found
    ]
    return [row for row in rows if row.number not in found], skipped


def _limit(key: str) -> int | None:
    return 10 if key == "tgl_tagihan" else None  # YYYY-MM-DD, whatever time follows
