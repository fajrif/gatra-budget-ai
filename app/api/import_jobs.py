"""Import jobs from the card: read one, correct it (the fix buttons), upload it.

These are the user's own actions. The model has no tool that uploads: rows are imported for
real only by POST /{id}/commit, after the user confirmed on the card. A refused or changed
upload answers with the error and the job as it is now ({"error", "job"}), so the card can
show it.
"""

import uuid

from fastapi import APIRouter, HTTPException, status
from fastapi.responses import JSONResponse

from app.clients.backend import BackendDep, BackendError
from app.core.security import UserDep
from app.db.engine import SessionDep
from app.excel.templates import TEMPLATES
from app.files.storage import FileStoreDep
from app.imports import jobs
from app.models import ImportJob
from app.repositories import import_jobs
from app.schemas.import_job import ImportJobOut, RowPatches

router = APIRouter(prefix="/import-jobs", tags=["import-jobs"])

NOT_FOUND = "Hasil mapping tidak ditemukan"
CHECK_FAILED = "Sistem tidak bisa dihubungi untuk memeriksa baris. Belum ada yang diubah."
COMMIT_FAILED = "Sistem tidak bisa dihubungi. Belum ada yang diupload; coba lagi sebentar lagi."
CHANGED = (
    "Data di sistem berubah sejak baris ini dicek, jadi belum ada yang diupload. Kartu sudah "
    "diperbarui: periksa lagi sebelum mengupload."
)
REJECTED = "Upload ditolak oleh sistem. Tidak ada data yang disimpan."
SAMPLE = "File contoh dari halaman Template Mapping hanya dipakai untuk menyimpan template."
UNKNOWN = (
    "Sistem tidak menjawab saat upload, jadi belum pasti datanya sudah masuk. Periksa halaman "
    "{page} sebelum mengupload lagi."
)


async def _owned(
    session: SessionDep, user: UserDep, job_id: uuid.UUID, *, lock: bool = False
) -> ImportJob:
    job = await import_jobs.get_owned(session, user.user_id, job_id, lock=lock)
    if job is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, detail=NOT_FOUND)
    return job


def _with_job(code: int, message: str, job: ImportJob) -> JSONResponse:
    out = jobs.job_out(job).model_dump(mode="json")
    return JSONResponse({"error": message, "job": out}, status_code=code)


@router.get("/{job_id}")
async def read_job(job_id: uuid.UUID, user: UserDep, session: SessionDep) -> ImportJobOut:
    return jobs.job_out(await _owned(session, user, job_id))


@router.patch("/{job_id}/rows")
async def patch_rows(
    job_id: uuid.UUID,
    body: RowPatches,
    user: UserDep,
    session: SessionDep,
    store: FileStoreDep,
    backend: BackendDep,
) -> ImportJobOut:
    """A fix button: change cells, then check the job again."""
    job = await _owned(session, user, job_id, lock=True)
    patches = [jobs.Patch(p.row, p.field, p.value) for p in body.patches]
    try:
        await jobs.patch_job(session, store, backend, user, job, patches, from_card=True)
    except jobs.JobConflict as exc:
        raise HTTPException(status.HTTP_409_CONFLICT, detail=str(exc)) from None
    except jobs.JobError as exc:
        raise HTTPException(status.HTTP_400_BAD_REQUEST, detail=str(exc)) from None
    except BackendError:
        raise HTTPException(status.HTTP_502_BAD_GATEWAY, detail=CHECK_FAILED) from None
    return jobs.job_out(job)


@router.post(
    "/{job_id}/commit",
    response_model=ImportJobOut,
    responses={
        409: {"description": "Uploaded already, rows to fix, or the check changed"},
        422: {"description": "The backend refused the rows; nothing was saved"},
        502: {"description": "The backend could not be reached; nothing was saved"},
        504: {"description": "The backend did not answer; the rows may have been saved"},
    },
)
async def commit_job(
    job_id: uuid.UUID,
    user: UserDep,
    session: SessionDep,
    store: FileStoreDep,
    backend: BackendDep,
) -> ImportJobOut | JSONResponse:
    """ "Upload ke Sistem": import the job's rows through the backend, as the user."""
    job = await _owned(session, user, job_id, lock=True)
    if job.conversation_id is None:  # a sample of the master page (app/agent/sample.py)
        raise HTTPException(status.HTTP_409_CONFLICT, detail=SAMPLE)
    try:
        previous = await jobs.begin_commit(session, job)
    except jobs.JobError as exc:
        raise HTTPException(status.HTTP_409_CONFLICT, detail=str(exc)) from None
    try:
        outcome = await jobs.commit_job(session, store, backend, user, job, previous)
    except BackendError:
        raise HTTPException(status.HTTP_502_BAD_GATEWAY, detail=COMMIT_FAILED) from None
    match outcome:
        case jobs.Outcome.COMMITTED:
            return jobs.job_out(job)
        case jobs.Outcome.CHANGED:
            return _with_job(status.HTTP_409_CONFLICT, CHANGED, job)
        case jobs.Outcome.REJECTED:
            return _with_job(status.HTTP_422_UNPROCESSABLE_CONTENT, REJECTED, job)
        case jobs.Outcome.UNKNOWN:
            page = TEMPLATES[jobs.kind_of(job)].label
            return _with_job(status.HTTP_504_GATEWAY_TIMEOUT, UNKNOWN.format(page=page), job)
