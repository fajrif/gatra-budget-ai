"""What an uploaded file must be: a real .xlsx, .xls or .csv, not empty, at most the size limit.

The checks look at the bytes, not at the name or the browser's content type, which the user
controls. Messages are in words for the user, like the frontend's own check (validateAiFile).
"""

import io
import unicodedata
from dataclasses import dataclass
from pathlib import PurePosixPath

from python_calamine import CalamineError, CalamineWorkbook, PasswordError

CONTENT_TYPES = {
    "xlsx": "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
    "xls": "application/vnd.ms-excel",
    "csv": "text/csv",
}
# The first bytes of a workbook: xlsx is a zip archive, xls an OLE2 compound file (a
# password-protected xlsx is one too; calamine then reports the password).
SIGNATURES = (b"PK\x03\x04", b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1")
USE_INSTEAD = "Gunakan .xlsx, .xls atau .csv."


class BadUpload(Exception):
    """Why the file is refused, in words for the user."""


@dataclass(frozen=True)
class Upload:
    filename: str
    extension: str
    content_type: str
    sheet_count: int | None  # None for csv


def clean_filename(raw: str | None) -> str:
    """The name without any folder, control characters or extra length (at most 255)."""
    name = PurePosixPath((raw or "").replace("\\", "/")).name
    name = "".join(c for c in unicodedata.normalize("NFC", name) if c.isprintable()).strip()
    if len(name) > 255:
        stem, dot, ext = name.rpartition(".")
        name = f"{stem[: 254 - len(ext)]}.{ext}" if dot and len(ext) <= 10 else name[:255]
    return name


def check_upload(raw_name: str | None, data: bytes, max_bytes: int) -> Upload:
    filename = clean_filename(raw_name)
    extension = filename.rpartition(".")[2].lower() if "." in filename else ""
    if extension == "xlsm":
        raise BadUpload("Format .xlsm tidak didukung (berisi macro). Simpan sebagai .xlsx.")
    if extension not in CONTENT_TYPES:
        raise BadUpload(
            f"Format .{extension} tidak didukung. {USE_INSTEAD}"
            if extension
            else f"File tanpa ekstensi tidak didukung. {USE_INSTEAD}"
        )
    if len(data) > max_bytes:
        raise BadUpload(f"Ukuran file lebih dari {max_bytes // (1024 * 1024)} MB.")
    if not data or data.isspace():
        raise BadUpload("File ini kosong.")

    if extension == "csv":
        if b"\x00" in data:
            raise BadUpload("File .csv ini tidak berisi teks. Simpan ulang sebagai CSV UTF-8.")
        sheet_count = None
    else:
        sheet_count = _sheet_count(data)
    return Upload(filename, extension, CONTENT_TYPES[extension], sheet_count)


def _sheet_count(data: bytes) -> int:
    if not data.startswith(SIGNATURES):
        raise BadUpload("Isi file ini bukan Excel. Buka di Excel lalu simpan ulang sebagai .xlsx.")
    try:
        # Only the workbook's sheet list is read here; the sheets themselves stay unread.
        workbook = CalamineWorkbook.from_filelike(io.BytesIO(data))
    except PasswordError:
        raise BadUpload("File ini dikunci kata sandi. Buka kuncinya dulu di Excel.") from None
    except (CalamineError, OSError, ValueError):
        raise BadUpload("File Excel ini rusak atau tidak bisa dibaca.") from None
    if not workbook.sheet_names:
        raise BadUpload("File Excel ini tidak berisi sheet.")
    return len(workbook.sheet_names)
