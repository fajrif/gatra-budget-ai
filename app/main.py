from fastapi import FastAPI

from app.api.router import api_router
from app.core.config import get_settings
from app.core.errors import install_error_handlers
from app.core.logging import configure_logging
from app.core.request_id import RequestIdMiddleware

settings = get_settings()
configure_logging(settings.log_level)

# Caddy (production) and the Vite proxy (dev) forward /ai/* unchanged, so every route lives
# under /ai, the OpenAPI docs too. Without openapi_url (production) there are no docs.
docs_enabled = settings.app_env != "production"
app = FastAPI(
    title=settings.app_name,
    openapi_url="/ai/openapi.json" if docs_enabled else None,
    docs_url="/ai/docs",
    redoc_url=None,
)
install_error_handlers(app)
app.add_middleware(RequestIdMiddleware)
app.include_router(api_router)


@app.get("/ai/health")
async def health() -> dict[str, str]:
    return {"status": "ok", "env": settings.app_env, "app": settings.app_name}
