"""Import jobs: a source sheet mapped to a template, its rows, and their check.

apply_mapping creates them, one per 1000 rows (the backend's limit per import); patch_rows
corrects one, and so does a fix button on the card (fixes.py). Each checks every row again
(validate.py, the backend's dry run included) and the result is shown as a "Hasil Mapping"
card. Uploading is the user's own action, the card's confirm button (begin_commit and
commit_job), never the model's: the only place where rows are imported for real.

Status: validated (checked, maybe with problems) -> committing -> committed, or failed when the
backend refused the upload or did not answer; a failed job can be corrected and uploaded again.
committing and committed jobs are never changed again.

The model does not see what the user does on the card. Each such action leaves a note on the
job; the next chat turn takes the notes and puts them in front of the user's message.

The rows are stored as the mapping produced them, before names are matched to the system, so a
corrected value is matched again like any other. A cell that could not be read keeps its
problem (stored with the row) until it is corrected.

Every check also writes the job's rows as an import template file (writer.py), the card's
"Unduh Excel": one file per job, written again after each correction, every row in it with the
cells that still have a problem marked.

Stored JSON:
- mapping: {"rule": Mapping, "source_filename", "part", "parts", "shown": [MappingShown],
  "headers": [{"column", "name"}] (the header row, for saving it as a template),
  "template_name": the model's name for the format (apply_mapping), saved under it after the
  upload (mappings.auto_save),
  "template": {"id", "name", "differences", "origin", "constants"} (the template mapping it
  was made with, or saved as)}
- rows: [{"row", "values": {key: text | None}, "errors": {key: message}}], plus "origin" for
  the rows of a wide sheet ("baris 3, Juli 2024"): their "row" is not a row of the sheet
- validation: {"issues", "lookups", "checked", "created", "updated", "updated_keys",
  "preview_rows", "total_amount", "skipped", "applied_fixes", "output_file": FileRef,
  "notes": [note for the model]}
- result: committed {"created", "updated", "committed_at", "committed_by"}; failed
  {"errors": [RowError]} (rejected) or {"unknown": true} (no answer)
"""

import hashlib
import uuid
from collections.abc import Iterable, Sequence
from dataclasses import asdict, dataclass
from datetime import UTC, datetime
from decimal import Decimal, InvalidOperation
from enum import StrEnum
from pathlib import PurePath
from typing import Any, cast

import anyio
from sqlalchemy import update
from sqlalchemy.ext.asyncio import AsyncSession

from app.clients.backend import BackendClient, BackendError, BackendUnavailable
from app.core.security import CurrentUser
from app.excel.blocks import block_name
from app.excel.inspect import column_index, column_letter
from app.excel.mapping import (
    DateFrom,
    Mapped,
    Mapping,
    MappingError,
    apply,
    check,
    placeholders,
    read,
)
from app.excel.normalize import BadValue
from app.excel.reader import Sheet
from app.excel.templates import MAX_ROWS, TEMPLATES, ImportKind, Reference, Template
from app.excel.validate import (
    Row,
    RowError,
    Validation,
    duplicates,
    import_body,
    row_errors,
    validate,
)
from app.excel.writer import XLSX_MIME, write_template
from app.files.storage import FileStore, output_path
from app.imports.existing import settle
from app.imports.fixes import find_fixes
from app.models import ImportJob, StoredFile
from app.repositories import import_jobs
from app.schemas.files import FileRef
from app.schemas.import_job import AppliedFix, DryRunOut, ImportJobOut, MappingShown, TableColumn

PREVIEW_ROWS = 5
SOURCE_NAME = 200  # characters of the source file's name kept in the output's name
MAX_ISSUES = 50  # listed on the card; issue_count gives the rest
MAX_NOTED = 20  # rejected rows in a note for the model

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


class JobConflict(JobError):
    """The job's status does not allow it: uploaded, being uploaded, or rows still to fix."""


