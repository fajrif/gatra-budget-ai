"""Applying a mapping: a free-form sheet becomes rows of an import template."""

import io
from datetime import date

import pytest
from openpyxl import Workbook
from openpyxl.worksheet.worksheet import Worksheet
from pydantic import ValidationError

from app.excel.mapping import FieldRule, Mapping, MappingError, apply, check
from app.excel.reader import Sheet, read_workbook
from app.excel.templates import INVOICES, PROJECTS
from app.excel.validate import RowError

HEADER = [
    "No",
    "No SP2K",
    "No. Tagihan",
    "Uraian",
    "Tgl Terbit",
    "Untuk Bulan",
    "Jumlah (Rp)",
    "Status Bayar",
    "Tgl Lunas",
]


def tagihan_xlsx() -> bytes:
    """An invoice list as people keep it: a title, a No SP2K merged down over its invoices or
    written once per group, the header repeated, a note line and a total."""
    book = Workbook()
    sheet: Worksheet = book.active  # pyright: ignore[reportAssignmentType]
    sheet.title = "Rekap"
    sheet["A1"] = "REKAP TAGIHAN ICON 2026"
    sheet.append([])
    sheet.append(HEADER)
    sheet.append(
        [1, "SP2K/DEMO/2026/001", "INV/014", "Termin 1", date(2026, 2, 7), "Januari 2026"]
        + ["Rp 190.000.000", "Lunas", "20/02/2026"]
    )
    sheet.append(
        [2, None, "INV/015", "Termin 2", "08/02/2026", "Februari 2026", 200_000_000, "Belum"]
    )
    sheet.merge_cells("B4:B5")
    sheet.append(HEADER)  # printed over two pages
    sheet.append(
        [3, "sp2k demo 2026 004", "INV/016", "Termin 3", "kemarin", "Mar-26", "1.500.000,50"]
        + ["Pending"]
    )
    sheet.append(["Catatan: termin 4 menyusul"])
    sheet.append([4, None, "INV/017", "Termin 4", "2026-04-07", "2026-03", 150_000_000, "Belum"])
    sheet.append(["TOTAL", None, None, None, None, None, 541_500_000.5])
    buffer = io.BytesIO()
    book.save(buffer)
    return buffer.getvalue()


def tagihan() -> Sheet:
    (sheet,) = read_workbook(tagihan_xlsx(), "xlsx")
    return sheet


def invoice_mapping(**changes: object) -> Mapping:
    fields = [
        FieldRule(key="no_sp2k", column="B"),
        FieldRule(key="no_invoice", column="c"),  # letters are read in either case
        FieldRule(key="nama_invoice", format="{D} - {C}"),
        FieldRule(key="tgl_tagihan", column="E"),
        FieldRule(key="status", column="H", value_map={"Belum": "Submit", "pending": ""}),
        FieldRule(key="metode_pembayaran", constant="Kontrak"),
        FieldRule(key="periode_tagihan", column="F"),
        FieldRule(key="tgl_bayar", column="I"),
        FieldRule(key="nilai", column="G"),
    ]
    values: dict[str, object] = {
        "sheet": "Rekap",
        "header_row": 3,
        "fields": fields,
        "fill_down": ["B"],
    }
    return Mapping.model_validate(values | changes)


def test_every_data_row_becomes_a_template_row() -> None:
    mapping = invoice_mapping()
    check(INVOICES, mapping)

    mapped = apply(tagihan(), INVOICES, mapping)

    assert [row.number for row in mapped.rows] == [4, 5, 7, 9]
    first, second, third, fourth = (row.values for row in mapped.rows)
    assert first == {
        "no_sp2k": "SP2K/DEMO/2026/001",
        "no_invoice": "INV/014",
        "nama_invoice": "Termin 1 - INV/014",
        "tgl_tagihan": "2026-02-07",
        "status": "Kliring",  # "Lunas" is read as Kliring without a value_map
        "metode_pembayaran": "Kontrak",
        "periode_tagihan": "2026-01",
        "tgl_bayar": "2026-02-20",
        "nilai": "190000000",
        "nilai_penerimaan": None,
        "nilai_ppn": None,
        "jenis_potongan": None,
        "manajemen_fee": None,
        "description": None,
    }
    # The No SP2K merged down over row 5, and the one written once for its group (row 9).
    assert second["no_sp2k"] == "SP2K/DEMO/2026/001"
    assert fourth["no_sp2k"] == "sp2k demo 2026 004"  # matched to the system later
    assert (second["status"], second["tgl_bayar"]) == ("Submit", None)
    # value_map ignores case; a value mapped to "" is empty.
    assert (third["status"], third["nilai"], third["periode_tagihan"]) == (
        None,
        "1500000.5",
        "2026-03",
    )
    # A cell that cannot be read is a problem of that cell, never a guess.
    assert third["tgl_tagihan"] is None
    (error,) = mapped.errors
    assert (error.row, error.field) == (7, "tgl_tagihan")
    assert "kemarin" in error.message
    assert [(s.row, s.reason) for s in mapped.skipped] == [
        (6, "header berulang"),
        (8, "kolom yang dipetakan kosong"),
        (10, "baris total"),
    ]
    assert mapped.names["G"] == "Jumlah (Rp)"
    # The first value each column changed, to show the user how it was read.
    assert mapped.examples == {
        "tgl_tagihan": ("08/02/2026", "2026-02-08"),
        "periode_tagihan": ("Januari 2026", "2026-01"),
        "tgl_bayar": ("20/02/2026", "2026-02-20"),
        "nilai": ("Rp 190.000.000", "190000000"),
    }


