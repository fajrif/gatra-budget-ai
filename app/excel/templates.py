"""The four import templates, as the Import Excel dialog defines them.

Copied from gatra-budget-frontend/src/utils/excelImport.ts (key, label, required, width, note,
example and the rules), which the backend's *ImportRow structs read. The three must stay in
step: tests/test_templates.py compares them when the sibling repos are checked out.

The key is the column header in the Data sheet and the field name the backend reports errors
against. Every value goes to the backend as text: a date as YYYY-MM-DD, a number without
thousands separators, periods as "2026-03, 2026-04".
"""

from dataclasses import dataclass
from typing import Literal

type ImportKind = Literal["projects", "transactions", "cost_operations", "invoices"]

# text, date, number and integer as in excelImport.ts. "periods" and "choice" are text columns
# in the file with their own normalizer: billing months, and one of a few fixed values.
type FieldType = Literal["text", "date", "number", "integer", "periods", "choice"]

# The master data a text value must name, matched in Segmen 19.
type Reference = Literal[
    "project",
    "client",
    "contract_type",
    "project_group",
    "cost_type",
    "operational_cost_type",
    "deduction_type",
]

DATA_SHEET = "Data"
MAX_ROWS = 1000  # per import; helpers.MaxImportRows in the backend
DATE_NOTE = "format YYYY-MM-DD, mis. 2026-10-31"


@dataclass(frozen=True)
class Field:
    key: str
    label: str
    required: bool
    type: FieldType
    width: int
    note: str
    example: str | int = ""
    choices: tuple[str, ...] = ()  # the canonical values of a choice field
    reference: Reference | None = None


@dataclass(frozen=True)
class Template:
    kind: ImportKind
    label: str
    filename: str
    path: str  # the backend import endpoint, under /api
    fields: tuple[Field, ...]
    rules: tuple[str, ...]

    def field(self, key: str) -> Field:
        for field in self.fields:
            if field.key == key:
                return field
        raise KeyError(key)

    @property
    def keys(self) -> tuple[str, ...]:
        return tuple(field.key for field in self.fields)


PROJECTS = Template(
    kind="projects",
    label="Proyek",
    filename="Template-Import-Proyek.xlsx",
    path="/projects/import",
    fields=(
        Field(
            "no_sp2k",
            "No SP2K",
            True,
            "text",
            20,
            "unik; bila sudah ada, proyek tsb diperbarui",
            "SP2K-001",
        ),
        Field(
            "judul_pekerjaan",
            "Judul Pekerjaan",
            True,
            "text",
            40,
            "nama pekerjaan",
            "Pembangunan Gedung A",
        ),
        Field("tanggal_mulai", "Tanggal Mulai", True, "date", 16, DATE_NOTE, "2026-01-01"),
        Field(
            "tanggal_selesai",
            "Tanggal Selesai",
            True,
            "date",
            16,
            f"{DATE_NOTE}; harus setelah Tanggal Mulai",
            "2026-12-31",
        ),
        Field(
            "nilai_pekerjaan",
            "Nilai Pekerjaan",
            True,
            "number",
            20,
            "angka tanpa titik/koma pemisah",
            1000000000,
        ),
        Field("no_perjanjian", "No Perjanjian", False, "text", 20, "opsional", "PRJ-001"),
        Field("no_amandemen", "No Amandemen", False, "text", 20, "opsional"),
        Field(
            "tanggal_perjanjian",
            "Tanggal Perjanjian",
            False,
            "date",
            18,
            f"{DATE_NOTE}; opsional, tidak boleh setelah Tanggal Mulai",
            "2025-12-15",
        ),
        Field(
            "client",
            "Klien",
            False,
            "text",
            28,
            "nama klien persis seperti di sheet Referensi; opsional",
            reference="client",
        ),
        Field(
            "contract_type",
            "Jenis Kontrak",
            False,
            "text",
            24,
            "nama jenis kontrak persis seperti di sheet Referensi; opsional",
            reference="contract_type",
        ),
        Field(
            "project_group",
            "Group Proyek",
            False,
            "text",
            30,
            "nama group proyek persis seperti di sheet Referensi; opsional",
            reference="project_group",
        ),
    ),
    rules=(
        "tanggal_selesai harus setelah tanggal_mulai.",
        "tanggal_perjanjian (bila diisi) tidak boleh setelah tanggal_mulai.",
        "No SP2K tidak boleh sama dengan baris lain di file ini.",
        "Bila No SP2K sudah ada di sistem, data proyek tsb diperbarui (bukan dibuat ganda).",
    ),
)

