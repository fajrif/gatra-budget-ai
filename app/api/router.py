"""Every /ai/v1 route. A new feature module adds its router here."""

from fastapi import APIRouter

from app.api import me

api_router = APIRouter(prefix="/ai/v1")
api_router.include_router(me.router)