class Outcome(StrEnum):
    """How an upload ended."""

    COMMITTED = "committed"  # imported
    CHANGED = "changed"  # the check again differs from the card the user confirmed: not sent
    REJECTED = "rejected"  # the backend refused the rows (422): nothing saved
    UNKNOWN = "unknown"  # no answer: the rows may or may not have been saved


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
    conversation_id: uuid.UUID | None,
    source: StoredFile,
    sheet: Sheet,
    template: Template,
    mapping: Mapping,
    template_ref: dict[str, Any] | None = None,
    template_name: str | None = None,
) -> list[tuple[ImportJob, Validation]]:
    """Map the sheet, check its rows and store them as jobs (raises MappingError).
    conversation_id None: a sample file of the master page's Upload Template, in no chat.
    template_ref: the template mapping it was made with; template_name: the model's name
    for the format, to save it under once uploaded."""
    check(template, mapping)
    mapped = apply(sheet, template, mapping)
    if not mapped.rows:
        raise MappingError(f"Tidak ada baris data di sheet {sheet.name} dengan mapping ini")
    settled = await settle(
        backend, user.token, template, mapping, mapped, ask=conversation_id is not None
    )
    if not settled.rows:
        raise MappingError("Semua baris file ini sudah ada di sistem: tidak ada yang diimport")
    rule = mapping.model_copy(update={"sheet": sheet.name}).model_dump(mode="json")
    shown = [item.model_dump() for item in shown_mapping(template, mapping, mapped)]
    headers = [{"column": letter, "name": name} for letter, name in mapped.names.items()]

    parts = [settled.rows[i : i + MAX_ROWS] for i in range(0, len(settled.rows), MAX_ROWS)]
    errors = list(mapped.errors)
    if len(parts) > 1:
        # A No SP2K or No Invoice already in an earlier part: the check of one part cannot
        # see it, so it is kept as a problem of the cell, like a value that could not be read.
        within = {(e.row, e.field) for part in parts for e in duplicates(template, part)}
        errors += [e for e in duplicates(template, settled.rows) if (e.row, e.field) not in within]

    created: list[tuple[ImportJob, Validation]] = []
    for index, part in enumerate(parts):
        numbers = {row.number for row in part}
        last = part[-1].number if index < len(parts) - 1 else None
        start = parts[index - 1][-1].number if index else 0
        skipped = [s for s in settled.skipped if start < s.row and (last is None or s.row < last)]
        if (
            mapping.blocks is not None and not mapping.blocks.once
        ):  # sheet rows and row numbers differ: all on the first
            skipped = settled.skipped if index == 0 else []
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
                "headers": headers,
            }
            | ({"template": template_ref} if template_ref else {})
            | ({"template_name": template_name} if template_name else {}),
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
    *,
    from_card: bool = False,
) -> tuple[Validation, list[AppliedFix]]:
    """Correct cells, replace a value in every row that has it, or leave rows out; then check
    the job again. Nothing is changed when any part of it cannot be done (raises JobError).
    from_card: the user pressed a fix button, so the model is told at its next turn."""
    try:
        _check_not_frozen(job)
        template = TEMPLATES[kind_of(job)]
        rows, fixes = _patched(template, job, patches, replacements, removals)
        validation, report = await _check(backend, user.token, template, rows)
    except (JobError, BackendError):
        # Nothing was changed; end the transaction all the same. It holds the job's row lock
        # (import_jobs.get_in_conversation), which a chat turn would keep until its end.
        await session.commit()
        raise
    note = None
    if from_card:
        changed = [f"baris {fix.row}: {fix.description}" for fix in fixes]
        note = ("diperbaiki user lewat tombol di kartu", {"perubahan": changed})
    await _save_check(session, store, job, template, validation, report, rows, fixes, note)
    return validation, fixes


