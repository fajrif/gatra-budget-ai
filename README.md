# gatra-budget-ai

Layanan asisten AI untuk Gatra Budget (FastAPI, Python 3.13, `uv`). Asisten ini menjawab pertanyaan tentang data proyek dengan agen Claude dan tool, membaca file Excel yang dilampirkan, dan menyajikan jawabannya sebagai SSE ke halaman `/assistant` di frontend.

Rencana lengkap ada di `CLAUDE.md` dan di rencana kerja (`~/.claude/plans/warm-petting-haven-…md`). Ringkasannya ada di bagian Roadmap.

## Roadmap

Status per Segmen, dengan commit sebagai bukti kode yang sudah ada. Satu fase dikerjakan satu per satu: fase berikutnya mulai setelah disetujui.

### Fase 0: Persiapan dan desain

| Status | Isi |
|---|---|
| Selesai | Desain halaman, prasyarat backend (`?dry_run=true`, `?month=`, migrasi `029` untuk schema `ai_ro`), dan `CLAUDE.md` |

### Fase 1: Fondasi

| Segmen | Isi | Status |
|---|---|---|
| 0–10 | Konfigurasi, auth JWT, database dan Alembic, lifespan, `BackendClient`, CRUD percakapan, chat SSE | Selesai |
| 10b | Profil model dan effort per pesan (`messages.effort`) | Selesai |
| Deploy | Dockerfile, `docker-compose.prod.yml`, Caddy | Selesai di Segmen 25 |

### Fase 2: Chat data

| Segmen | Isi | Status |
|---|---|---|
| 11 | Loop tool (maks 15 putaran), `list_projects`, event `tool_start` dan `tool_end` | Selesai (`415fb46`) |
| 12 | Dataset dan `show_table` (event `table`), `list_invoices`, tanggal hari ini (WIB) | Selesai (`3bf2300`, berjudul "Segmen 13 create other tools") |
| 13 | Tool data pengguna: `list_transactions`, `list_cost_operations`, `list_project_groups`, `list_master_data`, dan `group_by` | Selesai (`f7660da`) |
| 14 | Tool laporan admin: `get_monthly_report`, `get_projects_summary`, `get_project_summary`, `get_operational_summary` | Selesai (`1d4d97c`) |
| 15 | Tool SQL admin: `describe_views`, `run_sql`, dengan guard sqlglot dan role `gatra_agent_ro` | Selesai (`2473fff`) |

### Fase 3: Konversi Excel ke template

| Segmen | Isi | Status |
|---|---|---|
| 16 | Unggah dan unduh file, `file_ids` di chat (Alembic `0003`) | Selesai (`21525c8`) |
| 17 | `inspect_file` dan `read_rows`: pembaca xlsx, xls, dan csv, deteksi header | Selesai (`5c6f9bd`) |
| 18 | `app/excel/templates.py` dan `normalize.py`: spesifikasi 4 template, normalisasi tanggal, angka, dan periode | Selesai (`668e7fe`) |
| 19 | `references.py` (pencocokan master dengan rapidfuzz) dan `validate.py` (validasi lokal, lalu `dry_run` ke backend) | Selesai (`9d8cadf`) |
| 20 | `apply_mapping` dan `patch_rows`, tabel `import_jobs`, event `import_proposal` | Selesai (`26b9b51`) |
| 21 | `writer.py`: file `.xlsx` sesuai layout template, ditulis ulang setiap job dicek | Selesai (`fcb2698`) |
| 22 | Endpoint kartu: `POST /ai/v1/import-jobs/{id}/commit` (tombol "Upload ke Sistem", bukan LLM) dan tombol perbaikan | Selesai (`a55c199`) |
| 23 | Template mapping (`import_mappings`, Alembic `0004`), mention `@"nama"`, Upload Template, simpan otomatis setelah upload | Selesai (`1e89b5f`, `c7bb2c7`) |

### Fase 4: Frontend

Route `/assistant`, `src/api/ai.ts`, parser SSE, halaman dan komponen chat, tab percakapan, pemilih effort, kartu import, dan halaman Template Mapping. Status: selesai di `gatra-budget-frontend` (dibangun di atas mock mulai `4198944`, lalu disambungkan ke layanan ini).

