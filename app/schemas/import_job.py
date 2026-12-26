"""API shape of an import job: the "Hasil Mapping" card. It matches the frontend's AiImportJob
(src/types/ai.ts). Row numbers are the rows of the user's source sheet, as Excel shows them."""

import uuid
from typing import Any, Literal

from pydantic import BaseModel

from app.excel.templates import ImportKind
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
    result: dict[str, Any] | None = None
    errors: list[RowError] = []  # the backend's rejection of a failed upload
