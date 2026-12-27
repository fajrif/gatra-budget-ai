"""Files: upload an Excel or CSV file to attach to a chat message, download a stored file.

An upload belongs to no conversation until a chat message attaches it (file_ids). Files expire
after AI_FILE_TTL_DAYS; the retention task removes them later.
"""

import hashlib
import logging
import uuid

import anyio
from fastapi import APIRouter, HTTPException, UploadFile, status
from fastapi.responses import FileResponse
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import Settings, SettingsDep
from app.core.security import CurrentUser, UserDep
from app.db.engine import SessionDep
from app.files.storage import FileStore, FileStoreDep, upload_path
from app.files.upload import BadUpload, check_upload
from app.models import StoredFile
from app.repositories import files
from app.schemas.files import FileRef

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/files", tags=["files"])

GONE = "File tidak ditemukan atau sudah kedaluwarsa. Unggah ulang file-nya."


@router.post("", status_code=status.HTTP_201_CREATED)
async def upload_file(
    file: UploadFile,
    user: UserDep,
    session: SessionDep,
    settings: SettingsDep,
    store: FileStoreDep,
) -> FileRef:
    return FileRef.of(await save_upload(file, user, session, settings, store))


async def save_upload(
    file: UploadFile,
    user: CurrentUser,
    session: AsyncSession,
    settings: Settings,
    store: FileStore,
) -> StoredFile:
    """Check and store an uploaded Excel or CSV file (400 or 413 when it cannot be used)."""
    limit = settings.max_upload_bytes
    # One byte past the limit is enough to know it is too large.
    data = await file.read(limit + 1)
    try:
        upload = await anyio.to_thread.run_sync(check_upload, file.filename, data, limit)
    except BadUpload as exc:
        too_large = len(data) > limit
        code = status.HTTP_413_CONTENT_TOO_LARGE if too_large else status.HTTP_400_BAD_REQUEST
        raise HTTPException(code, detail=str(exc)) from None

    file_id = uuid.uuid4()
    stored = StoredFile(
        id=file_id,
        user_id=user.user_id,
        kind="source",
        filename=upload.filename,
        content_type=upload.content_type,
        size_bytes=len(data),
        sha256=hashlib.sha256(data).hexdigest(),
        sheet_count=upload.sheet_count,
        storage_path=upload_path(user.user_id, file_id, upload.extension),
        expires_at=store.expires_at(),
    )
    await anyio.to_thread.run_sync(store.write, stored.storage_path, data)
    session.add(stored)
    try:
        await session.commit()
    except BaseException:
        # Not in a thread: after a cancellation, awaiting would be cancelled at once.
        store.delete(stored.storage_path)
        raise
    return stored


@router.get("/{file_id}/download")
async def download_file(
    file_id: uuid.UUID, user: UserDep, session: SessionDep, store: FileStoreDep
) -> FileResponse:
    stored = await files.get_usable(session, user.user_id, file_id)
    if stored is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, detail=GONE)
    path = store.path(stored.storage_path)
    if not await anyio.Path(path).is_file():
        logger.warning("file %s has a row but nothing on disk", stored.id)
        raise HTTPException(status.HTTP_404_NOT_FOUND, detail=GONE)
    return FileResponse(
        path,
        media_type=stored.content_type,
        filename=stored.filename,
        headers={"Cache-Control": "private, no-store", "X-Content-Type-Options": "nosniff"},
    )
