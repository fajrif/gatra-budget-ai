# Decisions (WIP)

- 2026-12-21: Gunakan FastAPI + Pydantic karena cocok untuk tool schema/structured output dan nyambung dengan pengalaman existing.
- 2026-12-21: Siapkan Postgres+pgvector dan Redis dari awal (RAG/state) walau belum dipakai Hari 1.
- 2026-12-21: Provider LLM dibungkus interface agar bisa ganti provider/model (reliability/cost).
- 2026-12-21: Jangan simpan secret di repo; pakai `.env` lokal (gitignored).
