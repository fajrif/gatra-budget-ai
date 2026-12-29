"""The conversion tools: apply_mapping, apply_template and patch_rows.

The model plans; code converts. apply_mapping takes the model's mapping (which column of the
file fills which template column) and applies it to every row, checks the rows and stores them
as an import job; apply_template does the same with a saved template mapping instead of a
plan (app/imports/mappings.py); patch_rows corrects a job with what the user answered. Each
shows the job as a "Hasil Mapping" card (event import_proposal) and gives the model a
summary: counts, the values matched on their own, and the problems grouped, not one line per
row.

Neither tool writes business data: the rows go to the backend only as a dry run. Uploading is
the user's own action, on the card (app/api/import_jobs.py); so are the fix buttons, and
downloading the rows as a template file, which code writes after every check (jobs.py).
"""

import uuid
from collections import Counter
from typing import Any, Self

from pydantic import BaseModel, Field, model_validator
from sqlalchemy.ext.asyncio import AsyncSession

from app.agent.tools.files import FileId, find_sheet, open_file
from app.agent.tools.registry import Tool, ToolContext, ToolError
from app.excel.mapping import Existing, Mapping, MappingError
from app.excel.templates import TEMPLATES, ImportKind, Reference
from app.excel.templates import Field as TemplateField
from app.excel.validate import Validation
from app.files.storage import FileStore
from app.imports import jobs, mappings
from app.models import ImportJob
from app.repositories import import_jobs, import_mappings

MAX_GROUPS = 20  # problem groups in a summary
MAX_LISTED = 10  # skipped rows, updated keys, auto-matched values in a summary
MAX_TO_CHECK = 30  # cells of the file to look at, named to the model
MAX_ORIGINS = 5  # places in a wide sheet named per problem group
MAX_UNKNOWN = 30  # values per column the system does not know, in a summary
CARD = (
    "Kartu Hasil Mapping sudah tampil di chat: daftar mapping, contoh baris, masalah per baris "
    "(yang sarannya hanya satu punya tombol perbaikan), dan tombol Unduh Excel serta Upload ke "
    "Sistem. Jangan ulangi isinya; jelaskan intinya dan tanyakan yang perlu diputuskan user."
)

_KIND_WORDS = {
    "date": "tanggal",
    "number": "angka",
    "integer": "bilangan bulat",
    "periods": "bulan yang ditagih",
}
_REFERENCE_WORDS: dict[Reference, str] = {
    "project": "No SP2K proyek di sistem",
    "client": "nama klien di master",
    "contract_type": "jenis kontrak di master",
    "project_group": "group proyek di master",
    "cost_type": "jenis biaya di master",
    "operational_cost_type": "jenis beban operasional di master",
    "deduction_type": "jenis potongan di master",
}
_HINTS = {
    ("projects", "no_sp2k"): "kunci: yang sudah ada diperbarui",
    ("invoices", "no_invoice"): "kunci: yang sudah ada diperbarui",
    ("invoices", "status"): "Submit belum dibayar, Kliring sudah dibayar",
    ("invoices", "metode_pembayaran"): "Kontrak tepat 1 bulan periode, SPR boleh beberapa",
    ("invoices", "tgl_bayar"): "hanya Kliring",
    ("invoices", "nilai_penerimaan"): "hanya Kliring, tanpa PPN, kosong = nilai dikurangi PPN",
    (
        "invoices",
        "nilai_ppn",
    ): "di bawah 10 juta, kosong = dihitung; konstanta 0 bila file tanpa PPN",
    ("invoices", "jenis_potongan"): "hanya bila nilai_penerimaan + PPN lebih kecil dari nilai",
}
_ALWAYS_NEW = {"transactions", "cost_operations"}  # no key: every row is a new record


