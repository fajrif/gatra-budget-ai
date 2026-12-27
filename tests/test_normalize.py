from datetime import date, datetime

import pytest

from app.excel.normalize import (
    BadValue,
    normalize,
    to_choice,
    to_date,
    to_integer,
    to_number,
    to_periods,
    to_text,
)
from app.excel.templates import INVOICES, TEMPLATES


@pytest.mark.parametrize(
    ("value", "expected"),
    [
        (date(2026, 1, 15), "2026-01-15"),
        (datetime(2026, 1, 15, 9, 30), "2026-01-15"),
        (46037, "2026-01-15"),  # a date cell formatted as a number
        ("46037", "2026-01-15"),
        ("2026-01-15 00:00:00", "2026-01-15"),
        ("15/01/2026", "2026-01-15"),
        ("01/02/2026", "2026-02-01"),  # day first, as written in Indonesia
        ("15-01-26", "2026-01-15"),
        ("15/01/2026 10:30", "2026-01-15"),
        ("15 Januari 2026", "2026-01-15"),
        ("Kamis, 15 Januari 2026", "2026-01-15"),
        ("15-Jan-26", "2026-01-15"),
        ("1 Agt 2026", "2026-08-01"),
        ("January 15, 2026", "2026-01-15"),
        ("20260115", "2026-01-15"),
        ("-", None),
        (None, None),
    ],
)
def test_dates(value, expected):
    assert to_date(value) == expected


def test_a_file_can_write_the_month_first():
    assert to_date("01/02/2026", order="mdy") == "2026-01-02"


@pytest.mark.parametrize(
    ("value", "message"),
    [
        ("31/02/2026", '"31/02/2026" bukan tanggal yang ada'),
        ("Jan-26", '"Jan-26" hanya bulan, tanpa tanggal'),
        ("Januari 2026", "hanya bulan"),
        ("2026-01", "hanya bulan"),
        ("15/01/026", "tidak lengkap"),
        ("15/01/0026", "di luar 1950-2100"),
        ("15/01/1899", "di luar 1950-2100"),
        (7501265.99, '"7501265.99" bukan tanggal'),  # an amount mapped to a date
        ("besok", '"besok" bukan tanggal'),
        (True, "bukan tanggal"),
    ],
)
def test_what_is_not_a_date(value, message):
    with pytest.raises(BadValue, match=message):
        to_date(value)


@pytest.mark.parametrize(
    ("value", "expected"),
    [
        (100000000, "100000000"),
        (7501265.99, "7501265.99"),
        (1650000.0000000002, "1650000"),  # float noise from a formula
        ("Rp 1.500.000,00", "1500000"),
        ("Rp. 1.500.000", "1500000"),
        ("IDR 2,500,000.50", "2500000.5"),
        ("1.500.000,-", "1500000"),
        ("1 500 000", "1500000"),
        ("1.500", "1500"),  # one separator and three digits: thousands
        ("1,500", "1500"),
        ("1,5", "1.5"),
        ("0.500", "0.5"),
        ("1234,567", "1234.567"),
        ("(Rp 1.000)", "-1000"),
        ("-Rp 1.000", "-1000"),
        ("1.5E+06", "1500000"),
        ("Rp -", None),
        ("-", None),
    ],
)
def test_amounts(value, expected):
    assert to_number(value) == expected


def test_a_file_can_name_its_decimal_mark():
    assert to_number("1.500", decimal=".") == "1.5"
    assert to_number("1,500", decimal=",") == "1.5"


@pytest.mark.parametrize(
    ("value", "message"),
    [
        ("1.50.000", "bukan angka yang jelas"),
        ("1.500,000.00", "bukan angka yang jelas"),
        ("12 juta", "bukan angka"),
        (True, "bukan angka"),
        (date(2026, 1, 1), "bukan angka"),
    ],
)
def test_what_is_not_an_amount(value, message):
    with pytest.raises(BadValue, match=message):
        to_number(value)


