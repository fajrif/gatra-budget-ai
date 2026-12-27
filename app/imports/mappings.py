"""Template mappings: a job's mapping saved under a name, to map files of the same format
again without the model planning it (chat: @"name", or the offer after inspect_file).

A file has a template's format when every column the template reads has the same header name
(ignoring case and spacing) at the same letter; other columns may differ, and the card lists
how. The header may sit on another row (a title line more): the data rows move with it.
What was true only of the sample file is not saved: its last row, the rows it skipped, and
the year assumed for periods written without one (apply_template asks for it again).
"""

import uuid
from dataclasses import dataclass
from typing import Any, cast

from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.clients.backend import BackendClient
from app.core.security import CurrentUser
from app.excel.inspect import column_letter, column_names, find_header, first_data_row
from app.excel.mapping import Mapped, Mapping
from app.excel.reader import Sheet
from app.excel.templates import TEMPLATES, ImportKind
from app.imports import jobs
from app.models import ImportJob, ImportMapping
from app.repositories import import_mappings
from app.schemas.import_job import MappingShown
from app.schemas.import_mapping import ImportMappingOut

NAME_MAX = 80
NAME_REQUIRED = "Nama template wajib diisi."
NAME_TOO_LONG = f"Nama template paling panjang {NAME_MAX} karakter."
NAME_QUOTE = 'Nama template tidak boleh berisi tanda kutip (").'
NAME_TAKEN = "Nama template sudah dipakai. Pilih nama lain, misalnya dengan nomor versi baru."
NOT_CLEAN = (
    "Template hanya bisa disimpan dari hasil mapping yang semua barisnya lolos. Perbaiki "
    "dulu baris yang bermasalah."
)
TOO_OLD = (
    "Hasil mapping ini dibuat sebelum template bisa disimpan. Petakan ulang filenya, lalu "
    "simpan dari kartu yang baru."
)
NOT_YOURS = "Hanya pembuat template atau admin yang bisa mengubah atau menghapus template ini."
MAX_SHOWN_PROBLEMS = 5


class BadName(ValueError):
    """The name cannot be used; the message says why (taken: NameTaken)."""


class NameTaken(BadName):
    pass


@dataclass(frozen=True)
class Fit:
    header_row: int  # where the header is in this sheet (Excel row)
    differences: list[str]  # how the sheet differs from the saved format, in columns not read


def clean_name(name: str) -> str:
    return " ".join(name.split())


def name_key(name: str) -> str:
    return clean_name(name).casefold()


def check_name(name: str) -> str:
    """The name as stored (spacing tidied); raises BadName when it cannot be used."""
    cleaned = clean_name(name)
    if not cleaned:
        raise BadName(NAME_REQUIRED)
    if len(cleaned) > NAME_MAX:
        raise BadName(NAME_TOO_LONG)
    if '"' in cleaned:
        raise BadName(NAME_QUOTE)
    return cleaned


def kind_of(saved: ImportMapping) -> ImportKind:
    """The template kind (the table's check constraint allows only these four)."""
    return cast(ImportKind, saved.kind)


def can_manage(saved: ImportMapping, user: CurrentUser) -> bool:
    return user.is_admin or saved.created_by_id == user.user_id


def mapping_out(saved: ImportMapping, user: CurrentUser) -> ImportMappingOut:
    return ImportMappingOut(
        id=saved.id,
        name=saved.name,
        kind=kind_of(saved),
        source_filename=saved.source_filename,
        sheet=saved.sheet,
        header_row=saved.header_row,
        headers=[header["name"] for header in saved.headers],
        fields=[MappingShown.model_validate(field) for field in saved.fields],
        created_by=saved.created_by_name,
        created_at=saved.created_at,
        use_count=saved.use_count,
        last_used_at=saved.last_used_at,
        can_manage=can_manage(saved, user),
    )


def template_ref(saved: ImportMapping, differences: list[str]) -> dict[str, Any]:
    """What a job made with the template keeps of it (the card's "Template mapping" line)."""
    return {"id": str(saved.id), "name": saved.name, "differences": differences}


def constants(saved: ImportMapping) -> dict[str, str]:
    """The values the template gives every row (a No SP2K, a payment method): the user
    answered them for the sample file, so the model names them for the user to confirm."""
    return {
        field["key"]: field["constant"]
        for field in saved.rule["fields"]
        if field.get("constant") is not None
    }


