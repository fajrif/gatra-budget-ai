"""API shape of an import job: the "Hasil Mapping" card. It matches the frontend's AiImportJob
(src/types/ai.ts). Row numbers are the rows of the user's source sheet, as Excel shows them."""

import uuid
from datetime import datetime
from typing import Literal

from pydantic import BaseModel, Field

from app.excel.templates import MAX_ROWS, ImportKind
from app.schemas.files import FileRef

type CellValue = str | int | float | None


class MappingShown(BaseModel):
    """Where one template column comes from, as the card lists it."""

    source: str | None  # None: not from the file (a constant)
    target: str
    note: str | None


class RowPatch(BaseModel):
    row: int
    field: str
    value: str


class RowPatches(BaseModel):
    """PATCH /ai/v1/import-jobs/{id}/rows: the patches of a fix button."""

    patches: list[RowPatch] = Field(min_length=1, max_length=MAX_ROWS)


class ImportFix(BaseModel):
    label: str
    patches: list[RowPatch]


class ImportIssue(BaseModel):
    row: int
    field: str
    message: str
    fix: ImportFix | None = None


class AppliedFix(BaseModel):
    row: int
    description: str


class DryRunOut(BaseModel):
    created: int
    updated: int
    updated_keys: list[str]


class TableColumn(BaseModel):
    key: str
    label: str
    type: Literal["text", "currency", "date", "month"]


class RowError(BaseModel):
    row: int
    field: str
    message: str


class CommitResult(BaseModel):
    """What the upload did, as the backend's import reported it."""

    created: int
    updated: int
    committed_at: datetime
    committed_by: str  # the uploader's name (the job's owner)


class TemplateRef(BaseModel):
    """The template mapping a job was made with (used), saved as by the user (saved) or saved
    as on its own after the upload (auto); how the file differs from it, and the values it
    gives every row (constants: template key -> value)."""

    id: uuid.UUID
    name: str
    differences: list[str]
    origin: Literal["used", "saved", "auto"] = "used"
    constants: dict[str, str] = {}


class ImportJobOut(BaseModel):
    id: uuid.UUID
    kind: ImportKind
    status: Literal["draft", "validated", "committing", "committed", "failed"]
    source_filename: str
    sheet: str
    total_rows: int
    mapping: list[MappingShown]
    preview_columns: list[TableColumn]
    preview_rows: list[dict[str, CellValue]]  # "row" and the preview columns
    issues: list[ImportIssue]  # the first ones; issue_count says how many there are
    issue_count: int
    issue_rows: int  # rows with at least one issue
    applied_fixes: list[AppliedFix]
    dry_run: DryRunOut | None  # what uploading the rows without issues would do
    total_amount: float | None  # sum of the amount column (nilai / jumlah)
    output_file: FileRef | None = None
    result: CommitResult | None = None  # once uploaded
    errors: list[RowError] = []  # the backend's rejection of a failed upload
    template: TemplateRef | None = None
    can_save_template: bool = False  # the card's "Simpan sebagai template" may be offered