def _patched(
    template: Template,
    job: ImportJob,
    patches: Sequence[Patch],
    replacements: Sequence[Replacement],
    removals: Iterable[int],
) -> tuple[list[dict[str, Any]], list[AppliedFix]]:
    """The job's rows with the changes made, and what was changed (raises JobError)."""
    mapping = Mapping.model_validate(job.mapping["rule"])
    items = {
        item["row"]: {
            "row": item["row"],
            "values": dict(item["values"]),
            "errors": dict(item["errors"]),
        }
        | ({"origin": item["origin"]} if "origin" in item else {})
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
    return sorted(items.values(), key=lambda item: item["row"]), fixes


async def begin_commit(session: AsyncSession, job: ImportJob) -> str:
    """Mark the job as being uploaded; its status before. The caller holds the job's row lock
    (import_jobs.get_owned), so of two clicks on the button only one gets past this."""
    _check_not_frozen(job)
    report = job.validation
    if report["issues"] or report["created"] is None:
        raise JobConflict(
            "Masih ada baris yang perlu diperbaiki. Upload setelah semua baris lolos."
        )
    previous = job.status
    job.status = "committing"
    await session.commit()
    return previous


async def commit_job(
    session: AsyncSession,
    store: FileStore,
    backend: BackendClient,
    user: CurrentUser,
    job: ImportJob,
    previous: str,
) -> Outcome:
    """Upload a job after begin_commit: check it again, then import its rows for real.

    The check runs again because time has passed since the user saw the card: the master data
    may have changed, or a record the rows would create may now exist and would be overwritten.
    When the result differs from what the card showed, nothing is sent; the card is updated
    instead (CHANGED) and the user looks again. The backend imports all rows or none. Raises
    BackendError when the check or the import failed without importing anything; the job is
    then as it was."""
    template = TEMPLATES[kind_of(job)]
    shown = job.validation
    try:
        validation, report = await _check(backend, user.token, template, job.rows)
        if not validation.ok or _counts(report) != _counts(shown):
            note = ("upload dibatalkan: cek ulang berbeda dari kartu yang dilihat user", {})
            await _save_check(session, store, job, template, validation, report, note=note)
            return Outcome.CHANGED
        # Read before the import: once it answers, nothing may be awaited before the result
        # is stored (a cancelled request would leave the job "committing", though imported).
        uploader = await user_name(backend, user)
    except BaseException:
        await _set_status(session, job, previous)
        raise

    try:
        data = await backend.post(
            f"/api{template.path}", user.token, json=import_body(template, validation.rows)
        )
    except BackendUnavailable:
        await _unknown(session, job, template)
        return Outcome.UNKNOWN
    except BackendError as exc:
        if exc.status_code != 422 or not exc.errors:
            await _set_status(session, job, previous)  # it answered: nothing was saved
            raise
        rejected = row_errors(exc)
        job.status = "failed"
        job.result = {"errors": [asdict(error) for error in rejected]}
        problems = [
            {"baris": e.row, "kolom": e.field, "pesan": e.message} for e in rejected[:MAX_NOTED]
        ]
        add_note(job, "upload ditolak sistem, tidak ada yang disimpan", {"masalah": problems})
        await _commit_shielded(session)
        return Outcome.REJECTED
    except BaseException:  # cancelled while waiting for the answer
        await _unknown(session, job, template)
        raise

    now = datetime.now(UTC)
    created, updated = int(data["created"]), int(data["updated"])
    job.status = "committed"
    job.committed_at = now
    job.result = {
        "created": created,
        "updated": updated,
        "committed_at": now.isoformat(),
        "committed_by": uploader,
    }
    add_note(job, "diupload user ke sistem", {"dibuat": created, "diperbarui": updated})
    await _commit_shielded(session)
    return Outcome.COMMITTED


async def take_notes(session: AsyncSession, conversation_id: uuid.UUID) -> list[dict[str, Any]]:
    """What the user did on the conversation's cards since the model last saw its jobs, taken
    off the jobs. The caller puts it in front of the user's next message and commits both."""
    notes: list[dict[str, Any]] = []
    for job in await import_jobs.with_notes(session, conversation_id):
        notes += job.validation["notes"]
        job.validation = {k: v for k, v in job.validation.items() if k != "notes"}
    return notes


async def refresh_cards(
    session: AsyncSession,
    user_id: uuid.UUID,
    conversation_id: uuid.UUID,
    messages: list[dict[str, Any]],
) -> list[dict[str, Any]]:
    """The shown messages with every card showing its job as it is now. A card is stored as
    the job was when the answer was written, but a fix button or an upload changes the job
    later; a reload must show that. A card whose job is gone keeps what it showed."""
    ids = {
        part["job"]["id"]
        for message in messages
        for part in message.get("parts") or []
        if part.get("type") == "import_proposal"
    }
    if not ids:
        return messages
    found = await import_jobs.of_conversation(
        session, user_id, conversation_id, [uuid.UUID(i) for i in ids]
    )
    current = {str(job.id): job_out(job).model_dump(mode="json") for job in found}

    def fresh(part: dict[str, Any]) -> dict[str, Any]:
        if part.get("type") != "import_proposal" or part["job"]["id"] not in current:
            return part
        return part | {"job": current[part["job"]["id"]]}

    return [
        message | {"parts": [fresh(part) for part in message["parts"]]}
        if message.get("parts")
        else message
        for message in messages
    ]


def _check_not_frozen(job: ImportJob) -> None:
    if job.status == "committed":
        raise JobConflict("Job ini sudah diupload, jadi tidak bisa diubah atau diupload lagi.")
    if job.status == "committing":
        raise JobConflict("Job ini sedang diupload. Tunggu sampai selesai.")


def _counts(report: dict[str, Any]) -> tuple[Any, ...]:
    """What the card told the user an upload would do."""
    return report["created"], report["updated"], report["updated_keys"]


async def _save_check(
    session: AsyncSession,
    store: FileStore,
    job: ImportJob,
    template: Template,
    validation: Validation,
    report: dict[str, Any],
    rows: list[dict[str, Any]] | None = None,
    applied: Sequence[AppliedFix] = (),
    note: tuple[str, dict[str, Any]] | None = None,
) -> None:
    """Store a new check of the job (and its rows, when they changed): the report, the file
    written again, status validated. A failed upload's rejection no longer applies."""
    kept = job.validation
    stored, new = await _write(store, session, job, template, validation)
    try:
        if new:
            session.add(stored)
            await session.flush()
        if rows is not None:
            job.rows = rows
        carried = {
            "skipped": kept.get("skipped", []),
            "applied_fixes": [*kept.get("applied_fixes", []), *(a.model_dump() for a in applied)],
        }
        if "notes" in kept:
            carried["notes"] = kept["notes"]
        job.validation = report | carried
        job.status = "validated"
        job.result = None
        _attach(job, stored)
        if note is not None:
            action, details = note
            add_note(job, action, details | _state(job))
        await session.commit()
    except BaseException:
        if new:
            store.delete(stored.storage_path)
        raise


def _state(job: ImportJob) -> dict[str, Any]:
    """The job's counts, for a note."""
    report = job.validation
    state: dict[str, Any] = {
        "baris": len(job.rows),
        "perlu_diperbaiki": len({issue["row"] for issue in report["issues"]}),
    }
    if report["created"] is not None:
        state["cek_sistem"] = {"baru": report["created"], "diperbarui": report["updated"]}
    return state


def add_note(job: ImportJob, action: str, details: dict[str, Any]) -> None:
    """Leave a note for the model: what the user did on the card (take_notes)."""
    note = {"job_id": str(job.id), "template": job.kind, "aksi": action, **details}
    job.validation = job.validation | {"notes": [*job.validation.get("notes", []), note]}


async def user_name(backend: BackendClient, user: CurrentUser) -> str:
    """The name the card shows as the uploader; the email when the profile cannot be read."""
    try:
        me = await backend.get("/api/me", user.token)
    except BackendError:
        return user.email
    name = me.get("full_name") if isinstance(me, dict) else None
    return name.strip() if isinstance(name, str) and name.strip() else user.email


async def _unknown(session: AsyncSession, job: ImportJob, template: Template) -> None:
    """The import got no answer: maybe saved, maybe not. The job may be uploaded again, but
    the user is told to look first (for transactions, uploading twice inserts twice)."""
    job.status = "failed"
    job.result = {"unknown": True}
    advice = f"minta user memeriksa halaman {template.label} sebelum mengupload lagi"
    add_note(job, "upload tanpa jawaban dari sistem: belum pasti datanya masuk", {"saran": advice})
    await _commit_shielded(session)


async def _set_status(session: AsyncSession, job: ImportJob, status: str) -> None:
    """Put the job back to a status after a failure, whatever the session went through."""
    with anyio.CancelScope(shield=True):
        await session.rollback()
        await session.execute(update(ImportJob).where(ImportJob.id == job.id).values(status=status))
        await session.commit()


async def _commit_shielded(session: AsyncSession) -> None:
    """Commit even when the request is being cancelled: what the backend did is recorded."""
    with anyio.CancelScope(shield=True):
        await session.commit()


def kind_of(job: ImportJob) -> ImportKind:
    """The job's template kind (the table's check constraint allows only these four)."""
    return cast(ImportKind, job.kind)


def job_out(job: ImportJob) -> ImportJobOut:
    """The job as the card shows it."""
    report = job.validation
    origins = {item["row"]: item["origin"] for item in job.rows if "origin" in item}
    issues = [
        issue | {"message": f"{issue['message']} (asal: {origins[issue['row']]})"}
        if issue["row"] in origins
        else issue
        for issue in report["issues"]
    ]
    if origins:  # hundreds of rows may lack a project: what the user corrects comes first
        issues.sort(key=lambda issue: not in_the_file(issue["field"], issue["message"]))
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
            "result": job.result if job.status == "committed" else None,
            "errors": (job.result or {}).get("errors", []) if job.status == "failed" else [],
            "template": job.mapping.get("template"),
            "can_save_template": can_save_template(job),
        }
    )


