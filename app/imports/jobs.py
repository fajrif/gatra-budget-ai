"""Import jobs: a source sheet mapped to a template, its rows, and their check.

apply_mapping creates them, one per 1000 rows (the backend's limit per import); patch_rows
corrects one. Both check every row again (validate.py, the backend's dry run included) and the
result is shown as a "Hasil Mapping" card. A job only ever touches the AI database: uploading it
is the user's own action (the confirm button), never the model's.

The rows are stored as the mapping produced them, before names are matched to the system, so a
corrected value is matched again like any other. A cell that could not be read keeps its
problem (stored with the row) until it is corrected.

Every check also writes the job's rows as an import template file (writer.py), the card's
"Unduh Excel": one file per job, written again after each correction, every row in it with the
cells that still have a problem marked.

Stored JSON:
- mapping: {"rule": Mapping, "source_filename", "part", "parts", "shown": [MappingShown]}
- rows: [{"row", "values": {key: text | None}, "errors": {key: message}}]
- validation: {"issues", "lookups", "checked", "created", "updated", "updated_keys",
  "preview_rows", "total_amount", "skipped", "applied_fixes", "output_file": FileRef}
"""

import hashlib
import uuid
from collections.abc import Iterable, Sequence
from dataclasses import asdict, dataclass
from decimal import Decimal, InvalidOperation
from pathlib import PurePath
from typing import Any, cast

import anyio
from sqlalchemy.ext.asyncio import AsyncSession

from app.clients.backend import BackendClient
from app.core.security import CurrentUser
from app.excel.mapping import Mapped, Mapping, MappingError, apply, check, placeholders, read
from app.excel.normalize import BadValue
from app.excel.reader import Sheet
from app.excel.templates import MAX_ROWS, TEMPLATES, ImportKind, Reference, Template
from app.excel.validate import Row, RowError, Validation, duplicates, validate
from app.excel.writer import XLSX_MIME, write_template
from app.files.storage import FileStore, output_path
from app.models import ImportJob, StoredFile
from app.schemas.files import FileRef
from app.schemas.import_job import AppliedFix, DryRunOut, ImportJobOut, MappingShown, TableColumn

PREVIEW_ROWS = 5
SOURCE_NAME = 200  # characters of the source file's name kept in the output's name
MAX_ISSUES = 50  # listed on the card; issue_count gives the rest
FROZEN = ("committing", "committed")  # an uploaded job is never changed again

AMOUNT: dict[ImportKind, str] = {
    "projects": "nilai_pekerjaan",
    "transactions": "jumlah_realisasi",
    "cost_operations": "jumlah",
    "invoices": "nilai",
}
PREVIEW: dict[ImportKind, list[TableColumn]] = {
    "projects": [
        TableColumn(key="no_sp2k", label="No SP2K", type="text"),
        TableColumn(key="judul_pekerjaan", label="Judul Pekerjaan", type="text"),
        TableColumn(key="tanggal_mulai", label="Mulai", type="date"),
        TableColumn(key="tanggal_selesai", label="Selesai", type="date"),
        TableColumn(key="nilai_pekerjaan", label="Nilai (Rp)", type="currency"),
    ],
    "transactions": [
        TableColumn(key="no_sp2k", label="No SP2K", type="text"),
        TableColumn(key="cost_type", label="Jenis Biaya", type="text"),
        TableColumn(key="tanggal_transaksi", label="Tanggal", type="date"),
        TableColumn(key="jumlah_realisasi", label="Jumlah (Rp)", type="currency"),
        TableColumn(key="deskripsi_realisasi", label="Deskripsi", type="text"),
    ],
    "cost_operations": [
        TableColumn(key="operational_cost_type", label="Jenis Beban", type="text"),
        TableColumn(key="tanggal_transaksi", label="Tanggal", type="date"),
        TableColumn(key="jumlah", label="Jumlah (Rp)", type="currency"),
        TableColumn(key="deskripsi", label="Deskripsi", type="text"),
    ],
    "invoices": [
        TableColumn(key="no_invoice", label="No Invoice", type="text"),
        TableColumn(key="no_sp2k", label="No SP2K", type="text"),
        TableColumn(key="tgl_tagihan", label="Tgl Tagihan", type="date"),
        TableColumn(key="periode_tagihan", label="Periode", type="month"),
        TableColumn(key="status", label="Status", type="text"),
        TableColumn(key="nilai", label="Nilai (Rp)", type="currency"),
    ],
}
MATCHED: dict[Reference, str] = {
    "project": "dicocokkan ke data proyek",
    "client": "dicocokkan ke master klien",
    "contract_type": "dicocokkan ke master jenis kontrak",
    "project_group": "dicocokkan ke master group proyek",
    "cost_type": "dicocokkan ke master jenis biaya",
    "operational_cost_type": "dicocokkan ke master jenis beban operasional",
    "deduction_type": "dicocokkan ke master potongan",
}


