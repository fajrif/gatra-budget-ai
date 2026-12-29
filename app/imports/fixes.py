"""One-click corrections for the problems of an import job: the buttons on the card.

A fix is offered only where the answer is plain:

- a name or No SP2K the system does not have, with exactly one similar entry: "Pakai <entry>",
  applied to every row of the job that has the same value;
- an invoice marked Kliring with no payment date and nothing about what was received: made
  Submit (billed, not yet paid), so it can be cleared later in the app with its date.

Everything else is asked in the chat. A fix is never applied on its own: it is a button the
user presses (PATCH /ai/v1/import-jobs/{id}/rows), the same as answering the question.
"""

from typing import Any

from app.excel.templates import Template
from app.excel.validate import KLIRING_WITHOUT_DATE, Validation, not_found

type Fix = dict[str, Any]  # ImportFix: {"label", "patches": [{"row", "field", "value"}]}


def find_fixes(template: Template, validation: Validation) -> dict[tuple[int, str], Fix]:
    """The fix of each problem that has one, by (row, field)."""
    errors = {(error.row, error.field): error.message for error in validation.errors}
    found: dict[tuple[int, str], Fix] = {}

    for lookup in validation.lookups:
        reference = template.field(lookup.field).reference
        if lookup.status == "auto" or reference is None or len(lookup.candidates) != 1:
            continue
        message = not_found(reference, lookup.value, lookup.candidates)
        name = lookup.candidates[0].name
        rows = [row for row in lookup.rows if errors.get((row, lookup.field)) == message]
        label = f"Pakai {name}" + (f" ({len(rows)} baris)" if len(rows) > 1 else "")
        fix = {
            "label": label,
            "patches": [{"row": row, "field": lookup.field, "value": name} for row in rows],
        }
        for row in rows:
            found[row, lookup.field] = fix

    if template.kind == "invoices":
        values = {row.number: row.values for row in validation.rows}
        for (number, field), message in errors.items():
            row = values.get(number, {})
            if (
                field == "tgl_bayar"
                and message == KLIRING_WITHOUT_DATE
                and not row.get("nilai_penerimaan")
                and not row.get("nilai_ppn")
                and not row.get("jenis_potongan")
            ):
                patch = {"row": number, "field": "status", "value": "Submit"}
                found[number, field] = {"label": "Jadikan Submit", "patches": [patch]}
    return found
