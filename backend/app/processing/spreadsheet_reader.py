import csv
import zipfile
from datetime import date, datetime, time
from pathlib import Path
from typing import Iterable, Iterator

import openpyxl
import xlrd

from app.errors import (
    CorruptedFileError,
    FileTooLargeError,
    PasswordProtectedError,
    ProcessingError,
)
from app.processing.models import FileType, NormalizedDocument, Page, PageSource, Table

MAX_ROWS_PER_SHEET = 50_000
MAX_UNCOMPRESSED_BYTES = 200 * 1024 * 1024


def read_xlsx(path: Path, filename: str | None = None) -> NormalizedDocument:
    """Read an XLSX workbook into normalized pages and tables."""
    try:
        with zipfile.ZipFile(path) as archive:
            uncompressed_size = sum(info.file_size for info in archive.infolist())
        if uncompressed_size > MAX_UNCOMPRESSED_BYTES:
            raise FileTooLargeError("The workbook is too large when decompressed.")
    except ProcessingError:
        raise
    except Exception as error:
        raise CorruptedFileError(
            f"The workbook could not be read: {_short_error(error)}"
        ) from error

    workbook = None
    try:
        # data_only reads cached formula values; display formats are not retained, and merged cells only have a top-left value.
        workbook = openpyxl.load_workbook(path, read_only=True, data_only=True)
        sheets = (
            (worksheet.title, worksheet.iter_rows(values_only=True))
            for worksheet in workbook.worksheets
        )
        return _read_sheets(
            sheets,
            filename or path.name,
            FileType.xlsx,
            MAX_ROWS_PER_SHEET,
        )
    except ProcessingError:
        raise
    except Exception as error:
        raise CorruptedFileError(
            f"The workbook could not be read: {_short_error(error)}"
        ) from error
    finally:
        if workbook is not None:
            workbook.close()


def read_xls(path: Path, filename: str | None = None) -> NormalizedDocument:
    """Read an XLS workbook into normalized pages and tables."""
    workbook = None
    try:
        workbook = xlrd.open_workbook(str(path), on_demand=True)
        sheets = (
            (worksheet.name, _iter_xls_rows(worksheet, workbook))
            for worksheet in workbook.sheets()
        )
        return _read_sheets(
            sheets,
            filename or path.name,
            FileType.xls,
            MAX_ROWS_PER_SHEET,
        )
    except ProcessingError:
        raise
    except Exception as error:
        if "encrypted" in str(error).casefold():
            raise PasswordProtectedError() from error
        raise CorruptedFileError(
            f"The workbook could not be read: {_short_error(error)}"
        ) from error
    finally:
        if workbook is not None:
            workbook.release_resources()


def read_csv(path: Path, filename: str | None = None) -> NormalizedDocument:
    """Read a delimited text file as one normalized sheet."""
    try:
        result = _read_csv_attempt(
            path,
            filename or path.name,
            "utf-8-sig",
        )
    except UnicodeDecodeError:
        try:
            result = _read_csv_attempt(
                path,
                filename or path.name,
                "latin-1",
            )
        except ProcessingError:
            raise
        except Exception as error:
            raise CorruptedFileError(
                f"The CSV could not be read: {_short_error(error)}"
            ) from error
        result.warnings.insert(
            0,
            "The file was not valid UTF-8 and was read as latin-1; some characters may be wrong.",
        )
        return result
    except ProcessingError:
        raise
    except Exception as error:
        raise CorruptedFileError(
            f"The CSV could not be read: {_short_error(error)}"
        ) from error
    return result


def _read_csv_attempt(
    path: Path,
    filename: str,
    encoding: str,
) -> NormalizedDocument:
    with path.open("r", encoding=encoding, newline="") as sample_file:
        sample = sample_file.read(8 * 1024)
    try:
        delimiter = csv.Sniffer().sniff(sample, delimiters=",;\t|").delimiter
    except csv.Error:
        delimiter = ","

    sheet_name = Path(filename).stem or "CSV"
    with path.open("r", encoding=encoding, newline="") as input_file:
        rows = csv.reader(input_file, delimiter=delimiter)
        return _read_sheets(
            ((sheet_name, rows),),
            filename,
            FileType.csv,
            MAX_ROWS_PER_SHEET,
        )