TRANSACTIONS = Template(
    kind="transactions",
    label="Transaksi",
    filename="Template-Import-Transaksi.xlsx",
    path="/transactions/import",
    fields=(
        Field(
            "no_sp2k",
            "No SP2K",
            True,
            "text",
            20,
            "No SP2K proyek yang sudah ada di sistem",
            "SP2K-001",
            reference="project",
        ),
        Field(
            "cost_type",
            "Jenis Biaya",
            True,
            "text",
            28,
            "nama jenis biaya persis seperti di sheet Referensi",
            reference="cost_type",
        ),
        Field("tanggal_transaksi", "Tanggal Transaksi", True, "date", 18, DATE_NOTE, "2026-03-15"),
        Field(
            "jumlah_realisasi",
            "Jumlah Realisasi",
            True,
            "number",
            20,
            "angka, harus lebih dari 100.000",
            2500000,
        ),
        Field(
            "deskripsi_realisasi",
            "Deskripsi",
            False,
            "text",
            40,
            "opsional",
            "Gaji tukang bulan Maret",
        ),
        Field(
            "jumlah_tenaga_kerja",
            "Jumlah Tenaga Kerja",
            False,
            "integer",
            20,
            "bilangan bulat, opsional",
            12,
        ),
    ),
    rules=(
        "No SP2K harus sudah ada di sistem (import Proyek terlebih dahulu).",
        "jumlah_realisasi harus lebih dari 100.000.",
        "Transaksi tidak punya kunci unik: setiap baris selalu membuat transaksi BARU. "
        "Jangan import file yang sama dua kali.",
    ),
)

COST_OPERATIONS = Template(
    kind="cost_operations",
    label="Beban Operasional",
    filename="Template-Import-Beban-Operasional.xlsx",
    path="/cost-operations/import",
    fields=(
        Field(
            "operational_cost_type",
            "Jenis Beban Operasional",
            True,
            "text",
            30,
            "nama jenis persis seperti di sheet Referensi",
            reference="operational_cost_type",
        ),
        Field("tanggal_transaksi", "Tanggal Transaksi", True, "date", 18, DATE_NOTE, "2026-03-15"),
        Field("jumlah", "Jumlah", True, "number", 20, "angka, harus lebih dari 100.000", 250000),
        Field("deskripsi", "Deskripsi", False, "text", 40, "opsional", "Makan siang tim"),
    ),
    rules=(
        "Jenis Beban Operasional harus sudah ada di sistem (menu Jenis Beban Operasional).",
        "jumlah harus lebih dari 100.000.",
        "Beban operasional tidak terkait proyek, jadi tidak ada kolom No SP2K.",
        "Beban operasional tidak punya kunci unik: setiap baris selalu membuat data BARU. "
        "Jangan import file yang sama dua kali.",
    ),
)