def test_the_rows_can_be_limited_and_named_rows_left_out() -> None:
    mapped = apply(tagihan(), INVOICES, invoice_mapping(first_row=5, last_row=9, skip_rows=[7]))

    assert [row.number for row in mapped.rows] == [5, 9]
    assert (7, "dilewati sesuai mapping") in [(s.row, s.reason) for s in mapped.skipped]
    # Without fill_down the No SP2K of row 9 stays empty ("wajib diisi" comes from validate).
    plain = apply(tagihan(), INVOICES, invoice_mapping(fill_down=[]))
    assert plain.rows[-1].values["no_sp2k"] is None


@pytest.mark.parametrize(
    ("change", "message"),
    [
        ({"fields": [FieldRule(key="no_spk", column="B")]}, "tidak punya no_spk"),
        (
            {
                "fields": [
                    FieldRule(key="no_sp2k", column="B"),
                    FieldRule(key="no_sp2k", column="C"),
                ]
            },
            "dipetakan lebih dari sekali: no_sp2k",
        ),
        (
            {"fields": [FieldRule(key="no_sp2k", column="B")]},
            "Kolom wajib belum dipetakan: no_invoice, nama_invoice",
        ),
        ({"first_row": 9, "last_row": 5}, "last_row tidak boleh sebelum first_row"),
    ],
)
def test_a_mapping_that_cannot_work_is_refused(change: dict[str, object], message: str) -> None:
    with pytest.raises(MappingError, match=message):
        check(INVOICES, invoice_mapping(**change))


def test_a_rule_must_fit_its_column() -> None:
    def with_rule(rule: FieldRule) -> Mapping:
        fields = [r for r in invoice_mapping().fields if r.key != rule.key] + [rule]
        return invoice_mapping(fields=fields)

    with pytest.raises(MappingError, match="format hanya untuk kolom teks; tgl_tagihan"):
        check(INVOICES, with_rule(FieldRule(key="tgl_tagihan", format="{E}")))
    with pytest.raises(MappingError, match="tidak memakai kolom file; pakai constant"):
        check(INVOICES, with_rule(FieldRule(key="nama_invoice", format="Termin")))
    # A constant or a value_map value is read like a cell, before any row is.
    with pytest.raises(MappingError, match="metode_pembayaran: .*Kontrak, SPR"):
        check(INVOICES, with_rule(FieldRule(key="metode_pembayaran", constant="Tunai")))
    with pytest.raises(MappingError, match="status: .*Submit, Kliring"):
        check(INVOICES, with_rule(FieldRule(key="status", column="H", value_map={"x": "Paid?"})))
    with pytest.raises(MappingError, match="Kolom Q kosong di sheet Rekap"):
        apply(tagihan(), INVOICES, with_rule(FieldRule(key="no_invoice", column="Q")))
    with pytest.raises(MappingError, match="Baris 2 di sheet Rekap kosong"):
        apply(tagihan(), INVOICES, invoice_mapping(header_row=2))


def test_a_field_takes_exactly_one_source() -> None:
    with pytest.raises(ValidationError, match="isi tepat satu dari column, format, constant"):
        FieldRule(key="no_sp2k", column="B", constant="SP2K-001")
    with pytest.raises(ValidationError, match="isi tepat satu"):
        FieldRule(key="no_sp2k")
    with pytest.raises(ValidationError, match="bukan huruf kolom"):
        FieldRule(key="no_sp2k", column="Kolom B")
    with pytest.raises(ValidationError, match="bukan huruf kolom"):
        Mapping(sheet="Rekap", header_row=3, fields=[], fill_down=["2"])


def test_a_format_with_every_column_empty_is_empty() -> None:
    fields = [
        FieldRule(key="no_sp2k", column="B"),
        FieldRule(key="judul_pekerjaan", format="{D} {I}"),
        FieldRule(key="tanggal_mulai", column="E"),
        FieldRule(key="tanggal_selesai", column="E"),
        FieldRule(key="nilai_pekerjaan", column="G"),
    ]
    mapping = Mapping(sheet="Rekap", header_row=3, fields=fields)
    check(PROJECTS, mapping)

    mapped = apply(tagihan(), PROJECTS, mapping)

    titles = {row.number: row.values["judul_pekerjaan"] for row in mapped.rows}
    assert titles[4] == "Termin 1 20/02/2026"  # spaces between empty parts collapse
    assert titles[5] == "Termin 2"
    assert RowError(7, "tanggal_mulai", mapped.errors[0].message) in mapped.errors
