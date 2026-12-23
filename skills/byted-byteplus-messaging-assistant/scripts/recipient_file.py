"""Preserve CSV bytes and convert XLSX locally before shared validation and submission."""

import csv
import io
import math
from zipfile import BadZipFile, ZipFile

from contracts import MessagingError


MAX_FILE_BYTES = 50 * 1024 * 1024
MAX_ROWS = 1_000_000
XLSX_MIME = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"
MAX_EXPANDED_BYTES = 256 * 1024 * 1024


def recipient_csv(data, file_type="csv"):
    """Convert workbook cells without repairing phone numbers, headers or text variables."""
    if not isinstance(data, bytes) or not data or len(data) > MAX_FILE_BYTES:
        raise MessagingError("invalid_file", "Upload a nonempty CSV or XLSX file no larger than 50 MB.")
    if file_type == "csv":
        return data
    if file_type != "xlsx":
        raise MessagingError("unsupported_file_type", "Upload a CSV or XLSX recipient file.")
    try:
        from openpyxl import load_workbook
    except ImportError as exc:
        raise MessagingError("dependency_missing", "Install scripts/requirements.txt for XLSX support.") from exc
    workbook = None
    try:
        # Bound expanded XML and shared strings before workbook parsing.
        with ZipFile(io.BytesIO(data)) as archive:
            if sum(item.file_size for item in archive.infolist()) > MAX_EXPANDED_BYTES:
                raise MessagingError("invalid_xlsx", "The XLSX expanded content exceeds 256 MB.")
        workbook = load_workbook(io.BytesIO(data), read_only=True, data_only=False, keep_links=False)
        if len(workbook.worksheets) != 1:
            raise MessagingError("invalid_xlsx", "Use one worksheet containing the template header and recipients.")
        sheet = workbook.worksheets[0]
        # Read actual rows rather than trusting third-party worksheet dimensions.
        sheet.reset_dimensions()
        output = io.StringIO(newline="")
        writer = csv.writer(output)
        size = 0
        column_count = 0
        for index, row in enumerate(sheet.iter_rows()):
            if index > MAX_ROWS:
                raise MessagingError("too_many_recipients", "A batch may contain at most one million rows.")
            values = []
            for column, cell in enumerate(row):
                value = cell.value
                if cell.data_type in {"f", "e"}:
                    raise MessagingError("invalid_xlsx", "Use literal cell values, without formulas or Excel errors.")
                if value is None:
                    value = ""
                elif not isinstance(value, str):
                    if index == 0 or column == 0:
                        raise MessagingError("invalid_recipient", "Keep headers and E.164 phone numbers as text.")
                    if type(value) not in (int, float) or not math.isfinite(value):
                        raise MessagingError("invalid_xlsx", "Variable cells must contain text or finite numbers.")
                    value = str(value)
                values.append(value)
            if index == 0:
                column_count = len(values)
            elif len(values) < column_count:
                # Excel omits trailing empty cells; retain their positions for shared validation.
                values.extend([""] * (column_count - len(values)))
            start = output.tell()
            writer.writerow(values)
            output.seek(start)
            size += len(output.read().encode("utf-8"))
            if size > MAX_FILE_BYTES:
                raise MessagingError("invalid_file", "The converted recipient CSV exceeds 50 MB.")
        return output.getvalue().encode("utf-8")
    except MessagingError:
        raise
    except (BadZipFile, OSError, ValueError, KeyError, TypeError, IndexError) as exc:
        raise MessagingError("invalid_xlsx", "The XLSX workbook is invalid or unsupported.") from exc
    except Exception as exc:
        # Parser failures must never permit submission of partially converted recipients.
        raise MessagingError("invalid_xlsx", "The XLSX workbook could not be parsed.") from exc
    finally:
        if workbook is not None:
            workbook.close()
