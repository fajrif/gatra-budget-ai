"""templates.py must match the Import Excel dialog (excelImport.ts) and the backend's *ImportRow
structs. The checks run when the sibling repos of the monorepo are checked out next to this one,
and are skipped otherwise (the Docker build has only this repo)."""

import re
from datetime import date, datetime
from pathlib import Path

import pytest

from app.excel.normalize import normalize
from app.excel.reader import Cell, read_workbook
from app.excel.templates import DATA_SHEET, TEMPLATES

MONOREPO = Path(__file__).resolve().parents[2]
EXCEL_IMPORT = MONOREPO / "gatra-budget-frontend/src/utils/excelImport.ts"
BACKEND = MONOREPO / "gatra-budget-backend/handlers"
GO_STRUCTS = {
    "projects": ("project_import.go", "ProjectImportRow"),
    "transactions": ("transaction_import.go", "TransactionImportRow"),
    "cost_operations": ("cost_operation_import.go", "CostOperationImportRow"),
    "invoices": ("invoice_import.go", "InvoiceImportRow"),
}
TS_TYPE = {"periods": "text", "choice": "text"}  # both are text columns in the file

_STRING = r"'(?:[^'\\]|\\.)*'|`[^`]*`"
_COLUMN = re.compile(
    rf"\{{ key: '(\w+)', label: '([^']*)', required: (true|false), type: '(\w+)', "
    rf"width: (\d+), note: ({_STRING}|DATE_NOTE), example: ({_STRING}|\d+) \}}"
)


def _ts_string(literal: str, date_note: str = "") -> str:
    """The value of a TypeScript string literal, or of the DATE_NOTE constant."""
    if literal == "DATE_NOTE":
        return date_note
    return literal[1:-1].replace("${DATE_NOTE}", date_note).replace("\\'", "'")


def _ts_example(literal: str) -> str | int:
    return int(literal) if literal.isdigit() else _ts_string(literal)


@pytest.mark.skipif(not EXCEL_IMPORT.exists(), reason="frontend repo not checked out")
@pytest.mark.parametrize("kind", list(TEMPLATES))
def test_templates_match_the_import_dialog(kind):
    source = EXCEL_IMPORT.read_text()
    constant = re.search(rf"const DATE_NOTE = ({_STRING});", source)
    assert constant, "DATE_NOTE not found in excelImport.ts"
    date_note = _ts_string(constant[1])
    block = re.search(
        rf"\n  {kind}: \{{\n    filename: '([^']+)',\n    columns: \[\n(.*?)\n    \],"
        rf"\n    rules: \[\n(.*?)\n    \],",
        source,
        re.DOTALL,
    )
    assert block, f"{kind} not found in excelImport.ts"
    template = TEMPLATES[kind]
    assert template.filename == block[1]

    columns = [
        (key, label, required == "true", kind_, int(width), note, example)
        for key, label, required, kind_, width, note, example in _COLUMN.findall(block[2])
    ]
    assert len(columns) == len(block[2].strip().splitlines()), "a column was not parsed"
    expected = [
        (key, label, required, kind_, width, _ts_string(note, date_note), _ts_example(ex))
        for key, label, required, kind_, width, note, ex in columns
    ]
    ours = [
        (f.key, f.label, f.required, TS_TYPE.get(f.type, f.type), f.width, f.note, f.example)
        for f in template.fields
    ]
    assert ours == expected

    rules = [_ts_string(r) for r in re.findall(_STRING, block[3])]
    assert list(template.rules) == rules


@pytest.mark.skipif(not BACKEND.exists(), reason="backend repo not checked out")
@pytest.mark.parametrize("kind", list(TEMPLATES))
def test_templates_match_the_backend_import_rows(kind):
    filename, struct = GO_STRUCTS[kind]
    source = (BACKEND / filename).read_text()
    body = re.search(rf"type {struct} struct \{{(.*?)\n\}}", source, re.DOTALL)
    assert body, f"{struct} not found"
    tags = set(re.findall(r'json:"(\w+)"', body[1])) - {"row"}
    assert set(TEMPLATES[kind].keys) == tags


def dialog_text(key: str, value: Cell) -> str:
    """What parseImportFile in excelImport.ts sends for a cell of a filled-in template."""
    match value:
        case None:
            return ""
        case datetime() | date():
            return value.strftime("%Y-%m-%d")
        case float() | int():
            return repr(value)  # JavaScript's String(number), for these values
        case _:
            text = str(value).strip()
            return re.sub(r"(\d{4}-\d{2})-\d{2}", r"\1", text) if key == "periode_tagihan" else text


@pytest.mark.parametrize(
    ("kind", "filename"),
    [
        ("invoices", "Template-Import-Invoice-ICON-2026.xlsx"),
        ("projects", "Template-Import-Proyek-ICON-2026.xlsx"),
    ],
)
def test_a_filled_template_reads_as_the_import_dialog_reads_it(kind, filename):
    path = MONOREPO / filename
    if not path.exists():
        pytest.skip(f"{filename} not in the monorepo root")
    sheet = next(s for s in read_workbook(path.read_bytes(), "xlsx") if s.name == DATA_SHEET)
    template = TEMPLATES[kind]
    header = sheet.rows[0]
    # The files predate Nilai PPN; the import dialog reads them without that column.
    fields = [field for field in template.fields if field.key != "nilai_ppn"]
    assert tuple(header) == tuple(field.key for field in fields)

    rows = [row for row in sheet.rows[1:] if any(value is not None for value in row)]
    assert rows
    for number, row in enumerate(rows, start=2):
        for col, field in enumerate(fields):
            value = row[col] if col < len(row) else None
            ours = normalize(field, value) or ""
            assert ours == dialog_text(field.key, value), f"row {number}, {field.key}"
