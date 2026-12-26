"""API shape of a stored file. It matches the frontend's AiFileRef (src/types/ai.ts)."""

import uuid
from typing import Literal, Self

from pydantic import BaseModel

from app.models import StoredFile


class FileRef(BaseModel):
    id: uuid.UUID
    kind: Literal["source", "output"]
    filename: str
    size_bytes: int
    sheet_count: int | None

    @classmethod
    def of(cls, stored: StoredFile) -> Self:
        return cls.model_validate(stored, from_attributes=True)