def _field_guide(kind: ImportKind, field: TemplateField) -> str:
    details = [
        _KIND_WORDS.get(field.type) or ("/".join(field.choices) if field.choices else ""),
        _REFERENCE_WORDS[field.reference] if field.reference else "",
        _HINTS.get((kind, field.key), ""),
    ]
    text = field.key + ("*" if field.required else "")
    shown = [detail for detail in details if detail]
    return f"{text} ({'; '.join(shown)})" if shown else text


def template_guide() -> str:
    """The four templates as the tool description lists them (built once: it is cached)."""
    lines = []
    for kind, template in TEMPLATES.items():
        fields = ", ".join(_field_guide(kind, field) for field in template.fields)
        extra = " Tanpa kunci: setiap baris selalu data baru." if kind in _ALWAYS_NEW else ""
        lines.append(f"- {kind} ({template.label}): {fields}.{extra}")
    return "\n".join(lines)


def _scope(ctx: ToolContext) -> tuple[AsyncSession, uuid.UUID | None, FileStore]:
    """The session, the conversation (None only for a sample file) and the file store."""
    in_chat = ctx.conversation_id is not None or ctx.sample_kind is not None
    if ctx.session is None or ctx.files is None or not in_chat:
        raise ToolError("Konversi ke template tidak tersedia di sini")
    return ctx.session, ctx.conversation_id, ctx.files.store


def _show(ctx: ToolContext, job: ImportJob, show_mapping: bool) -> None:
    out = jobs.job_out(job).model_dump(mode="json")
    ctx.parts.append({"type": "import_proposal", "job": out, "show_mapping": show_mapping})


def rows_text(numbers: list[int], limit: int = MAX_LISTED) -> str:
    """Row numbers as ranges: "5-9, 12, 20 (+14 baris lagi)"."""
    spans: list[tuple[int, int]] = []
    for number in sorted(set(numbers)):
        if spans and number == spans[-1][1] + 1:
            spans[-1] = (spans[-1][0], number)
        else:
            spans.append((number, number))
    shown = [f"{a}" if a == b else f"{a}-{b}" for a, b in spans[:limit]]
    rest = sum(b - a + 1 for a, b in spans[limit:])
    return ", ".join(shown) + (f" (+{rest} baris lagi)" if rest else "")


def summary(job: ImportJob, validation: Validation) -> dict[str, Any]:
    """What the model needs to explain the card and ask the user the right questions."""
    rows_with_issue = {error.row for error in validation.errors}
    origins = {item["row"]: item["origin"] for item in job.rows if "origin" in item}
    result: dict[str, Any] = {
        "job_id": str(job.id),
        "template": job.kind,
        "baris": len(job.rows),
        "siap": len(job.rows) - len(rows_with_issue),
        "perlu_diperbaiki": len(rows_with_issue),
    }
    if origins:
        result["nomor_baris"] = (
            "urutan hasil mulai 2, seperti di file Unduh Excel; asal menyebut tempatnya di sheet"
        )
    if job.mapping["parts"] > 1:
        first, last = job.rows[0]["row"], job.rows[-1]["row"]
        part, parts = job.mapping["part"], job.mapping["parts"]
        result["bagian"] = f"{part} dari {parts} (baris {first}-{last})"
    if validation.created is not None:
        result["cek_sistem"] = {"baru": validation.created, "diperbarui": validation.updated}
        if validation.updated_keys:
            result["cek_sistem"]["yang_diperbarui"] = list(validation.updated_keys[:MAX_LISTED])
    skipped = job.validation.get("skipped", [])
    if skipped:
        result["dilewati"] = [
            {"baris": item.get("origin") or item["row"], "alasan": item["reason"]}
            for item in skipped[:MAX_LISTED]
        ]
        if len(skipped) > MAX_LISTED:
            result["dilewati_lain"] = len(skipped) - MAX_LISTED
            # "sudah ada di sistem: INV-001" counts with the others that are.
            reasons = Counter(item["reason"].split(":")[0] for item in skipped)
            result["dilewati_per_alasan"] = dict(reasons)
    auto = [lookup for lookup in validation.lookups if lookup.status == "auto"]
    if auto:
        result["disesuaikan_otomatis"] = [
            {"kolom": a.field, "dari": a.value, "menjadi": a.name, "baris": rows_text(list(a.rows))}
            for a in auto[:MAX_LISTED]
        ]
        if len(auto) > MAX_LISTED:
            result["disesuaikan_otomatis_lain"] = len(auto) - MAX_LISTED
    if validation.errors:
        result |= _problems(validation, origins)
    return result


