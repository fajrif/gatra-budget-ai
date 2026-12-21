# Agent Harness (Learning Project)

Learning project untuk membangun AI agent yang andal di produksi (fokus: harness engineering: context, tools, memory, orchestration, eval, observability, guardrail).

## Prasyarat
- Python 3.13
- [uv](https://docs.astral.sh/uv/)
- Docker + Docker Compose

## Setup (Hari 1 / bootstrap)
```bash
cd ~/gatra/agent_harness
cp .env.example .env   # isi LLM_API_KEY nanti (JANGAN commit .env)
uv sync --all-groups
docker compose up -d
uv run uvicorn app.main:app --reload
```

Cek:
```bash
curl http://127.0.0.1:8000/health
```

## Test
```bash
uv run pytest
uv run ruff check .
```

## Status
- [x] Hari 1: bootstrap project, config, logging, docker-compose (Postgres+pgvector, Redis), health endpoint
- [ ] Hari 2: LLM streaming (SSE) `/v1/chat`
- [ ] Hari 3: structured output + prompt versioning
- [ ] Hari 4: observability (token/TTFT/latency/cost) + retry/fallback
- [ ] Hari 5: tests/docs/smoke test

## Catatan
- Jangan commit `.env` / secret.
- Folder ini untuk belajar; jangan hubungkan ke proyek Lumora/DB produksi.
