import logging

from fastapi import FastAPI

from app.core.config import settings
from app.core.logging import configure_logging

configure_logging(settings.log_level)
logger = logging.getLogger(__name__)

# Fase 0: the OpenAI/Gemini chat endpoint was removed. The Anthropic agent,
# auth and the /ai/v1 routers arrive in Fase 1 (see CLAUDE.md).
app = FastAPI(title=settings.app_name)


@app.get("/health")
async def health() -> dict[str, str]:
    return {"status": "ok", "env": settings.app_env, "app": settings.app_name}