INVOICES = Template(
    kind="invoices",
    label="Invoice",
    filename="Template-Import-Invoice.xlsx",
    path="/invoices/import",
    fields=(
        Field(
            "no_sp2k",
            "No SP2K",
            True,
            "text",
            20,
            "No SP2K proyek yang sudah ada di sistem",
            "SP2K-001",
            reference="project",
        ),
        Field(
            "no_invoice",
            "No Invoice",
            True,
            "text",
            20,
            "unik; bila sudah ada, invoice tsb diperbarui",
            "INV-001",
        ),
        Field("nama_invoice", "Nama Invoice", True, "text", 36, "judul tagihan", "Termin 1"),
        Field("tgl_tagihan", "Tanggal Tagihan", True, "date", 16, DATE_NOTE, "2026-10-01"),
        Field(
            "status",
            "Status",
            True,
            "choice",
            14,
            "Submit (belum dibayar) atau Kliring (sudah dibayar)",
            "Kliring",
            choices=("Submit", "Kliring"),
        ),
        Field(
            "metode_pembayaran",
            "Metode Pembayaran",
            True,
            "choice",
            20,
            "Kontrak (pembayaran per kontrak) atau SPR (kas klien)",
            "Kontrak",
            choices=("Kontrak", "SPR"),
        ),
        Field(
            "periode_tagihan",
            "Periode Tagihan",
            True,
            "periods",
            26,
            "bulan yang ditagih, format YYYY-MM, mis. 2026-02. Kontrak: tepat 1 bulan. "
            "SPR: boleh beberapa, pisahkan dengan koma, mis. 2026-03, 2026-04",
            "2026-09",
        ),
        Field(
            "tgl_bayar",
            "Tanggal Bayar",
            False,
            "date",
            16,
            f"{DATE_NOTE}; wajib bila Kliring, kosong bila Submit, harus setelah Tanggal Tagihan",
            "2026-10-20",
        ),
        Field(
            "nilai",
            "Nilai",
            True,
            "number",
            20,
            "Nilai Tagihan: angka, harus lebih dari 0",
            100000000,
        ),
        Field(
            "nilai_penerimaan",
            "Nilai Penerimaan",
            False,
            "number",
            20,
            "tanpa PPN; hanya untuk Kliring; kosong = Nilai dikurangi Nilai PPN; bila masih "
            "ada selisih harus disertai Jenis Potongan",
        ),
        Field(
            "nilai_ppn",
            "Nilai PPN",
            False,
            "number",
            20,
            "hanya untuk Kliring dengan Nilai di bawah 10 juta; kosong = dihitung otomatis "
            "(11/111 dari Nilai); isi 0 bila tanpa PPN",
        ),
        Field(
            "jenis_potongan",
            "Jenis Potongan",
            False,
            "text",
            22,
            "nama di master potongan (mis. PPh Badan); wajib bila Nilai Penerimaan + Nilai PPN "
            "lebih kecil dari Nilai; hanya untuk Kliring",
            "PPh Badan",
            reference="deduction_type",
        ),
        Field(
            "manajemen_fee",
            "Manajemen Fee",
            False,
            "number",
            20,
            "angka tetap; kosong = 0; tidak boleh melebihi Nilai",
            5000000,
        ),
        Field("description", "Deskripsi", False, "text", 40, "opsional"),
    ),
    rules=(
        "No SP2K harus sudah ada di sistem (import Proyek terlebih dahulu).",
        "Status Kliring wajib punya Tanggal Bayar; status Submit tidak boleh punya Tanggal Bayar, "
        "Nilai Penerimaan, dan Nilai PPN.",
        "Nilai Penerimaan + Nilai PPN + potongan harus sama dengan Nilai. Selisih dari Excel "
        "hanya bisa satu "
        "jenis potongan (kolom Jenis Potongan); potongan lebih dari satu diatur lewat tombol "
        "Kliring di aplikasi.",
        "Jenis Potongan harus sudah ada di Master Potongan.",
        "Tanggal Bayar harus setelah Tanggal Tagihan.",
        "Periode Tagihan boleh berbeda dari Tanggal Tagihan (mis. tagihan bulan Februari yang "
        "diterbitkan di Maret).",
        "Metode Kontrak: Periode Tagihan tepat 1 bulan. Metode SPR: satu atau beberapa bulan.",
        "Setiap bulan pada Periode Tagihan harus berada dalam masa kontrak proyek (Tanggal Mulai "
        "s/d Tanggal Selesai).",
        "Manajemen Fee tidak boleh negatif dan tidak boleh melebihi Nilai.",
        "No Invoice tidak boleh sama dengan baris lain di file ini.",
        "Bila No Invoice sudah ada di sistem, invoice tsb diperbarui (bukan dibuat ganda).",
    ),
)

TEMPLATES: dict[ImportKind, Template] = {
    t.kind: t for t in (PROJECTS, TRANSACTIONS, COST_OPERATIONS, INVOICES)
}
