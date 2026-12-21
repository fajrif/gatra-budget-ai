import logging

from fastapi import FastAPI

from app.api.chat import router as chat_router
from app.core.config import settings
from app.core.logging import configure_logging

configure_logging(settings.log_level)
logger = logging.getLogger(__name__)

app = FastAPI(title=settings.app_name)
app.include_router(chat_router)


@app.get("/health")
async def health() -> dict[str, str]:
    return {"status": "ok", "env": settings.app_env, "app": settings.app_name}


@app.on_event("startup")
async def on_startup() -> None:
    logger.info("app_startup", extra={"env": settings.app_env, "app": settings.app_name})
