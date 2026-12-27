"""API shape of a saved template mapping: the frontend's AiImportMapping (src/types/ai.ts)."""

import uuid
from datetime import datetime

from pydantic import BaseModel, Field

from app.excel.templates import ImportKind
from app.schemas.import_job import MappingShown


class ImportMappingOut(BaseModel):
    id: uuid.UUID
    name: str
    kind: ImportKind
    source_filename: str
    sheet: str
    header_row: int
    headers: list[str]  # the column names of the header row it was saved from
    fields: list[MappingShown]
    created_by: str  # the maker's name
    created_at: datetime
    use_count: int
    last_used_at: datetime | None
    can_manage: bool  # the user made it or is an admin: may rename and delete it


class ImportMappingList(BaseModel):
    mappings: list[ImportMappingOut]


class SaveMapping(BaseModel):
    """POST /ai/v1/import-mappings: save how a job (chat card or sample upload) was mapped."""

    job_id: uuid.UUID
    name: str = Field(max_length=500)  # checked in app/imports/mappings.py, with its message


class RenameMapping(BaseModel):
    name: str = Field(max_length=500)
