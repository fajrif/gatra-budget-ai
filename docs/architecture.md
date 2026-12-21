# Architecture (WIP)

## Hari 1 (bootstrap)
- FastAPI app (`app/main.py`)
- Config via env/pydantic-settings (`app/core/config.py`)
- JSON logging (`app/core/logging.py`)
- Placeholder chat endpoint (`app/api/chat.py`)
- Local infra via docker-compose: Postgres (pgvector) + Redis

## Target alur (minggu 1-2)
Request -> prompt builder (versioned) -> LLM provider (stream) -> structured output validation -> SSE response + observability log (token/TTFT/latency/cost).