class JobError(Exception):
    """A job cannot be changed as asked; the message says why."""


@dataclass(frozen=True)
class Patch:
    row: int
    field: str
    value: str  # "" empties the cell


@dataclass(frozen=True)
class Replacement:
    """Every row whose field holds value (ignoring case and spacing) gets new_value."""

    field: str
    value: str
    new_value: str


async def create_jobs(
    session: AsyncSession,
    store: FileStore,
    backend: BackendClient,
    user: CurrentUser,
    conversation_id: uuid.UUID,
    source: StoredFile,
    sheet: Sheet,
    template: Template,
    mapping: Mapping,
) -> list[tuple[ImportJob, Validation]]:
    """Map the sheet, check its rows and store them as jobs (raises MappingError)."""
    check(template, mapping)
    mapped = apply(sheet, template, mapping)
    if not mapped.rows:
        raise MappingError(f"Tidak ada baris data di sheet {sheet.name} dengan mapping ini")
    rule = mapping.model_copy(update={"sheet": sheet.name}).model_dump(mode="json")
    shown = [item.model_dump() for item in shown_mapping(template, mapping, mapped)]

    parts = [mapped.rows[i : i + MAX_ROWS] for i in range(0, len(mapped.rows), MAX_ROWS)]
    errors = list(mapped.errors)
    if len(parts) > 1:
        # A No SP2K or No Invoice already in an earlier part: the check of one part cannot
        # see it, so it is kept as a problem of the cell, like a value that could not be read.
        within = {(e.row, e.field) for part in parts for e in duplicates(template, part)}
        errors += [e for e in duplicates(template, mapped.rows) if (e.row, e.field) not in within]

    created: list[tuple[ImportJob, Validation]] = []
    for index, part in enumerate(parts):
        numbers = {row.number for row in part}
        last = part[-1].number if index < len(parts) - 1 else None
        start = parts[index - 1][-1].number if index else 0
        skipped = [s for s in mapped.skipped if start < s.row and (last is None or s.row < last)]
        job = ImportJob(
            id=uuid.uuid4(),
            user_id=user.user_id,
            conversation_id=conversation_id,
            source_file_id=source.id,
            kind=template.kind,
            status="validated",
            mapping={
                "rule": rule,
                "source_filename": source.filename,
                "part": index + 1,
                "parts": len(parts),
                "shown": shown,
            },
            rows=_stored(part, [e for e in errors if e.row in numbers]),
        )
        validation, report = await _check(backend, user.token, template, job.rows)
        job.validation = report | {"skipped": [asdict(s) for s in skipped], "applied_fixes": []}
        created.append((job, validation))
    # Every part is checked: only now are files written and anything stored.
    outputs: list[tuple[StoredFile, bool]] = []
    try:
        for job, validation in created:
            outputs.append(await _write(store, session, job, template, validation))
        session.add_all(stored for stored, _ in outputs)
        await session.flush()  # the files first: a job refers to its file
        for (job, _), (stored, _) in zip(created, outputs, strict=True):
            _attach(job, stored)
        session.add_all(job for job, _ in created)
        await session.commit()
    except BaseException:
        for stored, _ in outputs:
            store.delete(stored.storage_path)
        raise
    return created


