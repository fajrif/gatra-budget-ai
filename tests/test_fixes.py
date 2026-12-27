"""The one-click fixes offered on the card: only where the answer is plain."""

from collections.abc import Sequence

from app.excel.templates import INVOICES, TRANSACTIONS, Template
from app.excel.validate import (
    Row,
    RowError,
    Validation,
    check_rows,
    merge,
    resolve_references,
)
from app.imports.fixes import find_fixes
from tests.test_validate import INVOICE, REFERENCES, TRANSACTION


def checked(template: Template, rows: Sequence[Row], read_errors: Sequence[RowError] = ()):
    """What validate() finds without the backend's dry run."""
    resolved, lookups, errors = resolve_references(template, rows, REFERENCES)
    found = merge(template, [*read_errors, *errors, *check_rows(template, resolved, REFERENCES)])
    return Validation(tuple(resolved), found, tuple(lookups), 0)


def test_a_value_with_one_suggestion_is_fixed_in_every_row_that_has_it() -> None:
    rows = [Row(n, INVOICE | {"no_invoice": f"INV-{n}", "no_sp2k": "SP2K-01"}) for n in (4, 6)]
    rows.append(Row(7, INVOICE | {"no_invoice": "INV-7"}))

    fixes = find_fixes(INVOICES, checked(INVOICES, rows))

    fix = {
        "label": "Pakai SP2K-001 (2 baris)",
        "patches": [
            {"row": 4, "field": "no_sp2k", "value": "SP2K-001"},
            {"row": 6, "field": "no_sp2k", "value": "SP2K-001"},
        ],
    }
    assert fixes == {(4, "no_sp2k"): fix, (6, "no_sp2k"): fix}


def test_no_fix_when_the_suggestion_is_not_clear() -> None:
    # Two similar entries: the user chooses in the chat.
    two = [Row(2, TRANSACTION | {"cost_type": "BPJS"})]
    assert find_fixes(TRANSACTIONS, checked(TRANSACTIONS, two)) == {}
    # Nothing similar at all.
    none = [Row(2, TRANSACTION | {"cost_type": "Konsumsi"})]
    assert find_fixes(TRANSACTIONS, checked(TRANSACTIONS, none)) == {}
    # The cell's own problem wins over the lookup's: the fix would not answer it.
    read = [RowError(2, "no_sp2k", "tidak bisa dibaca")]
    row = [Row(2, TRANSACTION | {"no_sp2k": "SP2K-01"})]
    assert find_fixes(TRANSACTIONS, checked(TRANSACTIONS, row, read)) == {}


def test_kliring_without_a_payment_date_can_become_submit() -> None:
    kliring = INVOICE | {"status": "Kliring"}
    rows = [
        Row(4, kliring),
        Row(5, kliring | {"no_invoice": "INV-2", "nilai_penerimaan": "900000"}),
    ]

    fixes = find_fixes(INVOICES, checked(INVOICES, rows))

    # Row 5 says what was received: it was paid, so only its date is missing.
    assert fixes == {
        (4, "tgl_bayar"): {
            "label": "Jadikan Submit",
            "patches": [{"row": 4, "field": "status", "value": "Submit"}],
        }
    }
