"""Template mappings (/ai/v1/import-mappings): the master page "Template Mapping" and the
"Simpan sebagai template" button of a chat card. Every user sees and uses every template; only
its maker or an admin renames or deletes it. A template is never edited otherwise: a changed
format is mapped again and saved under a new name.

Upload maps a sample file without a chat (app/agent/sample.py) and answers with its job, which
the dialog shows; saving it is the same POST as from a chat card.
"""

import logging
import uuid
from typing import Annotated

import anthropic
from fastapi import APIRouter, Form, HTTPException, Response, UploadFile, status

from app.agent import sample
from app.agent.chat import BUSY
from app.api.files import save_upload
from app.clients.backend import BackendDep
from app.core.config import SettingsDep
from app.core.security import CurrentUser, UserDep
from app.db.engine import SessionDep, SessionFactoryDep
from app.excel.templates import ImportKind
from app.files.storage import FileStoreDep
from app.imports import jobs, mappings
from app.llm import quota
from app.llm.client import AnthropicDep
from app.llm.usage import Usage
from app.models import ImportMapping
from app.repositories import import_jobs, import_mappings, token_usage
from app.schemas.import_job import ImportJobOut
from app.schemas.import_mapping import (
    ImportMappingList,
    ImportMappingOut,
    RenameMapping,
    SaveMapping,
)

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/import-mappings", tags=["import-mappings"])

NOT_FOUND = "Template mapping tidak ditemukan. Mungkin sudah dihapus."
JOB_NOT_FOUND = "Hasil mapping tidak ditemukan"


async def _found(
    session: SessionDep, mapping_id: uuid.UUID, *, lock: bool = False
) -> ImportMapping:
    saved = await import_mappings.get(session, mapping_id, lock=lock)
    if saved is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, detail=NOT_FOUND)
    return saved


def _bad_name(exc: mappings.BadName) -> HTTPException:
    taken = isinstance(exc, mappings.NameTaken)
    code = status.HTTP_409_CONFLICT if taken else status.HTTP_400_BAD_REQUEST
    return HTTPException(code, detail=str(exc))


@router.get("")
async def list_mappings(user: UserDep, session: SessionDep) -> ImportMappingList:
    saved = await import_mappings.list_all(session)
    return ImportMappingList(mappings=[mappings.mapping_out(item, user) for item in saved])


@router.get("/{mapping_id}")
async def read_mapping(
    mapping_id: uuid.UUID, user: UserDep, session: SessionDep
) -> ImportMappingOut:
    return mappings.mapping_out(await _found(session, mapping_id), user)


@router.post(
    "/upload",
    responses={
        422: {"description": "The AI could not map the file to this template; error says why"},
        429: {"description": "The user's daily token quota is used up"},
        502: {"description": "Claude could not be reached"},
    },
)
async def upload_sample(
    file: UploadFile,
    kind: Annotated[ImportKind, Form()],
    user: UserDep,
    session: SessionDep,
    settings: SettingsDep,
    store: FileStoreDep,
    backend: BackendDep,
    client: AnthropicDep,
    factory: SessionFactoryDep,
) -> ImportJobOut:
    """Map a sample file to the template the user chose, without a chat."""
    await quota.check(session, settings, user.user_id)
    source = await save_upload(file, user, session, settings, store)
    used = Usage()
    try:
        job = await sample.map_sample(
            session, client, backend, store, settings, user, source, kind, used
        )
    except sample.SampleNotMapped as exc:
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_CONTENT, detail=str(exc)) from None
    except anthropic.APIError:
        raise HTTPException(status.HTTP_502_BAD_GATEWAY, detail=BUSY) from None
    finally:
        await _count_tokens(factory, user, used)
    return jobs.job_out(job)


async def _count_tokens(factory: SessionFactoryDep, user: CurrentUser, used: Usage) -> None:
    """Add a sample's tokens to the user's day, in a session of its own: whatever state the
    mapping left the request's session in, the job it returns stays readable."""
    try:
        async with factory() as session:
            await token_usage.add(session, user.user_id, used)
            await session.commit()
    except Exception:
        logger.warning("could not count the tokens of a sample mapping", exc_info=True)


@router.post("", status_code=status.HTTP_201_CREATED)
async def save_mapping(
    body: SaveMapping, user: UserDep, session: SessionDep, backend: BackendDep
) -> ImportMappingOut:
    """Save how a job was mapped, under a new unique name."""
    job = await import_jobs.get_owned(session, user.user_id, body.job_id, lock=True)
    if job is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, detail=JOB_NOT_FOUND)
    try:
        saved = await mappings.save_from_job(session, backend, user, job, body.name)
    except mappings.BadName as exc:
        raise _bad_name(exc) from None
    except jobs.JobConflict as exc:
        raise HTTPException(status.HTTP_409_CONFLICT, detail=str(exc)) from None
    except jobs.JobError as exc:
        raise HTTPException(status.HTTP_400_BAD_REQUEST, detail=str(exc)) from None
    return mappings.mapping_out(saved, user)


@router.patch("/{mapping_id}")
async def rename_mapping(
    mapping_id: uuid.UUID, body: RenameMapping, user: UserDep, session: SessionDep
) -> ImportMappingOut:
    saved = await _found(session, mapping_id, lock=True)
    try:
        await mappings.rename(session, user, saved, body.name)
    except PermissionError as exc:
        raise HTTPException(status.HTTP_403_FORBIDDEN, detail=str(exc)) from None
    except mappings.BadName as exc:
        raise _bad_name(exc) from None
    return mappings.mapping_out(saved, user)


@router.delete("/{mapping_id}", status_code=status.HTTP_204_NO_CONTENT)
async def delete_mapping(mapping_id: uuid.UUID, user: UserDep, session: SessionDep) -> Response:
    """Cards made with it keep showing its name, cards that saved it lose it (they may be
    saved again); a message that named it keeps its chip."""
    saved = await _found(session, mapping_id, lock=True)
    _check_manager(saved, user)
    await import_mappings.clear_on_jobs(session, saved.id)
    await session.delete(saved)
    await session.commit()
    return Response(status_code=status.HTTP_204_NO_CONTENT)


def _check_manager(saved: ImportMapping, user: CurrentUser) -> None:
    if not mappings.can_manage(saved, user):
        raise HTTPException(status.HTTP_403_FORBIDDEN, detail=mappings.NOT_YOURS)