async def patch_job(
    session: AsyncSession,
    store: FileStore,
    backend: BackendClient,
    user: CurrentUser,
    job: ImportJob,
    patches: Sequence[Patch] = (),
    replacements: Sequence[Replacement] = (),
    removals: Iterable[int] = (),
) -> tuple[Validation, list[AppliedFix]]:
    """Correct cells, replace a value in every row that has it, or leave rows out; then check
    the job again. Nothing is changed when any part of it cannot be done (raises JobError)."""
    if job.status in FROZEN:
        raise JobError("Job ini sudah diupload, jadi tidak bisa diubah lagi.")
    template = TEMPLATES[kind_of(job)]
    mapping = Mapping.model_validate(job.mapping["rule"])
    items = {
        item["row"]: {
            "row": item["row"],
            "values": dict(item["values"]),
            "errors": dict(item["errors"]),
        }
        for item in job.rows
    }
    changes: dict[int, list[str]] = {}
    fixes: list[AppliedFix] = []
    for patch in patches:
        item = items.get(patch.row)
        if item is None:
            raise JobError(f"Baris {patch.row} tidak ada di job ini")
        value = _read(template, mapping, patch.field, patch.value)
        item["values"][patch.field] = value
        item["errors"].pop(patch.field, None)
        changes.setdefault(patch.row, []).append(f"{patch.field} → {value or 'dikosongkan'}")
    for change in replacements:
        value = _read(template, mapping, change.field, change.new_value)
        wanted = _fold(change.value)
        matched = [i for i in items.values() if _fold(i["values"].get(change.field)) == wanted]
        if not matched:
            raise JobError(f"Tidak ada baris dengan {change.field} '{change.value}'")
        for item in matched:
            item["values"][change.field] = value
            item["errors"].pop(change.field, None)
        rows = f" ({len(matched)} baris)" if len(matched) > 1 else ""
        description = f"{change.field} '{change.value}' → {value or 'dikosongkan'}{rows}"
        fixes.append(AppliedFix(row=matched[0]["row"], description=description))
    for number in removals:
        if items.pop(number, None) is None:
            raise JobError(f"Baris {number} tidak ada di job ini")
        fixes.append(AppliedFix(row=number, description="dikeluarkan dari import"))
    if not items:
        raise JobError("Semua baris dikeluarkan: tidak ada yang tersisa untuk diimport")
    patched = [AppliedFix(row=row, description=", ".join(t)) for row, t in changes.items()]
    fixes = patched + fixes
    rows = sorted(items.values(), key=lambda item: item["row"])

    validation, report = await _check(backend, user.token, template, rows)
    kept = job.validation
    applied = [*kept.get("applied_fixes", []), *(fix.model_dump() for fix in fixes)]
    stored, new = await _write(store, session, job, template, validation)
    try:
        if new:
            session.add(stored)
            await session.flush()
        job.rows = rows
        job.validation = report | {"skipped": kept.get("skipped", []), "applied_fixes": applied}
        job.status = "validated"
        _attach(job, stored)
        await session.commit()
    except BaseException:
        if new:
            store.delete(stored.storage_path)
        raise
    return validation, fixes


def kind_of(job: ImportJob) -> ImportKind:
    """The job's template kind (the table's check constraint allows only these four)."""
    return cast(ImportKind, job.kind)


def job_out(job: ImportJob) -> ImportJobOut:
    """The job as the card shows it."""
    report = job.validation
    issues = report["issues"]
    dry_run = None
    if report["created"] is not None:
        dry_run = DryRunOut(
            created=report["created"],
            updated=report["updated"],
            updated_keys=report["updated_keys"],
        )
    return ImportJobOut.model_validate(
        {
            "id": job.id,
            "kind": job.kind,
            "status": job.status,
            "source_filename": job.mapping["source_filename"],
            "sheet": job.mapping["rule"]["sheet"],
            "total_rows": len(job.rows),
            "mapping": job.mapping["shown"],
            "preview_columns": PREVIEW[kind_of(job)],
            "preview_rows": report["preview_rows"],
            "issues": issues[:MAX_ISSUES],
            "issue_count": len(issues),
            "issue_rows": len({issue["row"] for issue in issues}),
            "applied_fixes": report["applied_fixes"],
            "dry_run": dry_run,
            "total_amount": report["total_amount"],
            "output_file": report.get("output_file"),
        }
    )


def output_filename(template: Template, source_filename: str, part: int, parts: int) -> str:
    """ "Template-Import-Invoice-Rekap Tagihan.xlsx"; a source already named after the
    template keeps its name. A split source gets "-bagian-2" per part."""
    prefix = PurePath(template.filename).stem
    source = PurePath(source_filename).stem[:SOURCE_NAME]
    name = source if source.casefold().startswith(prefix.casefold()) else f"{prefix}-{source}"
    if parts > 1:
        name += f"-bagian-{part}"
    return f"{name}.xlsx"


async def _write(
    store: FileStore,
    session: AsyncSession,
    job: ImportJob,
    template: Template,
    validation: Validation,
) -> tuple[StoredFile, bool]:
    """Write the checked rows as the job's file, replacing the one it had; the file and
    whether it is new (to be added to the session)."""
    if validation.references is None:
        raise ValueError("validate() returns the references it matched the rows to")
    written = await anyio.to_thread.run_sync(
        write_template, template, validation.rows, validation.errors, validation.references
    )
    data = written.data
    stored = None
    if job.output_file_id is not None:
        stored = await session.get(StoredFile, job.output_file_id)
    new = stored is None
    if stored is None:
        file_id = uuid.uuid4()
        mapping = job.mapping
        stored = StoredFile(
            id=file_id,
            user_id=job.user_id,
            conversation_id=job.conversation_id,
            kind="output",
            filename=output_filename(
                template, mapping["source_filename"], mapping["part"], mapping["parts"]
            ),
            content_type=XLSX_MIME,
            sheet_count=written.sheet_count,
            storage_path=output_path(job.user_id, file_id),
        )
    stored.sheet_count = written.sheet_count
    stored.size_bytes = len(data)
    stored.sha256 = hashlib.sha256(data).hexdigest()
    stored.expires_at = store.expires_at()
    await anyio.to_thread.run_sync(store.write, stored.storage_path, data)
    return stored, new


