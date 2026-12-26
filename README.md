# gatra-budget-ai

Layanan asisten AI untuk Gatra Budget (FastAPI, Python 3.13, `uv`). Layanan ini menjawab pertanyaan tentang data proyek lewat agen Claude dengan tool, dan menyajikan jawabannya sebagai SSE ke frontend `/assistant`.

Fitur yang sudah ada sampai Segmen 11 (loop tool):
- Percakapan tersimpan di database `gatra_budget_ai` (daftar, buat, ubah nama, hapus, cari, riwayat pesan).
- Chat dengan Claude lewat SSE, adaptive thinking, dan effort per pesan.
- Loop tool: model meminta tool, server menjalankannya, lalu hasilnya dikembalikan ke model (`list_projects`).

Fitur yang belum ada: unggah file Excel, impor lewat `import-jobs`, dan tool SQL admin (lihat `CLAUDE.md`).

## Prasyarat

- Python 3.13 dan [uv](https://docs.astral.sh/uv/)
- PostgreSQL lokal di `localhost:5432` (Homebrew; PG 17 di produksi)
- `gatra-budget-backend` berjalan di `:8080` (dipakai untuk data proyek)
- Akses Anthropic: `ANTHROPIC_API_KEY`, atau `ant auth login`

Docker tidak diperlukan untuk pengembangan. Dipakai hanya untuk uji image sebelum deploy.

## Setup

1. Salin konfigurasi dan isi nilainya:
   ```bash
   cp .env.example .env
   ```
   `JWT_SECRET` harus sama dengan `JWT_SECRET` di `gatra-budget-backend/.env`. Jangan commit `.env`.

2. Buat role dan database AI. Jalankan setelah migrasi backend `029` (yang membuat schema `ai_ro`), sebagai superuser:
   ```bash
   psql -v agent_pw='...' -v ro_pw='...' -v app_db=gatra_budget_db -v app_user=deployer \
        -d postgres -f scripts/setup_ai_db.sql
   ```
   Password berupa hex saja (`openssl rand -hex 24`), karena masuk ke URL.

3. Pasang dependensi dan terapkan migrasi:
   ```bash
   uv sync --all-groups
   uv run alembic upgrade head
   ```

4. Jalankan server:
   ```bash
   uv run uvicorn app.main:app --reload --port 8000
   ```

Cek kesehatan layanan:
```bash
curl http://127.0.0.1:8000/ai/health
```

Dokumentasi API (hanya di lingkungan selain `production`): `http://127.0.0.1:8000/ai/docs`.

## Konfigurasi

Semua nilai dibaca dari `.env` lewat `app/core/config.py`.

| Variabel | Default | Keterangan |
|---|---|---|
| `APP_ENV` | `local` | `local`, `test`, atau `production`. Di `production`, dokumentasi API dimatikan. |
| `LOG_LEVEL` | `INFO` | |
| `ANTHROPIC_API_KEY` | kosong | Kosong: SDK memakai kredensial dari `ant auth login`. |
| `LLM_MODEL` | `claude-haiku-5-5` | Model yang dipakai. |
| `LLM_EFFORT` | `low` | Effort default: `low`, `medium`, `high`, `xhigh`, atau `max`. Frontend bisa memilih per pesan. |
| `JWT_SECRET` | (wajib) | Sama dengan backend. Token diverifikasi lokal (HS256). |
| `BACKEND_BASE_URL` | `http://localhost:8080` | Backend Go. Dipanggil dengan token pengguna, bukan akun layanan. |
| `BACKEND_TIMEOUT_SECONDS` | `30` | |
| `AI_DATABASE_URL` | `...gatra_agent@localhost:5432/gatra_budget_ai` | Database milik layanan ini (baca dan tulis). |
| `AI_READONLY_DATABASE_URL` | kosong | Role `gatra_agent_ro`, hanya untuk schema `ai_ro` (tool SQL admin, belum dipakai). |
| `TEST_AI_DATABASE_URL` | kosong | Database uji. Harus berakhiran `_test`. |
| `AI_DATA_DIR` | `data` | Lokasi file unggahan (belum dipakai). |
| `AI_MAX_UPLOAD_MB` | `10` | Batas ukuran unggahan. |

## Rute

Semua rute berada di bawah `/ai/v1` dan memerlukan `Authorization: Bearer <jwt>`. Setiap percakapan dan pesan dibatasi ke `user_id` pemilik token.

| Metode | Path | Keterangan |
|---|---|---|
| GET | `/ai/v1/me` | Identitas pengguna dari token |
| GET | `/ai/v1/conversations` | Daftar percakapan, terbaru dulu. `?q=` mencari judul dan isi pesan. |
| POST | `/ai/v1/conversations` | Buat percakapan (201) |
| PATCH | `/ai/v1/conversations/{id}` | Ubah nama |
| DELETE | `/ai/v1/conversations/{id}` | Hapus (204). Orang lain mendapat 404. |
| GET | `/ai/v1/conversations/{id}/messages` | Riwayat pesan |
| POST | `/ai/v1/conversations/{id}/chat` | Kirim pesan dan terima jawaban sebagai SSE |

Pesan ke `chat` berisi `message` (1 sampai 20.000 karakter), `file_ids` (harus kosong; lampiran belum didukung dan dijawab 400), dan `effort`. Jika percakapan masih punya giliran yang berjalan, server menjawab 409.

### Event SSE

Urutan event dalam satu giliran:

- `meta`: percakapan, pesan pengguna yang tersimpan, dan ID jawaban asisten.
- `text_delta`: potongan teks jawaban (berulang).
- `tool_start` dan `tool_end`: tool yang sedang dan selesai dijalankan.
- `usage`: jumlah token input dan output.
- `done`: giliran selesai, dengan `stop_reason`.
- `error`: gagal atau ditolak. Berisi pesan yang bisa dicoba lagi atau tidak.

Satu giliran berjalan sampai `stop_reason` bukan `tool_use`, atau sampai 15 permintaan ke model (`MAX_ROUNDS`).

## Tools

| Nama | Fungsi |
|---|---|
| `list_projects` | Daftar proyek beserta status kontrak. Filter `contract_status` dan `search`. Hasilnya memuat jumlah dan total nilai pekerjaan yang sudah dihitung di Python. |

Tool dideklarasikan di `app/agent/tools/`. Setiap tool punya model input Pydantic, handler async, dan label untuk chip di UI. Input yang tidak valid atau error backend dikembalikan ke model sebagai `tool_result` dengan `is_error`.

## Test dan lint

```bash
uv run pytest           # 57 test, tanpa memanggil API Anthropic (client di-stub)
uv run ruff check .
uv run pyright
```

Tes yang butuh database memakai `TEST_AI_DATABASE_URL`. Jika variabel ini kosong, tes itu dilewati. Nama database harus berakhiran `_test`, dan tes menolak database lain. Jangan jalankan eksperimen di `gatra_budget_ai`.

## Struktur

```
app/
  main.py             aplikasi FastAPI, lifespan, /ai/health
  core/               config, logging, error handler, JWT (security)
  db/                 engine async dan dependency sesi
  models/             tabel conversations, messages, stored_files, import_jobs
  repositories/       query ke database (conversations, messages)
  schemas/            bentuk request dan response
  api/                rute: me, conversations, chat (SSE)
  agent/              giliran chat, loop tool, system prompt
    tools/            registry dan tool (list_projects)
  clients/backend.py  klien HTTP ke backend (token pengguna diteruskan)
  llm/client.py       AsyncAnthropic sebagai dependency
migrations/           Alembic (0001 tabel awal, 0002 kolom effort)
scripts/setup_ai_db.sql  role dan database (dijalankan sekali oleh superuser)
tests/                pytest, dengan fake_claude.py dan fake_backend.py
```

## Aturan penting

- Layanan ini tidak menulis ke `gatra_budget_db`. Perubahan data hanya lewat API backend dengan token pengguna.
- Riwayat percakapan bersifat append-only. Blok `thinking` dikirim ulang apa adanya.
- Angka dihitung di Python, bukan oleh model.
- Model tidak punya tool penulisan.

## Catatan

- `docker-compose.yml` masih berisi konfigurasi dari eksperimen awal (`agent_harness`, port 55432). Tidak dipakai untuk pengembangan dan belum diperbarui.
- `docs/architecture.md` dan `docs/decisions.md` masih catatan Hari 1 dan belum mencerminkan desain sekarang. Sumber desain yang berlaku adalah `CLAUDE.md`.
