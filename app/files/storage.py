"""Files on disk, under AI_DATA_DIR. The files table stores each path relative to it."""

import os
import uuid
from pathlib import Path
from typing import Annotated

from fastapi import Depends

from app.core.config import SettingsDep


class FileStore:
    def __init__(self, root: Path) -> None:
        self.root = root.resolve()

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


def get_file_store(settings: SettingsDep) -> FileStore:
    return FileStore(settings.ai_data_dir)


FileStoreDep = Annotated[FileStore, Depends(get_file_store)]