def _origins(rows: list[int], origins: dict[int, str]) -> dict[str, Any]:
    """Where the first rows of a problem are in a wide sheet; nothing for other sheets."""
    shown = [origins[row] for row in rows if row in origins][:MAX_ORIGINS]
    return {"asal": shown} if shown else {}


def _to_check(ctx: ToolContext, job: ImportJob, validation: Validation) -> dict[str, Any]:
    """The values of the file the user has to look at, one line per cell, as a dataset for
    show_table: which project, where in the sheet, and the amounts next to it."""
    stored = {item["row"]: item for item in job.rows}
    lines: list[dict[str, Any]] = []
    for error in validation.errors:
        item = stored.get(error.row)
        if item is None or not jobs.in_the_file(error.field, error.message):
            continue
        values = item["values"]
        lines.append(
            {
                "baris": error.row,
                "asal": item.get("origin") or f"baris {error.row}",
                "nama": values.get("no_sp2k") or values.get("judul_pekerjaan"),
                "kolom": error.field,
                "masalah": error.message,
                "nilai": jobs.amount_of(values.get(jobs.AMOUNT[jobs.kind_of(job)])),
                "nilai_penerimaan": jobs.amount_of(values.get("nilai_penerimaan")),
            }
        )
    if not lines:
        return {}
    return {
        "data_perlu_dicek": {
            "dataset_id": ctx.save_dataset(lines),
            "jumlah": len(lines),
            "isi": lines[:MAX_TO_CHECK],
        }
    }


def _problems(validation: Validation, origins: dict[int, str]) -> dict[str, Any]:
    """The problems grouped by column and message, the largest groups first; and the values
    the system does not know, once each (a file of new projects has dozens)."""
    groups: dict[tuple[str, str], list[int]] = {}
    for error in validation.errors:
        groups.setdefault((error.field, error.message), []).append(error.row)
    per_field: dict[str, dict[str, int]] = {}
    for field in dict.fromkeys(error.field for error in validation.errors):
        rows = {error.row for error in validation.errors if error.field == field}
        messages = sum(1 for key in groups if key[0] == field)
        per_field[field] = {"baris": len(rows), "pesan_berbeda": messages}
    ordered = sorted(groups.items(), key=lambda item: (-len(item[1]), item[1][0]))
    result: dict[str, Any] = {
        "masalah_per_kolom": per_field,
        "masalah": [
            {"kolom": field, "pesan": message, "baris": rows_text(rows)} | _origins(rows, origins)
            for (field, message), rows in ordered[:MAX_GROUPS]
        ],
    }
    hidden = ordered[MAX_GROUPS:]
    if hidden:
        rows = {row for _, group in hidden for row in group}
        result["masalah_tidak_ditampilkan"] = {"pesan": len(hidden), "baris": len(rows)}
    unknown: dict[str, dict[str, Any]] = {}
    for lookup in validation.lookups:
        if lookup.status != "auto":
            entry = unknown.setdefault(lookup.field, {"jumlah": 0, "nilai": []})
            entry["jumlah"] += 1
            if len(entry["nilai"]) < MAX_UNKNOWN:
                entry["nilai"].append(lookup.value)
    if unknown:
        result["nilai_tidak_dikenal"] = unknown
    return result


