# Architecture

Ringkasan untuk orientasi. Aturan yang berlaku ada di `../CLAUDE.md`.

## Alur

```
Browser (SPA) --/api/*--> Caddy --> backend (Go Fiber :8080)
            \--/ai/*----> Caddy --> ai (FastAPI :8000) --> Anthropic API
                                      |-> http://backend:8080/api/*  (token user diteruskan)
                                      |-> DB gatra_budget_ai         (role gatra_agent)
                                      \-> DB backend, view ai_ro.*   (role gatra_agent_ro, admin SQL)
```

Satu giliran chat: pesan user (dengan tanggal hari ini, file, dan template yang disebut) -> loop tool streaming (`app/agent/chat.py`, maks 15 putaran) -> event SSE (`text_delta`, `tool_start`/`tool_end`, `table`, `import_proposal`, `usage`, `done`) -> pesan dan pemakaian token disimpan dalam satu transaksi -> satu baris log `chat turn` (token, latency, TTFT, request id Anthropic).

## Bagian utama

- Data: tool baca memanggil backend dengan token user, angka dijumlahkan di Python, tabel dikirim sebagai dataset.
- Excel: `inspect_file`/`read_rows` -> `apply_mapping` atau `apply_template` -> job import (validasi lokal lalu `dry_run` backend) -> kartu -> tombol "Upload ke Sistem" (endpoint, bukan tool).
- Operasional: kuota token harian per user, tugas retensi di lifespan, request id di setiap log.

## Deploy

Image `Dockerfile`, service `ai-migrate` dan `ai` di `docker-compose.prod.yml` root, rute Caddy `/ai/*`. Lihat `../README.md` bagian Deploy.