async def save_from_job(
    session: AsyncSession, backend: BackendClient, user: CurrentUser, job: ImportJob, name: str
) -> ImportMapping:
    """Save how the job was mapped under a new name. The caller holds the job's row lock.
    Raises BadName (also NameTaken) or jobs.JobError."""
    cleaned = check_name(name)
    if job.status == "committing":
        raise jobs.JobConflict("Job ini sedang diupload. Tunggu sampai selesai.")
    if job.validation["issues"] or job.validation.get("created") is None:
        raise jobs.JobConflict(NOT_CLEAN)
    headers = job.mapping.get("headers")
    if headers is None:
        raise jobs.JobError(TOO_OLD)
    key = name_key(cleaned)
    if await import_mappings.name_taken(session, key):
        raise NameTaken(NAME_TAKEN)

    template = TEMPLATES[jobs.kind_of(job)]
    rule = Mapping.model_validate(job.mapping["rule"]).model_copy(
        update={"last_row": None, "skip_rows": [], "year": None}
    )
    names = {header["column"]: header["name"] for header in headers}
    fields = jobs.shown_mapping(template, rule, Mapped([], [], [], names))
    saved = ImportMapping(
        id=uuid.uuid4(),
        name=cleaned,
        name_key=key,
        kind=job.kind,
        source_filename=job.mapping["source_filename"],
        sheet=rule.sheet,
        header_row=rule.header_row,
        headers=headers,
        rule=rule.model_dump(mode="json"),
        fields=[field.model_dump() for field in fields],
        created_by_id=user.user_id,
        created_by_name=await jobs.user_name(backend, user),
    )
    session.add(saved)
    job.mapping = job.mapping | {"template": template_ref(saved, [])}
    if job.conversation_id is not None:
        jobs.add_note(job, "disimpan user sebagai template mapping", {"nama_template": cleaned})
    try:
        await session.commit()
    except IntegrityError:  # saved meanwhile under the same name
        await session.rollback()
        raise NameTaken(NAME_TAKEN) from None
    return saved


async def rename(
    session: AsyncSession, user: CurrentUser, saved: ImportMapping, name: str
) -> ImportMapping:
    """Raises PermissionError when the user may not, BadName when the name cannot be used."""
    if not can_manage(saved, user):
        raise PermissionError(NOT_YOURS)
    cleaned = check_name(name)
    key = name_key(cleaned)
    if await import_mappings.name_taken(session, key, except_id=saved.id):
        raise NameTaken(NAME_TAKEN)
    saved.name, saved.name_key = cleaned, key
    await import_mappings.rename_on_jobs(session, saved.id, cleaned)
    try:
        await session.commit()
    except IntegrityError:
        await session.rollback()
        raise NameTaken(NAME_TAKEN) from None
    return saved


def headers_at(sheet: Sheet, header_row: int) -> dict[str, str]:
    """Column letter -> name of the header at this row (Excel row), as apply() reads it."""
    header = header_row - 1
    if header >= len(sheet.rows) or all(value is None for value in sheet.rows[header]):
        return {}
    two_rows = first_data_row(sheet, header) == header + 2
    return {column_letter(c): n for c, n in column_names(sheet, header, two_rows).items()}


def fit(saved: ImportMapping, sheet: Sheet) -> Fit | str:
    """Whether the sheet has the template's format: the Fit, or what does not match."""
    rule = Mapping.model_validate(saved.rule)
    wanted = {header["column"]: header["name"] for header in saved.headers}
    read = sorted({letter for f in rule.fields for letter in f.letters()} | set(rule.fill_down))
    rows = [saved.header_row]
    guessed = find_header(sheet)
    if guessed is not None and guessed + 1 != saved.header_row:
        rows.append(guessed + 1)
    problem: str | None = None
    for row in rows:
        found = headers_at(sheet, row)
        wrong = [letter for letter in read if _fold(found.get(letter)) != _fold(wanted.get(letter))]
        if not wrong:
            return Fit(row, _differences(saved, row, wanted, found, set(read)))
        if problem is None:
            problem = _mismatch(row, wanted, found, wrong)
    return problem or "header tidak ditemukan"


def applied(saved: ImportMapping, sheet: Sheet, found: Fit, year: int | None) -> Mapping:
    """The template's rule for this sheet: its name, and the data rows moved with the header."""
    rule = Mapping.model_validate(saved.rule)
    shift = found.header_row - saved.header_row
    first = rule.first_row + shift if rule.first_row else None
    return rule.model_copy(
        update={
            "sheet": sheet.name,
            "header_row": found.header_row,
            "first_row": first,
            "year": year,
        }
    )


def _differences(
    saved: ImportMapping, row: int, wanted: dict[str, str], found: dict[str, str], read: set[str]
) -> list[str]:
    differences = []
    if row != saved.header_row:
        differences.append(f"header di baris {row}, di template baris {saved.header_row}")
    letters = sorted(set(wanted) | set(found), key=lambda letter: (len(letter), letter))
    for letter in letters:
        if letter in read:
            continue
        old, new = wanted.get(letter), found.get(letter)
        if old is None and new is not None:
            differences.append(f"kolom “{new}” ({letter}) baru di file ini, tidak dipakai")
        elif new is None and old is not None:
            differences.append(f"kolom “{old}” ({letter}) tidak ada di file ini, tidak dipakai")
        elif _fold(old) != _fold(new):
            differences.append(f"kolom {letter} “{old}” menjadi “{new}”, tidak dipakai")
    return differences


def _mismatch(row: int, wanted: dict[str, str], found: dict[str, str], wrong: list[str]) -> str:
    if not found:
        return f"baris {row} (header template) kosong di file ini"
    parts = []
    for letter in wrong[:MAX_SHOWN_PROBLEMS]:
        expected, actual = wanted.get(letter), found.get(letter)
        written = f"“{actual}”" if actual is not None else "kosong"
        parts.append(f"kolom {letter} seharusnya “{expected or 'tanpa nama'}”, di file {written}")
    more = len(wrong) - MAX_SHOWN_PROBLEMS
    return "; ".join(parts) + (f"; +{more} kolom lain" if more > 0 else "")


def _fold(text: str | None) -> str:
    return " ".join((text or "").split()).casefold()
