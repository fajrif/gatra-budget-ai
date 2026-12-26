# gatra-budget-ai

Layanan asisten AI untuk Gatra Budget (FastAPI, Python 3.13, `uv`). Asisten ini menjawab pertanyaan tentang data proyek dengan agen Claude dan tool, membaca file Excel yang dilampirkan, dan menyajikan jawabannya sebagai SSE ke halaman `/assistant` di frontend.

Rencana lengkap ada di `CLAUDE.md` dan di rencana kerja (`~/.claude/plans/warm-petting-haven-…md`). Ringkasannya ada di bagian Roadmap.

## Roadmap

Status per Segmen, dengan commit di branch `feat/seg17_read_file` sebagai bukti kode yang sudah ada. Satu fase dikerjakan satu per satu: fase berikutnya mulai setelah disetujui.

### Fase 0: Persiapan dan desain

| Status | Isi |
|---|---|
| Selesai | Desain halaman, prasyarat backend (`?dry_run=true`, `?month=`, migrasi `029` untuk schema `ai_ro`), dan `CLAUDE.md` |

### Fase 1: Fondasi

| Segmen | Isi | Status |
|---|---|---|
| 0–10 | Konfigurasi, auth JWT, database dan Alembic, lifespan, `BackendClient`, CRUD percakapan, chat SSE | Selesai |
| 10b | Profil model dan effort per pesan (`messages.effort`) | Selesai |
| Deploy | Dockerfile, `docker-compose.prod.yml`, Caddy | Belum, dijadwalkan di Segmen 25 |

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
| 18 | `app/excel/templates.py` dan `normalize.py`: spesifikasi 4 template, normalisasi tanggal, angka, dan periode | Berikutnya, menunggu persetujuan |
| 19 | `references.py` (pencocokan master dengan rapidfuzz) dan `validate.py` (validasi lokal, lalu `dry_run` ke backend) | Belum |
| 20 | `apply_mapping` dan `patch_rows`, tabel `import_jobs`, event `import_proposal` | Belum |
| 21 | `writer.py` dan `export_template`: menulis `.xlsx` sesuai layout template | Belum |
| 22 | Endpoint commit `POST /ai/v1/import-jobs/{id}/commit` (dipanggil dari tombol, bukan oleh LLM) | Belum |
| 23 | Mapping tersimpan per format (`import_mappings`, Alembic `0004`), desain Pencil, dan tombol "Simpan format" | Belum |

### Fase 4: Frontend

Dikerjakan setelah desain Pencil disetujui. Isinya: route `/assistant`, `src/api/ai.ts`, parser SSE, halaman dan komponen chat, tab percakapan, pemilih effort di composer, dan tombol "Simpan format" dengan daftar format tersimpan (Fase 3). Status: belum.

### Fase 5: Observability, dokumentasi, dan deploy

| Segmen | Isi | Status |
|---|---|---|
| 24 | Log JSON per giliran (token, latency, TTFT, jumlah tool), kuota token harian, tugas retensi | Belum |
| 25 | Dockerfile, compose produksi, Caddy, smoke test image, dokumentasi deploy | Belum |

Opsi: Segmen 25 bisa dimajukan setelah Fase 2 agar chat data bisa dipakai di produksi.

### Sedang dikerjakan

Tidak ada. Working tree bersih. Segmen berikutnya adalah 18, dan menunggu persetujuan untuk Fase 3.

## Prasyarat

