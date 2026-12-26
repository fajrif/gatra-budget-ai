"""Files on disk, under AI_DATA_DIR. The files table stores each path relative to it."""

import os
import uuid
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Annotated

from fastapi import Depends

from app.core.config import SettingsDep


class FileStore:
    def __init__(self, root: Path, ttl: timedelta = timedelta(days=7)) -> None:
        self.root = root.resolve()
        self.ttl = ttl  # AI_FILE_TTL_DAYS: how long a stored file can be used

    def expires_at(self) -> datetime:
        """When a file stored (or written again) now stops being usable."""
        return datetime.now(UTC) + self.ttl

    def path(self, relative: str) -> Path:
        path = (self.root / relative).resolve()
        if not path.is_relative_to(self.root):
            raise ValueError(f"{relative!r} is outside the data directory")
        return path

    def write(self, relative: str, data: bytes) -> None:
        """The whole file or nothing: it is written aside, then renamed into place."""
        path = self.path(relative)
        path.parent.mkdir(parents=True, exist_ok=True)
        partial = path.with_name(f".{path.name}.partial")
        partial.write_bytes(data)
        os.replace(partial, path)

    def delete(self, relative: str) -> None:
        self.path(relative).unlink(missing_ok=True)


def upload_path(user_id: uuid.UUID, file_id: uuid.UUID, extension: str) -> str:
    return f"uploads/{user_id}/{file_id}.{extension}"


def output_path(user_id: uuid.UUID, file_id: uuid.UUID) -> str:
    """A file the service wrote (an import template), always .xlsx."""
    return f"outputs/{user_id}/{file_id}.xlsx"


def get_file_store(settings: SettingsDep) -> FileStore:
    return FileStore(settings.ai_data_dir, timedelta(days=settings.ai_file_ttl_days))


FileStoreDep = Annotated[FileStore, Depends(get_file_store)]
