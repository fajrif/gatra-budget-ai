# syntax=docker/dockerfile:1
# The AI service image, built by the root docker-compose.prod.yml for two services: ai-migrate
# (`alembic upgrade head`, once per deploy) and ai (uvicorn). See ../README-DEPLOYMENT.md.
#
# Both stages use the same Python image: the virtualenv made in the first points at its
# interpreter (/usr/local/bin/python3.13), so the second must have it at the same path.
ARG PYTHON_IMAGE=python:3.13-slim-bookworm

FROM ${PYTHON_IMAGE} AS builder
# The uv the lockfile was made with; bump it together with the local one.
COPY --from=ghcr.io/astral-sh/uv:0.5.9 /uv /bin/uv
ENV UV_COMPILE_BYTECODE=1 UV_LINK_MODE=copy UV_PYTHON_DOWNLOADS=0
WORKDIR /app
# Dependencies only, exactly as uv.lock has them (no dev group). The project itself is not a
# package, so the source is copied into the final stage as files.
RUN --mount=type=cache,target=/root/.cache/uv \
    --mount=type=bind,source=uv.lock,target=uv.lock \
    --mount=type=bind,source=pyproject.toml,target=pyproject.toml \
    uv sync --locked --no-dev --no-install-project

FROM ${PYTHON_IMAGE}
RUN groupadd --system --gid 999 app \
    && useradd --system --uid 999 --gid app --home-dir /app --no-create-home app
WORKDIR /app
COPY --from=builder --chown=app:app /app/.venv ./.venv
COPY --chown=app:app alembic.ini ./
COPY --chown=app:app migrations ./migrations
COPY --chown=app:app app ./app
# Uploaded and converted files (AI_DATA_DIR). A new named volume mounted here takes this
# folder's owner, so the service can write to it without root.
RUN mkdir -p /app/data && chown app:app /app/data
ENV PATH="/app/.venv/bin:$PATH" \
    PYTHONUNBUFFERED=1 \
    APP_ENV=production \
    AI_DATA_DIR=/app/data
USER app
EXPOSE 8000
HEALTHCHECK --interval=30s --timeout=5s --start-period=20s --retries=3 \
    CMD ["python", "-c", "import urllib.request; urllib.request.urlopen('http://127.0.0.1:8000/ai/health', timeout=3)"]
# Behind Caddy on the compose network only, so its X-Forwarded-* headers are trusted.
CMD ["uvicorn", "app.main:app", "--host", "0.0.0.0", "--port", "8000", "--proxy-headers", "--forwarded-allow-ips", "*"]
