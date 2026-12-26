"""The files a conversation's tools may read: the user's own, attached to it, not expired.

They are looked up once per turn. A file is read from disk and parsed the first time a tool
asks for it, then kept for the rest of the turn (inspect_file and read_rows on the same file).
"""

import logging
import uuid
from dataclasses import dataclass, field

import anyio

from app.excel.reader import Sheet, UnreadableFile, read_workbook
from app.files.storage import FileStore
from app.models import StoredFile

logger = logging.getLogger(__name__)

GONE = (
    "File ini tidak ada di percakapan ini atau sudah kedaluwarsa. "
    "Minta user mengunggah ulang file-nya."
)


class FileUnavailable(Exception):
    """The file cannot be read; the message says why."""


@dataclass
class AttachedFiles:
    store: FileStore
    files: dict[uuid.UUID, StoredFile]
    _sheets: dict[uuid.UUID, list[Sheet]] = field(default_factory=dict)

    async def open(self, file_id: uuid.UUID) -> tuple[StoredFile, list[Sheet]]:
        stored = self.files.get(file_id)
        if stored is None:
            raise FileUnavailable(GONE)
        if file_id not in self._sheets:
            try:
                self._sheets[file_id] = await anyio.to_thread.run_sync(self._read, stored)
            except FileNotFoundError:
                logger.warning("Attached file missing on disk", extra={"file_id": str(file_id)})
                raise FileUnavailable(GONE) from None
            except UnreadableFile as exc:
                raise FileUnavailable(str(exc)) from None
        return stored, self._sheets[file_id]

    def _read(self, stored: StoredFile) -> list[Sheet]:
        data = self.store.path(stored.storage_path).read_bytes()
        return read_workbook(data, stored.storage_path.rpartition(".")[2])