class ApplyMappingInput(Mapping):
    file_id: FileId
    template: ImportKind = Field(description="Template tujuan.")
    nama_template: str | None = Field(
        default=None,
        max_length=200,
        description="Nama format file ini, untuk menyimpannya sebagai template mapping setelah "
        'diupload: sumber dan jenis datanya, misalnya "Rekap Tagihan Invoice ICON", tanpa '
        'bulan, tahun atau nomor versi (sistem menambahkan " - Ver.N"). Untuk format template '
        "yang berubah: nama template itu tanpa nomor versinya.",
    )


async def apply_mapping(ctx: ToolContext, args: ApplyMappingInput) -> dict[str, Any]:
    session, conversation_id, store = _scope(ctx)
    if ctx.sample_kind is not None and args.template != ctx.sample_kind:
        raise ToolError(f"Petakan ke template {ctx.sample_kind}: itu yang dipilih user")
    stored, sheets = await open_file(ctx, args.file_id)
    sheet = find_sheet(sheets, args.sheet)
    mapping = Mapping.model_validate(
        args.model_dump(exclude={"file_id", "template", "nama_template"})
    )
    template = TEMPLATES[args.template]
    try:
        created = await jobs.create_jobs(
            session,
            store,
            ctx.backend,
            ctx.user,
            conversation_id,
            stored,
            sheet,
            template,
            mapping,
            template_name=args.nama_template,
        )
    except MappingError as exc:
        raise ToolError(str(exc)) from None
    return _created(ctx, created, show_mapping=True)


