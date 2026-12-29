"""The checks before an upload: references, the backend's rules, and its dry run."""

import json
from collections.abc import AsyncIterator
from typing import Any

import pytest

from app.clients.backend import BackendClient, BackendError
from app.excel.references import Entry, References
from app.excel.templates import COST_OPERATIONS, INVOICES, PROJECTS, TRANSACTIONS, Template
from app.excel.validate import (
    Lookup,
    Row,
    RowError,
    Values,
    check_rows,
    resolve_references,
    validate,
)
from tests.fake_backend import FakeBackend

REFERENCES = References(
    {
        "project": [Entry("SP2K-001", "Pengadaan TAD 1", ("2026-10", "2026-11"))],
        "deduction_type": [Entry("PPh Badan")],
        "cost_type": [Entry("BPJS Kesehatan"), Entry("BPJS Ketenagakerjaan")],
    }
)

INVOICE: Values = {
    "no_sp2k": "SP2K-001",
    "no_invoice": "INV-1",
    "nama_invoice": "Termin 1",
    "tgl_tagihan": "2026-10-05",
    "status": "Submit",
    "metode_pembayaran": "Kontrak",
    "periode_tagihan": "2026-10",
    "nilai": "1000000",
}
PROJECT: Values = {
    "no_sp2k": "SP2K-009",
    "judul_pekerjaan": "Pengadaan TAD 9",
    "tanggal_mulai": "2026-01-01",
    "tanggal_selesai": "2026-12-31",
    "nilai_pekerjaan": "1000000000",
}
TRANSACTION: Values = {
    "no_sp2k": "SP2K-001",
    "cost_type": "BPJS Kesehatan",
    "tanggal_transaksi": "2026-10-15",
    "jumlah_realisasi": "2500000",
}
COST_OPERATION: Values = {
    "operational_cost_type": "ATK",
    "tanggal_transaksi": "2026-10-15",
    "jumlah": "250000",
}
# nilai_ppn 0: the potongan cases are about a bill without PPN.
KLIRING: Values = {"status": "Kliring", "tgl_bayar": "2026-10-20", "nilai_ppn": "0"}
# The same bill paid with PPN included: the PPN cell is left to be computed.
WITH_PPN: Values = KLIRING | {"nilai_ppn": None, "nilai": "9990000"}


def problems(template: Template, base: Values, change: Values) -> list[tuple[str, str]]:
    errors = check_rows(template, [Row(2, base | change)], REFERENCES)
    return [(e.field, e.message) for e in errors]


@pytest.mark.parametrize(
    ("change", "expected"),
    [
        ({}, []),
        (
            {"no_invoice": None, "nilai": ""},
            [("no_invoice", "wajib diisi"), ("nilai", "wajib diisi")],
        ),
        ({"nilai": "0"}, [("nilai", "harus lebih dari 0")]),
        (
            {"periode_tagihan": "2026-10, 2026-11"},
            [("periode_tagihan", "harus tepat 1 bulan untuk metode Kontrak")],
        ),
        ({"metode_pembayaran": "SPR", "periode_tagihan": "2026-10, 2026-11"}, []),
        (
            {"metode_pembayaran": "SPR", "periode_tagihan": "2026-09, 2026-10, 2026-12"},
            [
                (
                    "periode_tagihan",
                    "'2026-09', '2026-12' di luar masa kontrak proyek (2026-10 s/d 2026-11)",
                )
            ],
        ),
        ({"manajemen_fee": "-1"}, [("manajemen_fee", "tidak boleh negatif")]),
        ({"manajemen_fee": "1000000.01"}, [("manajemen_fee", "tidak boleh melebihi nilai")]),
        ({"tgl_bayar": "2026-10-20"}, [("tgl_bayar", "harus kosong bila status Submit")]),
        (
            {"jenis_potongan": "PPh Badan"},
            [("nilai_penerimaan", "hanya diisi bila status Kliring")],
        ),
        ({"status": "Kliring"}, [("tgl_bayar", "wajib diisi bila status Kliring")]),
        (KLIRING | {"tgl_bayar": "2026-10-05"}, [("tgl_bayar", "harus setelah tgl_tagihan")]),
        (KLIRING, []),
        (
            KLIRING | {"nilai_penerimaan": "980000"},
            [("jenis_potongan", "wajib diisi bila nilai_penerimaan lebih kecil dari nilai")],
        ),
        (KLIRING | {"nilai_penerimaan": "980000", "jenis_potongan": "PPh Badan"}, []),
        (KLIRING | {"nilai_penerimaan": "1000000.004"}, []),  # compared in sen
        (
            KLIRING | {"jenis_potongan": "PPh Badan"},
            [("jenis_potongan", "hanya diisi bila nilai_penerimaan lebih kecil dari nilai")],
        ),
        (
            KLIRING | {"nilai_penerimaan": "1000001"},
            [("nilai_penerimaan", "tidak boleh melebihi nilai")],
        ),
        (KLIRING | {"nilai_penerimaan": "-5"}, [("nilai_penerimaan", "tidak boleh negatif")]),
        ({"nilai_ppn": "0"}, []),
        ({"nilai_ppn": "990"}, [("nilai_ppn", "hanya diisi bila status Kliring")]),
        (WITH_PPN, []),
        (WITH_PPN | {"nilai_penerimaan": "9000000"}, []),
        (WITH_PPN | {"nilai_penerimaan": "8820000", "jenis_potongan": "PPh Badan"}, []),
        (
            WITH_PPN | {"nilai_penerimaan": "9990000"},
            [
                (
                    "nilai_penerimaan",
                    "diisi tanpa PPN (PPN 990000); kosongkan atau kurangi PPN, "
                    "atau isi nilai_ppn 0 bila tanpa PPN",
                )
            ],
        ),
        (
            KLIRING | {"nilai": "10000000", "nilai_ppn": "990000"},
            [("nilai_ppn", "hanya untuk tagihan di bawah Rp 10.000.000")],
        ),
    ],
)
def test_invoice_rules(change: Values, expected: list[tuple[str, str]]) -> None:
    assert problems(INVOICES, INVOICE, change) == expected