### Fase 5: Observability, dokumentasi, dan deploy

| Segmen | Isi | Status |
|---|---|---|
| 24 | Log JSON per giliran (token, latency, TTFT, jumlah tool), kuota token harian, tugas retensi, kartu pemakaian di profil | Selesai (`9844806`, `1f0c371`) |
| 25 | Dockerfile, compose produksi, Caddy, smoke test image, dokumentasi deploy | Selesai (branch `feat/seg25_deploy`) |
| 26 | Sheet melebar (blok per bulan), kolom hitungan, nomor urut, cek invoice yang sudah ada | Selesai (branch `feat/wide_format_mapping`) |

### Sedang dikerjakan

Tidak ada. Semua segmen rencana (Fase 0 sampai 5) selesai.

## Prasyarat

- Python 3.13 dan [uv](https://docs.astral.sh/uv/)
- PostgreSQL lokal di `localhost:5432` (Homebrew; PG 17 di produksi)
- `gatra-budget-backend` berjalan di `:8080` (dipakai untuk data)
- Akses Anthropic: `ANTHROPIC_API_KEY`, atau `ant auth login`

Docker tidak diperlukan untuk pengembangan, hanya untuk image produksi (lihat Deploy).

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
| `AI_READONLY_DATABASE_URL` | kosong | Role `gatra_agent_ro`, hanya untuk schema `ai_ro`. Mengaktifkan tool SQL admin. |
| `TEST_AI_DATABASE_URL` | kosong | Database uji. Harus berakhiran `_test`. |
| `AI_DATA_DIR` | `data` | Lokasi file unggahan (`uploads/{user_id}/`). |
| `AI_MAX_UPLOAD_MB` | `10` | Batas ukuran unggahan. Di produksi, batas Caddy `/ai/*` 15MB ikut dinaikkan bila ini dinaikkan. |
| `AI_FILE_TTL_DAYS` | `7` | Umur file unggahan dan hasil konversi. |
| `AI_DAILY_TOKEN_LIMIT` | `1000000` | Kuota token per user per hari WIB (input + tulis cache + output). `0`: tanpa batas. |
| `AI_CHAT_RETENTION_DAYS` | `180` | Percakapan yang tidak aktif selama ini dihapus. |
| `AI_RETENTION_INTERVAL_HOURS` | `24` | Jarak antar sapuan retensi di dalam layanan. `0`: tidak pernah. |

## Rute

Semua rute berada di bawah `/ai/v1` dan memerlukan `Authorization: Bearer <jwt>`. Percakapan, pesan, dan file dibatasi ke `user_id` pemilik token.

| Metode | Path | Keterangan |
|---|---|---|
| GET | `/ai/v1/me` | Identitas pengguna dari token |
| GET | `/ai/v1/me/usage` | Pemakaian token 30 hari terakhir, kuota, dan masa simpan (kartu di halaman profil) |
| GET | `/ai/v1/conversations` | Daftar percakapan, terbaru dulu. `?q=` mencari judul dan isi pesan. |
| POST | `/ai/v1/conversations` | Buat percakapan (201) |
| PATCH | `/ai/v1/conversations/{id}` | Ubah nama |
| DELETE | `/ai/v1/conversations/{id}` | Hapus (204), beserta file lampirannya. Orang lain mendapat 404. |
| GET | `/ai/v1/conversations/{id}/messages` | Riwayat pesan |
| POST | `/ai/v1/conversations/{id}/chat` | Kirim pesan dan terima jawaban sebagai SSE |
| POST | `/ai/v1/files` | Unggah file (`multipart`, field `file`): xlsx, xls, atau csv. Tipe dicek dari isi, bukan nama. |
| GET | `/ai/v1/files/{id}/download` | Unduh file milik sendiri. File kedaluwarsa atau hilang: 404. |
| GET | `/ai/v1/import-jobs/{id}` | Kartu import beserta barisnya |
| PATCH | `/ai/v1/import-jobs/{id}/rows` | Tombol perbaikan di kartu |
| POST | `/ai/v1/import-jobs/{id}/commit` | "Upload ke Sistem": satu-satunya jalan baris masuk ke backend |
| GET | `/ai/v1/import-mappings` | Daftar template mapping (semua pengguna) |
| GET | `/ai/v1/import-mappings/{id}` | Detail template |
| POST | `/ai/v1/import-mappings` | Simpan job yang bersih sebagai template (201) |
| POST | `/ai/v1/import-mappings/upload` | Upload Template: petakan file contoh tanpa percakapan |
| PATCH, DELETE | `/ai/v1/import-mappings/{id}` | Ubah nama atau hapus (pembuat atau admin) |

Body `chat` berisi `message` (1 sampai 20.000 karakter), `file_ids` (maks 5, file milik pengguna yang belum kedaluwarsa dan belum dipakai percakapan lain), `mapping_ids` (template yang disebut dengan `@"nama"`), dan `effort`. Jika percakapan masih punya giliran yang berjalan, server menjawab 409. Jika kuota harian habis, chat dan Upload Template menjawab 429 dengan pesan untuk pengguna.

### Event SSE

Urutan event dalam satu giliran:

- `meta`: percakapan, pesan pengguna yang tersimpan, dan ID jawaban asisten.
- `text_delta`: potongan teks jawaban (berulang).
- `tool_start` dan `tool_end`: tool yang sedang dan selesai dijalankan.
- `table`: tabel dari dataset tool, dengan data asli dari server.
- `import_proposal`: kartu import dari `apply_mapping`, `apply_template`, atau `patch_rows`.
- `usage`: jumlah token input dan output.
- `done`: giliran selesai, dengan `stop_reason`.
- `error`: gagal atau ditolak. Berisi pesan yang bisa dicoba lagi atau tidak.

Satu giliran berjalan sampai `stop_reason` bukan `tool_use`, atau sampai 15 permintaan ke model (`MAX_ROUNDS`).

## Tools

Ada dua set tetap. Set pertama untuk semua pengguna, set kedua untuk admin dengan tool SQL. Urutannya tetap agar cache prompt tidak rusak.

| Nama | Untuk | Fungsi |
|---|---|---|
| `list_projects` | semua | Daftar proyek beserta status kontrak dan total nilai pekerjaan |
| `list_project_groups` | semua | Daftar group proyek |
| `list_invoices` | semua | Invoice dengan filter status, bulan, periode, dan metode |
| `list_transactions` | semua | Transaksi proyek, dengan `group_by` |
| `list_cost_operations` | semua | Beban operasional |
| `list_master_data` | semua | Master data (klien, jenis kontrak, jenis biaya, dan lainnya) |
| `show_table` | semua | Menampilkan dataset sebagai tabel. Server mengirim baris aslinya. |
| `inspect_file` | semua | Sheet, baris header, kolom, dan contoh nilai dari file yang dilampirkan |
| `read_rows` | semua | Membaca baris tambahan dari file yang dilampirkan (maks 50 baris) |
| `apply_mapping` | semua | Mengubah sheet menjadi baris salah satu dari 4 template, lalu mengecek semuanya (kartu import) |
| `apply_template` | semua | Sama, tetapi dengan template mapping tersimpan yang disebut atau ditawarkan |
| `patch_rows` | semua | Memperbaiki sel, mengganti nilai, atau membuang baris di job, lalu mengecek ulang |
| `get_monthly_report` | admin | Laporan bulanan (kas atau periode) |
| `get_projects_summary` | admin | Ringkasan seluruh proyek |
| `get_project_summary` | admin | Ringkasan satu proyek |
| `get_operational_summary` | admin | Ringkasan beban operasional |
| `describe_views` | admin | Daftar view `ai_ro` dan kolomnya |
| `run_sql` | admin | Satu SELECT pada view `ai_ro`, dengan guard sqlglot dan transaksi read-only |

Tool dideklarasikan di `app/agent/tools/`. Setiap tool punya model input Pydantic, handler async, dan label untuk chip di UI. Input yang tidak valid atau error backend dikembalikan ke model sebagai `tool_result` dengan `is_error`. Angka dijumlahkan di Python, bukan oleh model.

## Test dan lint

```bash
uv run pytest           # 384 test; Anthropic dan backend dipalsukan
uv run ruff check .
uv run pyright
```

Tes yang butuh database memakai `TEST_AI_DATABASE_URL`. Jika variabel ini kosong, tes itu dilewati. Nama database harus berakhiran `_test`, dan tes menolak database lain. Tes dengan role `gatra_agent_ro` asli juga dilewati jika `AI_READONLY_DATABASE_URL` kosong. Jangan jalankan eksperimen di `gatra_budget_ai`.

## Struktur

```
app/
  main.py               aplikasi FastAPI, middleware request id, /ai/health
  retention.py          sapuan retensi (tugas lifespan dan `python -m app.retention`)
  core/                 config, logging JSON, request id, jam WIB, error handler, JWT
  db/                   engine async, sesi, dan engine read-only (readonly.py)
  models/               conversations, messages, stored_files, import_jobs, import_mappings, token_usage
  repositories/         query ke database per tabel
  schemas/              bentuk request dan response
  api/                  rute: me, conversations, chat (SSE), files, import_jobs, import_mappings
  agent/                giliran chat, loop tool, system prompt, pemetaan file contoh (sample.py)
    tools/              registry, toolset, dan tool per domain
  excel/                baca, inspeksi, template, normalisasi, referensi, validasi, mapping, writer
  imports/              job import, tombol perbaikan, template mapping
  files/                penyimpanan, unggah, dan file yang dilampirkan
  clients/backend.py    klien HTTP ke backend (token pengguna diteruskan)
  llm/                  AsyncAnthropic, hitungan token (usage.py), kuota harian (quota.py)
migrations/             Alembic 0001 sampai 0005 (tabel awal, effort, sheet_count, import_mappings, token_usage)
scripts/setup_ai_db.sql role dan database (dijalankan sekali oleh superuser)
tests/                  pytest, dengan fake_claude.py dan fake_backend.py
Dockerfile              image produksi (lihat Deploy)
```

## Aturan penting

- Layanan ini tidak menulis ke `gatra_budget_db`. Perubahan data hanya lewat API backend dengan token pengguna.
- Riwayat percakapan bersifat append-only. Blok `thinking` dikirim ulang apa adanya.
- Model tidak punya tool tulis. Upload ke sistem hanya lewat tombol konfirmasi di kartu import.
- Isi sel Excel diperlakukan sebagai data, bukan instruksi.
- Setiap percakapan, file, dan job dibatasi ke `user_id` pemiliknya.

## Deploy

Produksi memakai `docker-compose.prod.yml` di root monorepo. Langkah lengkap, termasuk urutan deploy pertama, ada di `../README-DEPLOYMENT.md`.

- `Dockerfile`: dua tahap. Tahap pertama memasang dependensi dari `uv.lock` (tanpa grup dev). Tahap kedua menjalankan `python:3.13-slim-bookworm` sebagai user `app` (uid 999), dengan `HEALTHCHECK` ke `/ai/health`. `.dockerignore` menjaga `.env`, `tests/`, dan `data/` di luar image.
- Service `ai-migrate` menjalankan `alembic upgrade head` sekali setiap deploy. Service `ai` baru mulai setelah itu berhasil. File unggahan ada di volume `ai-data` (`/app/data`).
- Konfigurasi dibaca dari `.env.ai` (contoh: `../.env.ai.example`). `JWT_SECRET` diambil dari `.env` backend.
- Caddy meneruskan `/ai/*` dengan `flush_interval -1` agar SSE langsung sampai, dan membatasi body 15MB.
- Log: `docker compose -f docker-compose.prod.yml logs -f ai` (satu baris `chat turn` per giliran). Retensi manual: `docker compose -f docker-compose.prod.yml exec ai python -m app.retention --dry-run`.

Smoke test image secara lokal (opsional), dengan `.env` berisi database uji:

```bash
docker build -t gatra-budget-ai:smoke .
docker run --rm -p 8002:8000 --env-file <file env> gatra-budget-ai:smoke
curl http://127.0.0.1:8002/ai/health
```

Di dalam container, `localhost` berarti container itu sendiri. Arahkan URL database dan backend ke `host.docker.internal`.

## Catatan

- Pengembangan berjalan native, tanpa Docker. `docker-compose.yml` eksperimen lama (`agent_harness`, pgvector dan redis) sudah dihapus di Segmen 25.
- `docs/architecture.md` berisi ringkasan arsitektur dan `docs/decisions.md` berisi catatan keputusan. Sumber aturan yang berlaku tetap `CLAUDE.md`.