def in_the_file(field: str, message: str) -> bool:
    """Whether a problem is a value of the file itself to look at, not something the system
    lacks (a project, a contract covering the month) or a value computed from another one."""
    return not (
        field in ("no_sp2k", "periode_tagihan")
        or "tidak ditemukan" in message
        or "tidak bisa dihitung" in message
    )


def can_save_template(job: ImportJob) -> bool:
    """Whether the card offers "Simpan sebagai template": every row passed, the header row is
    stored (jobs from before template mappings have none), and the job is not already one
    exactly (made with a template whose format differs may be saved as a new one)."""
    template = job.mapping.get("template")
    return (
        job.status != "committing"
        and not job.validation["issues"]
        and job.validation["created"] is not None
        and "headers" in job.mapping
        and (template is None or bool(template["differences"]))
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
    named = dict(mapped.names)
    if mapping.blocks is not None:  # "Februari 2024 / Tagihan" stands for every month's
        first = column_index(mapping.blocks.first)
        for col in range(first, first + mapping.blocks.width):
            if name := named.get(column_letter(col)):
                named[column_letter(col)] = block_name(name)
    shown: list[MappingShown] = []
    for target in template.fields:
        rule = rules.get(target.key)
        if rule is None:
            continue
        source: str | None = None
        notes: list[str] = []
        if rule.column is not None:
            name = named.get(rule.column)
            source = f"{name} ({rule.column})" if name else f"Kolom {rule.column}"
        elif rule.format is not None:
            source = placeholders(rule.format, lambda letter: named.get(letter, letter))
        elif rule.block_title:
            source = "Judul blok"
        elif rule.date_from is not None:
            source = f"Dihitung: {date_from_text(rule.date_from)}"
        elif rule.if_filled is not None:
            look = rule.if_filled
            source = f"{look.field} terisi → {look.filled}, kosong → {look.empty}"
        elif not rule.only_if_short:
            notes.append(f"“{rule.constant}” untuk semua baris")
        if rule.only_if_short:
            given = f"“{rule.constant}” " if rule.constant is not None else ""
            notes.append(f"{given}hanya bila dibayar kurang dari nilai")
        if rule.fallback is not None:
            other = rule.fallback
            if other.column is not None:
                instead = named.get(other.column) or f"Kolom {other.column}"
            elif other.date_from is not None:
                instead = date_from_text(other.date_from)
            else:
                instead = f"“{other.constant}”"
            notes.append(f"bila kosong: {instead}")
        if rule.contains:
            words = [f"berisi {k} → {v}" for k, v in rule.contains.items()]
            notes.append(", ".join(words))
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


def date_from_text(source: DateFrom) -> str:
    """ "tgl_bayar - 25 hari", "tanggal 10, 1 bulan sebelum periode_tagihan"."""
    text = source.field
    if source.months:
        text = f"{abs(source.months)} bulan {'sebelum' if source.months < 0 else 'setelah'} {text}"
    if source.day:
        text = f"tanggal {source.day}, {text}"
    if source.days:
        text += f" {'-' if source.days < 0 else '+'} {abs(source.days)} hari"
    return text


async def _check(
    backend: BackendClient, token: str, template: Template, stored: list[dict[str, Any]]
) -> tuple[Validation, dict[str, Any]]:
    """Validate the stored rows; the result and what of it is stored with the job."""
    rows = [Row(item["row"], dict(item["values"]), item.get("origin")) for item in stored]
    errors = [
        RowError(item["row"], key, message)
        for item in stored
        for key, message in item["errors"].items()
    ]
    validation = await validate(backend, token, template, rows, errors)
    amount = AMOUNT[template.kind]
    amounts = [_decimal(row.values.get(amount)) for row in validation.rows]
    found = find_fixes(template, validation)
    report = {
        "issues": [
            asdict(error) | {"fix": found.get((error.row, error.field))}
            for error in validation.errors
        ],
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
        | ({"origin": row.origin} if row.origin else {})
        for row in rows
    ]


def _read(template: Template, mapping: Mapping, key: str, value: str) -> str | None:
    if key not in template.keys:
        raise JobError(f"Kolom {key} tidak ada di template {template.kind}")
    try:
        return read(template.field(key), value.strip() or None, None, mapping)
    except BadValue as exc:
        raise JobError(f"{key}: {exc}") from None


def amount_of(text: str | None) -> float | None:
    """An amount as a number, for a table; None when empty or not one."""
    value = _decimal(text)
    return None if value is None else float(value)


def _decimal(text: str | None) -> Decimal | None:
    try:
        value = Decimal(text or "")
    except InvalidOperation:
        return None
    return value if value.is_finite() else None


def _fold(text: str | None) -> str:
    return " ".join((text or "").split()).casefold()
