"""Every /ai/v1 route. A new feature module adds its router here."""

from fastapi import APIRouter

from app.api import chat, conversations, files, import_jobs, import_mappings, me

api_router = APIRouter(prefix="/ai/v1")
api_router.include_router(me.router)
api_router.include_router(conversations.router)
api_router.include_router(chat.router)
api_router.include_router(files.router)
api_router.include_router(import_jobs.router)
api_router.include_router(import_mappings.router)
