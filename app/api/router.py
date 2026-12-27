"""Every /ai/v1 route. A new feature module adds its router here."""

from fastapi import APIRouter, Depends

from app.api import chat, conversations, files, import_jobs, import_mappings, me
from app.retention import retention_task

# retention_task runs the periodic retention sweep from startup to shutdown. It hangs on this
# router, not on the app, so GET /ai/health does not need it.
api_router = APIRouter(prefix="/ai/v1", dependencies=[Depends(retention_task, scope="lifespan")])
api_router.include_router(me.router)
api_router.include_router(conversations.router)
api_router.include_router(chat.router)
api_router.include_router(files.router)
api_router.include_router(import_jobs.router)
api_router.include_router(import_mappings.router)