def _created(
    ctx: ToolContext,
    created: list[tuple[ImportJob, Validation]],
    show_mapping: bool,
    extra: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Show the new jobs' cards; the model's summary of them."""
    for index, (job, _) in enumerate(created):
        _show(ctx, job, show_mapping=show_mapping and index == 0)
    summaries = [summary(job, validation) for job, validation in created]
    if len(created) == 1:  # one dataset per call: several jobs have their cards
        summaries[0] |= _to_check(ctx, *created[0])
    if len(summaries) == 1:
        return summaries[0] | (extra or {}) | {"kartu": CARD}
    total = sum(item["baris"] for item in summaries)
    return {
        "dipecah": f"{total} baris dibagi menjadi {len(summaries)} job (maks 1000 baris per "
        "import); tiap job punya kartu dan diupload sendiri-sendiri.",
        "jobs": summaries,
        **(extra or {}),
        "kartu": CARD,
    }


APPLY_MAPPING = Tool(
    name="apply_mapping",
    description="Ubah sheet file user menjadi baris template import, lalu cek semua barisnya "
    "seperti import di sistem (dry run: tidak ada yang disimpan). Isi fields untuk tiap kolom "
    "template dari kolom file (column, huruf seperti di inspect_file), gabungan kolom (format) "
    "atau nilai tetap (constant); semua kolom bertanda * wajib dipetakan. Kode yang membaca "
    "tanggal, angka Rupiah, periode dan status dalam berbagai tulisan; tulisan lain di file "
    "diterjemahkan dengan value_map. Nama dan No SP2K dicocokkan ke master: yang hanya beda "
    "huruf besar, spasi atau pemisah disesuaikan otomatis, yang hanya mirip tidak diganti dan "
    "masuk masalah beserta sarannya. Proyek boleh disebut dengan judul pekerjaannya: bila sama "
    "persis dan hanya satu proyek yang cocok (atau hanya satu yang kontraknya mencakup periode "
    "baris itu), No SP2K-nya diisi otomatis. Sheet melebar (blok_berulang) dipetakan dengan "
    "blocks: satu baris per blok terisi, huruf kolom dari blok pertama, periode_tagihan dari "
    "block_title. Nilai yang bisa dihitung memakai date_from, if_filled, fallback dan format "
    "dengan {urut}, jangan minta user mengubah susunan filenya. Proyek juga "
    "bisa dibuat dari sheet tagihan melebar: template projects dengan blocks.once untuk blok "
    "satu tahun, judul dari kolom nama, nomor dengan {urut}. Hasilnya job_id, "
    "ringkasan dan masalah per kolom; user melihat kartu Hasil Mapping. "
    "Lebih dari 1000 baris dibagi menjadi beberapa job.\n"
    "Template (* = wajib):\n" + template_guide(),
    input_model=ApplyMappingInput,
    handler=apply_mapping,
    label="Konversi ke template",
)


class ApplyTemplateInput(BaseModel):
    file_id: FileId
    mapping_id: uuid.UUID = Field(
        description="mapping_id dari baris Template mapping di pesan user, atau dari "
        "template_tersimpan di inspect_file setelah user setuju memakainya."
    )
    sheet: str | None = Field(
        default=None, description="Nama sheet. Kosong: sheet pertama yang cocok dengan template."
    )
    year: int | None = Field(
        default=None,
        ge=2000,
        le=2100,
        description="Tahun untuk periode yang ditulis tanpa tahun, bila file ini memerlukannya.",
    )
    start_block: str | None = Field(
        default=None,
        description="Sheet melebar: huruf awal blok pertama yang diambil, bila user hanya ingin "
        "bulan tertentu (kunci judul di inspect_file). Kosong: seperti template.",
    )
    last_block: str | None = Field(
        default=None, description="Huruf awal blok terakhir yang diambil. Kosong: sampai habis."
    )
    existing: Existing | None = Field(
        default=None,
        description="Seperti di apply_mapping, untuk file ini saja. Isi sesuai jawaban user.",
    )


NOT_NAMED = (
    "Template ini belum disebut user di percakapan ini. Pakai template hanya bila user "
    "menyebutnya dengan @, atau setelah user menyetujui template_tersimpan dari inspect_file."
)
GONE = "Template mapping ini sudah dihapus. Petakan dengan apply_mapping."
CHANGED = (
    "File ini tidak cocok dengan template {name}: {problem}. Formatnya berubah: jelaskan ke "
    "user, lalu petakan ulang dengan apply_mapping, nama_template nama template itu tanpa "
    "nomor versinya; setelah diupload, format baru ini disimpan otomatis sebagai versi "
    "berikutnya."
)


async def apply_template(ctx: ToolContext, args: ApplyTemplateInput) -> dict[str, Any]:
    session, conversation_id, store = _scope(ctx)
    if conversation_id is None:
        raise ToolError("Template mapping hanya dipakai di percakapan")
    if not await import_mappings.usable_in(session, conversation_id, args.mapping_id):
        raise ToolError(NOT_NAMED)
    saved = await import_mappings.get(session, args.mapping_id)
    if saved is None:
        raise ToolError(GONE)
    stored, sheets = await open_file(ctx, args.file_id)
    candidates = [find_sheet(sheets, args.sheet)] if args.sheet else sheets
    first_problem = None
    for sheet in candidates:
        found = mappings.fit(saved, sheet)
        if isinstance(found, mappings.Fit):
            break
        first_problem = first_problem or found
    else:
        raise ToolError(CHANGED.format(name=saved.name, problem=first_problem or "sheet kosong"))
    template = TEMPLATES[mappings.kind_of(saved)]
    try:
        rule = mappings.applied(
            saved, sheet, found, args.year, args.start_block, args.last_block, args.existing
        )
    except ValueError as exc:
        raise ToolError(f"Blok tidak cocok: {exc}") from None
    ref = mappings.template_ref(saved, found.differences)
    try:
        created = await jobs.create_jobs(
            session,
            store,
            ctx.backend,
            ctx.user,
            conversation_id,
            stored,
            sheet,
            template,
            rule,
            ref,
        )
    except MappingError as exc:
        raise ToolError(f"Template {saved.name}: {exc}") from None
    await import_mappings.mark_used(session, saved.id)
    await session.commit()
    extra: dict[str, Any] = {"template_mapping": saved.name}
    if found.differences:
        extra["perbedaan"] = found.differences
    if fixed := mappings.constants(saved):
        extra["nilai_tetap"] = fixed
    return _created(ctx, created, show_mapping=False, extra=extra)


APPLY_TEMPLATE = Tool(
    name="apply_template",
    description="Seperti apply_mapping, tetapi memakai template mapping yang sudah disimpan "
    "user, jadi kolomnya tidak perlu dipetakan lagi. Kode memeriksa dulu bahwa header file "
    "sama dengan template untuk setiap kolom yang dipakai; kolom lain boleh berbeda dan "
    "dilaporkan sebagai perbedaan. Bila formatnya berubah, tool menolak dan menyebut bedanya. "
    "Hasilnya seperti apply_mapping (kartu Hasil Mapping, job_id, ringkasan), ditambah "
    "nilai_tetap: nilai dari template yang dipakai untuk semua baris.",
    input_model=ApplyTemplateInput,
    handler=apply_template,
    label="Memakai template mapping",
)


class CellPatch(BaseModel):
    row: int = Field(description="Nomor baris di file sumber.")
    field: str = Field(description="Kolom template.")
    value: str = Field(description="Nilai baru; kosong untuk mengosongkan.")


class ValueReplacement(BaseModel):
    field: str = Field(description="Kolom template.")
    value: str = Field(description="Nilai sekarang, seperti tertulis di pesan masalah.")
    new_value: str = Field(description="Nilai pengganti, mis. yang dipilih user dari saran.")


class PatchRowsInput(BaseModel):
    job_id: uuid.UUID
    patches: list[CellPatch] = Field(default_factory=list, description="Ubah satu sel.")
    replace: list[ValueReplacement] = Field(
        default_factory=list,
        description="Ganti satu nilai di semua baris yang memilikinya.",
    )
    remove_rows: list[int] = Field(
        default_factory=list, description="Keluarkan baris ini dari import."
    )

    @model_validator(mode="after")
    def _something(self) -> Self:
        if not (self.patches or self.replace or self.remove_rows):
            raise ValueError("isi patches, replace atau remove_rows")
        return self


async def patch_rows(ctx: ToolContext, args: PatchRowsInput) -> dict[str, Any]:
    session, conversation_id, store = _scope(ctx)
    if conversation_id is None:
        raise ToolError("Perbaikan baris hanya di percakapan")
    job = await import_jobs.get_in_conversation(
        session, ctx.user.user_id, conversation_id, args.job_id
    )
    if job is None:
        raise ToolError(
            "Job import ini tidak ada di percakapan ini. Pakai job_id dari apply_mapping."
        )
    try:
        validation, fixes = await jobs.patch_job(
            session,
            store,
            ctx.backend,
            ctx.user,
            job,
            [jobs.Patch(p.row, p.field, p.value) for p in args.patches],
            [jobs.Replacement(r.field, r.value, r.new_value) for r in args.replace],
            args.remove_rows,
        )
    except jobs.JobError as exc:
        raise ToolError(str(exc)) from None
    _show(ctx, job, show_mapping=False)
    changed = [f"baris {fix.row}: {fix.description}" for fix in fixes]
    return (
        summary(job, validation)
        | _to_check(ctx, job, validation)
        | {"diperbaiki": changed, "kartu": CARD}
    )


PATCH_ROWS = Tool(
    name="patch_rows",
    description="Perbaiki job dari apply_mapping dengan jawaban user, lalu cek ulang semua "
    "barisnya: ubah satu sel (patches), ganti satu nilai di semua baris yang memilikinya "
    "(replace, mis. No SP2K yang dikonfirmasi user), atau keluarkan baris (remove_rows). Nilai "
    "baru dibaca seperti isi file (tanggal, angka, status) dan dicocokkan lagi ke master. "
    "Kartu Hasil Mapping yang baru menggantikan yang lama. Untuk mengubah mapping kolom, "
    "panggil apply_mapping lagi.",
    input_model=PatchRowsInput,
    handler=patch_rows,
    label="Perbaikan baris",
)
