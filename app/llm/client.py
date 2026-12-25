"""The Anthropic client: one per process, created at startup (lifespan dependency)."""

from collections.abc import AsyncIterator
from typing import Annotated

from anthropic import AsyncAnthropic
from fastapi import Depends

from app.core.config import Settings, get_settings


async def get_anthropic(
    settings: Annotated[Settings, Depends(get_settings, scope="lifespan")],
) -> AsyncIterator[AsyncAnthropic]:
    # pydantic-settings reads .env into Settings, not into os.environ, so a key from .env has
    # to be passed on. Without one the SDK finds credentials itself (ANTHROPIC_API_KEY, ...).
    key = settings.anthropic_api_key
    async with AsyncAnthropic(api_key=key.get_secret_value() if key else None) as client:
        yield client


AnthropicDep = Annotated[AsyncAnthropic, Depends(get_anthropic, scope="lifespan")]