@pytest.mark.parametrize(
    ("template", "base", "change", "expected"),
    [
        (PROJECTS, PROJECT, {}, []),
        (PROJECTS, PROJECT, {"nilai_pekerjaan": "0"}, [("nilai_pekerjaan", "harus lebih dari 0")]),
        (
            PROJECTS,
            PROJECT,
            {"tanggal_selesai": "2026-01-01"},
            [("tanggal_selesai", "harus setelah tanggal_mulai")],
        ),
        (
            PROJECTS,
            PROJECT,
            {"tanggal_perjanjian": "2026-01-02"},
            [("tanggal_perjanjian", "tidak boleh setelah tanggal_mulai")],
        ),
        (PROJECTS, PROJECT, {"tanggal_perjanjian": "2025-12-15"}, []),
        (TRANSACTIONS, TRANSACTION, {}, []),
        (
            TRANSACTIONS,
            TRANSACTION,
            {"jumlah_realisasi": "100000"},
            [("jumlah_realisasi", "harus lebih dari 100.000")],
        ),
        (COST_OPERATIONS, COST_OPERATION, {}, []),
        (
            COST_OPERATIONS,
            COST_OPERATION,
            {"jumlah": "100000"},
            [("jumlah", "harus lebih dari 100.000")],
        ),
        (
            COST_OPERATIONS,
            COST_OPERATION,
            {"tanggal_transaksi": None},
            [("tanggal_transaksi", "wajib diisi")],
        ),
    ],
)
def test_project_and_expense_rules(
    template: Template, base: Values, change: Values, expected: list[tuple[str, str]]
) -> None:
    assert problems(template, base, change) == expected


def test_no_sp2k_may_appear_once_per_file_ignoring_case() -> None:
    rows = [
        Row(2, PROJECT),
        Row(3, PROJECT | {"no_sp2k": "sp2k-009"}),
        Row(4, PROJECT | {"no_sp2k": "SP2K-010"}),
    ]
    assert check_rows(PROJECTS, rows, REFERENCES) == [
        RowError(3, "no_sp2k", "duplikat dengan baris 2 di file yang sama")
    ]


def test_no_invoice_may_appear_once_per_file_as_written() -> None:
    rows = [Row(7, INVOICE), Row(8, INVOICE | {"no_invoice": "inv-1"}), Row(9, INVOICE)]
    assert check_rows(INVOICES, rows, REFERENCES) == [
        RowError(9, "no_invoice", "duplikat dengan baris 7 di file yang sama")
    ]


def test_names_take_the_systems_spelling_and_the_rest_is_reported() -> None:
    rows = [
        Row(2, INVOICE | {"no_sp2k": "sp2k 001"}),
        Row(3, INVOICE),
        Row(4, INVOICE | {"no_sp2k": "SP2K-ICON-2026-001"}),
        Row(5, INVOICE | {"no_sp2k": "SP2K-ICON-2026-001", "jenis_potongan": "pph badan"}),
    ]
    resolved, lookups, errors = resolve_references(INVOICES, rows, REFERENCES)

    assert [(r.values["no_sp2k"], r.values.get("jenis_potongan")) for r in resolved] == [
        ("SP2K-001", None),
        ("SP2K-001", None),
        ("SP2K-ICON-2026-001", None),
        ("SP2K-ICON-2026-001", "PPh Badan"),
    ]
    assert lookups == [
        Lookup("no_sp2k", "sp2k 001", "auto", "SP2K-001", (), (2,)),
        Lookup("no_sp2k", "SP2K-ICON-2026-001", "missing", None, (), (4, 5)),
    ]
    message = "proyek dengan No SP2K 'SP2K-ICON-2026-001' tidak ditemukan"
    assert errors == [RowError(4, "no_sp2k", message), RowError(5, "no_sp2k", message)]


def test_an_error_names_the_suggestions() -> None:
    _, lookups, errors = resolve_references(
        TRANSACTIONS, [Row(2, TRANSACTION | {"cost_type": "BPJS"})], REFERENCES
    )
    assert errors[0].message == (
        "jenis biaya 'BPJS' tidak ditemukan; mungkin maksudnya 'BPJS Kesehatan' atau "
        "'BPJS Ketenagakerjaan'"
    )
    assert lookups[0].status == "ask"


