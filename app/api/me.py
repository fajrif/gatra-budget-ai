"""GET /ai/v1/me: who the token belongs to."""

import uuid

from fastapi import APIRouter
from pydantic import BaseModel

from app.core.security import Role, UserDep

router = APIRouter(tags=["me"])


class MeOut(BaseModel):
    user_id: uuid.UUID
    email: str
    role: Role
    is_admin: bool


@router.get("/me")
async def read_me(user: UserDep) -> MeOut:
    return MeOut(user_id=user.user_id, email=user.email, role=user.role, is_admin=user.is_admin)