def _read_sheets(
    sheets: Iterable[tuple[str, Iterable[Iterable[object]]]],
    filename: str,
    file_type: FileType,
    row_limit: int,
) -> NormalizedDocument:
    pages: list[Page] = []
    tables: list[Table] = []
    warnings: list[str] = []

    for sheet_name, rows in sheets:
        table, page_text, truncated = _build_sheet(sheet_name, rows, row_limit)
        if table is None or page_text is None:
            warnings.append(f"Sheet '{sheet_name}' is empty and was skipped.")
            continue

        tables.append(table)
        pages.append(
            Page(
                page_number=len(pages) + 1,
                text=page_text,
                source=PageSource.sheet,
            )
        )
        if truncated:
            warnings.append(
                f"Sheet '{sheet_name}' was truncated to the first {row_limit} rows."
            )

    if not tables:
        warnings.append("The file contains no data.")

    return NormalizedDocument(
        filename=filename,
        file_type=file_type,
        pages=pages,
        tables=tables,
        warnings=warnings,
    )


def _build_sheet(
    sheet_name: str,
    rows: Iterable[Iterable[object]],
    row_limit: int,
) -> tuple[Table | None, str | None, bool]:
    non_empty_rows: list[list[str | None]] = []
    truncated = False

    for raw_row in rows:
        row = [_convert_cell(value) for value in raw_row]
        if all(value is None for value in row):
            continue
        if len(non_empty_rows) >= row_limit:
            truncated = True
            break
        non_empty_rows.append(row)

    if not non_empty_rows:
        return None, None, truncated

    width = max(len(row) for row in non_empty_rows)
    while width and all(
        len(row) < width or row[width - 1] is None for row in non_empty_rows
    ):
        width -= 1
    padded_rows = [
        row[:width] + [None] * (width - len(row))
        for row in non_empty_rows
    ]

    headers = _unique_headers(padded_rows[0])
    data_rows = padded_rows[1:]
    table = Table(sheet_name=sheet_name, headers=headers, rows=data_rows)

    # Title rows before the intended header remain present in the rendered page text.
    rendered_rows = [headers, *data_rows]
    page_text = "\n".join(
        [f"Sheet: {sheet_name}"]
        + [" | ".join(value or "" for value in row) for row in rendered_rows]
    )
    return table, page_text, truncated


def _unique_headers(row: list[str | None]) -> list[str]:
    headers: list[str] = []
    used: set[str] = set()

    for index, value in enumerate(row, start=1):
        base = value if value is not None else f"column_{index}"
        header = base
        suffix = 2
        while header in used:
            header = f"{base}_{suffix}"
            suffix += 1
        headers.append(header)
        used.add(header)
    return headers


def _convert_cell(value: object) -> str | None:
    if value is None:
        return None
    if isinstance(value, str):
        stripped = value.strip()
        return stripped or None
    if isinstance(value, bool):
        return "TRUE" if value else "FALSE"
    if isinstance(value, int):
        return str(value)
    if isinstance(value, float):
        if value.is_integer():
            return str(int(value))
        return format(value, ".15g")
    if isinstance(value, datetime):
        if value.time().replace(tzinfo=None) == time.min:
            return value.date().isoformat()
        return value.isoformat(sep=" ")
    if isinstance(value, date):
        return value.isoformat()
    if isinstance(value, time):
        return value.isoformat()
    return str(value)


def _iter_xls_rows(
    worksheet: xlrd.sheet.Sheet,
    workbook: xlrd.book.Book,
) -> Iterator[list[object]]:
    for row_index in range(worksheet.nrows):
        values = worksheet.row_values(row_index)
        cell_types = worksheet.row_types(row_index)
        converted: list[object] = []
        for value, cell_type in zip(values, cell_types):
            if cell_type == xlrd.XL_CELL_DATE:
                converted.append(xlrd.xldate_as_datetime(value, workbook.datemode))
            elif cell_type == xlrd.XL_CELL_NUMBER:
                converted.append(float(value))
            elif cell_type == xlrd.XL_CELL_BOOLEAN:
                converted.append(bool(value))
            elif cell_type == xlrd.XL_CELL_ERROR:
                converted.append("#ERROR")
            elif cell_type in (xlrd.XL_CELL_EMPTY, xlrd.XL_CELL_BLANK):
                converted.append(None)
            else:
                converted.append(str(value))
        yield converted


def _short_error(error: Exception) -> str:
    messages = str(error).strip().splitlines()
    message = messages[0] if messages else type(error).__name__
    return message[:200]