PROJECTS_REPLY = {
    "projects": [
        {
            "id": "p1",
            "no_sp2k": "SP2K-001",
            "judul_pekerjaan": "Pengadaan TAD 1",
            "tanggal_mulai": "2026-10-01",
            "tanggal_selesai": "2026-11-30",
        }
    ]
}


@pytest.fixture
async def backend(fake_backend: FakeBackend) -> AsyncIterator[BackendClient]:
    fake_backend.reply("/api/projects", PROJECTS_REPLY)
    fake_backend.reply(
        "/api/deduction-types", {"deduction_types": [{"id": "d1", "nama": "PPh Badan"}]}
    )
    async with fake_backend.client() as http:
        yield BackendClient(http)


def sent(fake_backend: FakeBackend) -> list[dict[str, Any]]:
    """The bodies posted to the invoice import."""
    return [
        json.loads(r.content) for r in fake_backend.requests if r.url.path == "/api/invoices/import"
    ]


async def test_only_rows_without_a_problem_go_to_the_dry_run(
    backend: BackendClient, fake_backend: FakeBackend
) -> None:
    fake_backend.reply(
        "/api/invoices/import", {"total": 1, "created": 0, "updated": 1, "dry_run": True}
    )
    existing = [{"no_invoice": "INV-1"}, {"no_invoice": "inv-2"}]
    fake_backend.reply("/api/invoices", {"invoices": existing})
    rows = [
        Row(5, INVOICE | {"no_sp2k": "sp2k-001"}),
        Row(6, INVOICE | {"no_invoice": "INV-2", "nilai": "0"}),
        Row(7, INVOICE | {"no_invoice": "INV-3", "tgl_tagihan": None}),
    ]
    read_error = RowError(7, "tgl_tagihan", '"kemarin" bukan tanggal')

    result = await validate(backend, "token-budi", INVOICES, rows, [read_error])

    # The cell's own error wins over "wajib diisi" for the same cell.
    assert result.errors == (RowError(6, "nilai", "harus lebih dari 0"), read_error)
    assert (result.checked, result.created, result.updated, result.ok) == (1, 0, 1, False)
    # The dry run only counts updates; the No Invoice of each comes from the invoice list.
    assert result.updated_keys == ("INV-1",)
    request = next(r for r in fake_backend.requests if r.url.path == "/api/invoices/import")
    assert request.url.params["dry_run"] == "true"
    assert request.headers["Authorization"] == "Bearer token-budi"
    assert sent(fake_backend) == [
        {"rows": [{"row": 5, **{key: "" for key in INVOICES.keys}, **INVOICE}]}
    ]


async def test_a_clean_file_is_ok(backend: BackendClient, fake_backend: FakeBackend) -> None:
    fake_backend.reply(
        "/api/invoices/import", {"total": 2, "created": 2, "updated": 0, "dry_run": True}
    )
    rows = [Row(2, INVOICE), Row(3, INVOICE | {"no_invoice": "INV-2"})]
    result = await validate(backend, "token-budi", INVOICES, rows)
    assert (result.ok, result.checked, result.created, result.errors) == (True, 2, 2, ())


async def test_the_backend_has_the_last_word(
    backend: BackendClient, fake_backend: FakeBackend
) -> None:
    rejected = {
        "error": "Validasi import gagal, tidak ada data yang disimpan",
        "errors": [{"row": 3, "field": "no_invoice", "message": "sudah dipakai"}],
    }
    fake_backend.reply("/api/invoices/import", rejected, status_code=422)
    rows = [Row(2, INVOICE), Row(3, INVOICE | {"no_invoice": "INV-2"})]
    result = await validate(backend, "token-budi", INVOICES, rows)
    assert result.errors == (RowError(3, "no_invoice", "sudah dipakai"),)
    assert (result.ok, result.created, result.updated) == (False, None, None)


async def test_nothing_is_sent_when_every_row_has_a_problem(
    backend: BackendClient, fake_backend: FakeBackend
) -> None:
    rows = [Row(2, INVOICE | {"no_sp2k": "SP2K-404"})]
    result = await validate(backend, "token-budi", INVOICES, rows)
    assert result.checked == 0
    assert result.lookups[0].status == "missing"
    assert sent(fake_backend) == []


async def test_a_backend_failure_is_raised(
    backend: BackendClient, fake_backend: FakeBackend
) -> None:
    fake_backend.reply("/api/invoices/import", {"error": "Import gagal"}, status_code=500)
    with pytest.raises(BackendError):
        await validate(backend, "token-budi", INVOICES, [Row(2, INVOICE)])


async def test_more_rows_than_one_import_takes_are_refused(backend: BackendClient) -> None:
    rows = [Row(n, INVOICE) for n in range(2, 1003)]
    with pytest.raises(ValueError, match="at most 1000"):
        await validate(backend, "token-budi", INVOICES, rows)
