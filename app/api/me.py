"""GET /ai/v1/me: who the token belongs to. GET /ai/v1/me/usage: what they used of the AI,
for the profile page."""

import uuid
from datetime import date, datetime, time, timedelta

from fastapi import APIRouter
from pydantic import BaseModel, Field

from app.core.clock import WIB, today_wib
from app.core.config import SettingsDep
from app.core.security import Role, UserDep
from app.db.engine import SessionDep
from app.llm.usage import Usage
from app.repositories import token_usage

router = APIRouter(tags=["me"])

USAGE_DAYS = 30  # today included


class MeOut(BaseModel):
    user_id: uuid.UUID
    email: str
    role: Role
    is_admin: bool


class UsageDay(BaseModel):
    day: date
    requests: int = Field(description="Model responses")
    counted_tokens: int = Field(description="What the quota counts: input + cache writes + output")
    input_tokens: int
    cache_creation_input_tokens: int
    cache_read_input_tokens: int
    output_tokens: int


class UsageOut(BaseModel):
    today: date = Field(description="WIB")
    daily_limit: int = Field(description="Tokens per day; 0: no limit")
    used_today: int = Field(description="Counted tokens used today")
    resets_at: datetime = Field(description="The next 00.00 WIB")
    days: list[UsageDay] = Field(description="The last 30 days with any use, newest first")
    chat_retention_days: int = Field(description="Idle conversations are deleted after this")
    file_ttl_days: int = Field(description="Uploaded and converted files can be used this long")


@router.get("/me")
async def read_me(user: UserDep) -> MeOut:
    return MeOut(user_id=user.user_id, email=user.email, role=user.role, is_admin=user.is_admin)


@router.get("/me/usage")
async def read_usage(user: UserDep, session: SessionDep, settings: SettingsDep) -> UsageOut:
    today = today_wib()
    rows = await token_usage.since(session, user.user_id, today - timedelta(days=USAGE_DAYS - 1))
    days = []
    for row in rows:
        used = Usage(**{name: getattr(row, name) for name in token_usage.COUNTS})
        days.append(UsageDay(day=row.day, counted_tokens=used.counted, **used.as_dict()))
    return UsageOut(
        today=today,
        daily_limit=settings.ai_daily_token_limit,
        used_today=next((d.counted_tokens for d in days if d.day == today), 0),
        resets_at=datetime.combine(today + timedelta(days=1), time(), WIB),
        days=days,
        chat_retention_days=settings.ai_chat_retention_days,
        file_ttl_days=settings.ai_file_ttl_days,
    )