def test_head_counts():
    assert to_integer("12") == "12"
    assert to_integer(12.0) == "12"
    assert to_integer("12,0") == "12"
    with pytest.raises(BadValue, match="bilangan bulat"):
        to_integer("12,5")
    with pytest.raises(BadValue, match="tidak boleh negatif"):
        to_integer(-3)


@pytest.mark.parametrize(
    ("value", "expected"),
    [
        (date(2026, 3, 1), "2026-03"),  # Excel turned a typed 2026-03 into a date
        ("2026-03", "2026-03"),
        ("2026-03-01", "2026-03"),
        ("03/2026", "2026-03"),
        ("202603", "2026-03"),
        ("Mar-26", "2026-03"),
        ("Maret 2026", "2026-03"),
        ("Bulan Juni 2026", "2026-06"),
        ("2026-04, 2026-03, 2026-04", "2026-03, 2026-04"),
        ("Januari, Februari 2026", "2026-01, 2026-02"),
        ("Mar 2026 & Apr 2026", "2026-03, 2026-04"),
        ("Januari - Maret 2026", "2026-01, 2026-02, 2026-03"),
        ("Januari-Maret 2026", "2026-01, 2026-02, 2026-03"),
        ("Jan s/d Mar 2026", "2026-01, 2026-02, 2026-03"),
        ("Jan–Mar 2026", "2026-01, 2026-02, 2026-03"),
        ("2026-01 - 2026-03", "2026-01, 2026-02, 2026-03"),
        ("November - Februari 2026", "2025-11, 2025-12, 2026-01, 2026-02"),
        ("November, Desember, Januari 2026", "2025-11, 2025-12, 2026-01"),
    ],
)
def test_billing_months(value, expected):
    assert to_periods(value) == expected


def test_a_mapping_can_give_the_year_a_file_leaves_out():
    assert to_periods("Januari - Maret", year=2026) == "2026-01, 2026-02, 2026-03"
    with pytest.raises(BadValue, match='tahun di "Januari - Maret" tidak ada'):
        to_periods("Januari - Maret")


@pytest.mark.parametrize(
    ("value", "message"),
    [
        ("Maret 2026 - Januari 2026", "bulan akhir sebelum bulan awal"),
        ("Jan 2024 - Jan 2027", "lebih dari 36 bulan"),
        ("Termin 1", '"Termin 1" bukan bulan'),
        ("2026-13", "bukan bulan"),
    ],
)
def test_what_is_not_a_billing_month(value, message):
    with pytest.raises(BadValue, match=message):
        to_periods(value)


def test_choices_and_plain_words_for_a_status():
    status = INVOICES.field("status")
    assert to_choice(" kliring ", status.choices) == "Kliring"
    assert to_choice("LUNAS", status.choices) == "Kliring"
    assert to_choice("belum dibayar", status.choices) == "Submit"
    assert to_choice("spr", INVOICES.field("metode_pembayaran").choices) == "SPR"
    with pytest.raises(BadValue, match='"Transfer" harus salah satu dari: Submit, Kliring'):
        to_choice("Transfer", status.choices)
    with pytest.raises(BadValue):  # a status word is not a payment method
        to_choice("lunas", INVOICES.field("metode_pembayaran").choices)


def test_text():
    assert to_text("  EOS   Klaten ") == "EOS Klaten"
    assert to_text("baris 1\nbaris 2") == "baris 1\nbaris 2"
    assert to_text(12345) == "12345"  # a code Excel stored as a number
    assert to_text(1.5) == "1.5"
    assert to_text(datetime(2026, 1, 1)) == "2026-01-01"
    assert to_text("—") is None


def test_every_template_example_reads_as_itself():
    for template in TEMPLATES.values():
        for field in template.fields:
            if field.example != "":
                assert normalize(field, field.example) == str(field.example), field.key