def _attach(job: ImportJob, stored: StoredFile) -> None:
    job.output_file_id = stored.id
    job.validation = job.validation | {"output_file": FileRef.of(stored).model_dump(mode="json")}


def shown_mapping(template: Template, mapping: Mapping, mapped: Mapped) -> list[MappingShown]:
    """Where each mapped template column comes from, in template order, with a note on how
    its values were read: an example, the value_map, or the master data it is matched to."""
    rules = {rule.key: rule for rule in mapping.fields}
    fill = set(mapping.fill_down)
    shown: list[MappingShown] = []
    for target in template.fields:
        rule = rules.get(target.key)
        if rule is None:
            continue
        source: str | None = None
        notes: list[str] = []
        if rule.column is not None:
            name = mapped.names.get(rule.column)
            source = f"{name} ({rule.column})" if name else f"Kolom {rule.column}"
        elif rule.format is not None:
            source = placeholders(rule.format, lambda letter: mapped.names.get(letter, letter))
        else:
            notes.append(f"“{rule.constant}” untuk semua baris")
        if rule.value_map:
            pairs = [f"{k} → {v or 'kosong'}" for k, v in list(rule.value_map.items())[:3]]
            more = len(rule.value_map) - len(pairs)
            notes.append(", ".join(pairs) + (f", +{more} lainnya" if more > 0 else ""))
        elif target.key in mapped.examples:
            written, value = mapped.examples[target.key]
            notes.append(f"“{written}” → {value}")
        if target.reference and rule.constant is None:
            notes.append(MATCHED[target.reference])
        if fill & set(rule.letters()):
            notes.append("sel kosong memakai nilai di atasnya")
        shown.append(MappingShown(source=source, target=target.key, note="; ".join(notes) or None))
    return shown


async def _check(
    backend: BackendClient, token: str, template: Template, stored: list[dict[str, Any]]
) -> tuple[Validation, dict[str, Any]]:
    """Validate the stored rows; the result and what of it is stored with the job."""
    rows = [Row(item["row"], dict(item["values"])) for item in stored]
    errors = [
        RowError(item["row"], key, message)
        for item in stored
        for key, message in item["errors"].items()
    ]
    validation = await validate(backend, token, template, rows, errors)
    amount = AMOUNT[template.kind]
    amounts = [_decimal(row.values.get(amount)) for row in validation.rows]
    report = {
        "issues": [asdict(error) | {"fix": None} for error in validation.errors],
        "lookups": [asdict(lookup) for lookup in validation.lookups],
        "checked": validation.checked,
        "created": validation.created,
        "updated": validation.updated,
        "updated_keys": list(validation.updated_keys),
        "preview_rows": _preview(template, validation.rows[:PREVIEW_ROWS]),
        "total_amount": float(sum(a for a in amounts if a is not None)),
    }
    return validation, report


def _preview(template: Template, rows: Iterable[Row]) -> list[dict[str, Any]]:
    columns = PREVIEW[template.kind]
    preview = []
    for row in rows:
        item: dict[str, Any] = {"row": row.number}
        for column in columns:
            value = row.values.get(column.key)
            number = _decimal(value) if column.type == "currency" else None
            item[column.key] = float(number) if number is not None else value
        preview.append(item)
    return preview


def _stored(rows: Iterable[Row], errors: Iterable[RowError]) -> list[dict[str, Any]]:
    problems: dict[int, dict[str, str]] = {}
    for error in errors:
        problems.setdefault(error.row, {}).setdefault(error.field, error.message)
    return [
        {"row": row.number, "values": row.values, "errors": problems.get(row.number, {})}
        for row in rows
    ]


def _read(template: Template, mapping: Mapping, key: str, value: str) -> str | None:
    if key not in template.keys:
        raise JobError(f"Kolom {key} tidak ada di template {template.kind}")
    try:
        return read(template.field(key), value.strip() or None, None, mapping)
    except BadValue as exc:
        raise JobError(f"{key}: {exc}") from None


def _decimal(text: str | None) -> Decimal | None:
    try:
        value = Decimal(text or "")
    except InvalidOperation:
        return None
    return value if value.is_finite() else None


def _fold(text: str | None) -> str:
    return " ".join((text or "").split()).casefold()