- Python 3.13 dan [uv](https://docs.astral.sh/uv/)
- PostgreSQL lokal di `localhost:5432` (Homebrew; PG 17 di produksi)
- `gatra-budget-backend` berjalan di `:8080` (dipakai untuk data)
- Akses Anthropic: `ANTHROPIC_API_KEY`, atau `ant auth login`

Docker tidak diperlukan untuk pengembangan.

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
| `AI_MAX_UPLOAD_MB` | `10` | Batas ukuran unggahan. |

## Rute

Semua rute berada di bawah `/ai/v1` dan memerlukan `Authorization: Bearer <jwt>`. Percakapan, pesan, dan file dibatasi ke `user_id` pemilik token.

| Metode | Path | Keterangan |
|---|---|---|
| GET | `/ai/v1/me` | Identitas pengguna dari token |
| GET | `/ai/v1/conversations` | Daftar percakapan, terbaru dulu. `?q=` mencari judul dan isi pesan. |
| POST | `/ai/v1/conversations` | Buat percakapan (201) |
| PATCH | `/ai/v1/conversations/{id}` | Ubah nama |
| DELETE | `/ai/v1/conversations/{id}` | Hapus (204), beserta file lampirannya. Orang lain mendapat 404. |
| GET | `/ai/v1/conversations/{id}/messages` | Riwayat pesan |
| POST | `/ai/v1/conversations/{id}/chat` | Kirim pesan dan terima jawaban sebagai SSE |
| POST | `/ai/v1/files` | Unggah file (`multipart`, field `file`): xlsx, xls, atau csv. Tipe dicek dari isi, bukan nama. |
| GET | `/ai/v1/files/{id}/download` | Unduh file milik sendiri. File kedaluwarsa atau hilang: 404. |

Body `chat` berisi `message` (1 sampai 20.000 karakter), `file_ids` (maks 5, file milik pengguna yang belum kedaluwarsa dan belum dipakai percakapan lain), dan `effort`. Jika percakapan masih punya giliran yang berjalan, server menjawab 409.

### Event SSE

Urutan event dalam satu giliran:

- `meta`: percakapan, pesan pengguna yang tersimpan, dan ID jawaban asisten.
- `text_delta`: potongan teks jawaban (berulang).
- `tool_start` dan `tool_end`: tool yang sedang dan selesai dijalankan.
- `table`: tabel dari dataset tool, dengan data asli dari server.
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
| `get_monthly_report` | admin | Laporan bulanan (kas atau periode) |
| `get_projects_summary` | admin | Ringkasan seluruh proyek |
| `get_project_summary` | admin | Ringkasan satu proyek |
| `get_operational_summary` | admin | Ringkasan beban operasional |
| `describe_views` | admin | Daftar view `ai_ro` dan kolomnya |
| `run_sql` | admin | Satu SELECT pada view `ai_ro`, dengan guard sqlglot dan transaksi read-only |

Tool dideklarasikan di `app/agent/tools/`. Setiap tool punya model input Pydantic, handler async, dan label untuk chip di UI. Input yang tidak valid atau error backend dikembalikan ke model sebagai `tool_result` dengan `is_error`. Angka dijumlahkan di Python, bukan oleh model.

## Test dan lint

```bash
uv run pytest           # 146 test; Anthropic dan backend dipalsukan
uv run ruff check .
uv run pyright
```

Tes yang butuh database memakai `TEST_AI_DATABASE_URL`. Jika variabel ini kosong, tes itu dilewati. Nama database harus berakhiran `_test`, dan tes menolak database lain. Tes dengan role `gatra_agent_ro` asli juga dilewati jika `AI_READONLY_DATABASE_URL` kosong. Jangan jalankan eksperimen di `gatra_budget_ai`.

## Struktur

```
app/
  main.py               aplikasi FastAPI, lifespan, /ai/health
  core/                 config, logging, error handler, JWT (security)
  db/                   engine async, sesi, dan engine read-only (readonly.py)
  models/               conversations, messages, stored_files, import_jobs
  repositories/         query ke database (conversations, messages, files)
  schemas/              bentuk request dan response
  api/                  rute: me, conversations, chat (SSE), files
  agent/                giliran chat, loop tool, system prompt
    tools/              registry, toolset, dan tool per domain
  excel/                pembaca dan inspeksi file (reader.py, inspect.py)
  files/                penyimpanan, unggah, dan file yang dilampirkan
  clients/backend.py    klien HTTP ke backend (token pengguna diteruskan)
  llm/client.py         AsyncAnthropic sebagai dependency
migrations/             Alembic (0001 tabel awal, 0002 effort, 0003 sheet_count)
scripts/setup_ai_db.sql role dan database (dijalankan sekali oleh superuser)
tests/                  pytest, dengan fake_claude.py dan fake_backend.py
```

## Aturan penting

- Layanan ini tidak menulis ke `gatra_budget_db`. Perubahan data hanya lewat API backend dengan token pengguna.
- Riwayat percakapan bersifat append-only. Blok `thinking` dikirim ulang apa adanya.
- Model tidak punya tool tulis. Upload ke sistem hanya lewat tombol konfirmasi (Fase 3).
- Isi sel Excel diperlakukan sebagai data, bukan instruksi.
- Setiap percakapan, file, dan job dibatasi ke `user_id` pemiliknya.

## Catatan

- `docker-compose.yml` di repo ini masih berisi konfigurasi eksperimen lama (`agent_harness`, port 55432) dan belum dihapus, walaupun rencana menghapusnya. Pengembangan berjalan native, jadi file ini tidak dipakai.
- `docs/architecture.md` dan `docs/decisions.md` masih catatan Hari 1. Akan diperbarui di Fase 5. Sumber desain yang berlaku adalah `CLAUDE.md`.
