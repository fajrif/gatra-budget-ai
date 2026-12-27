# Decisions (WIP)

- 2026-12-21: Gunakan FastAPI + Pydantic karena cocok untuk tool schema/structured output dan nyambung dengan pengalaman existing.
- 2026-12-21: Siapkan Postgres+pgvector dan Redis dari awal (RAG/state) walau belum dipakai Hari 1.
- 2026-12-21: Provider LLM dibungkus interface agar bisa ganti provider/model (reliability/cost).
- 2026-12-21: Jangan simpan secret di repo; pakai `.env` lokal (gitignored).
- 2026-12-27: Hari 1 memakai pgvector dan Redis, tetapi keduanya tidak terpakai. Pengembangan berjalan native dengan Postgres Homebrew. `docker-compose.yml` lokal dihapus, dan Docker hanya dipakai untuk image produksi (Segmen 25).
- 2026-12-27: Database AI (`gatra_budget_ai`) berada di container Postgres yang sama dengan backend, tetapi dengan role sendiri, dan skemanya dikelola Alembic di repo ini. Data bisnis hanya dibaca lewat view `ai_ro` (role read-only) atau API backend dengan token user. Jalur RAG nanti: image `db` diganti `pgvector/pgvector:pg17`, atau `gatra_budget_ai` dipindah ke container sendiri.
- 2026-12-27: Di produksi, layanan AI hanya menerima `JWT_SECRET` dari `.env` backend. Secret lain ada di `.env.ai`, sehingga container AI tidak memegang password database backend.
