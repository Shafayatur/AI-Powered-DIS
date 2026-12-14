import datetime
import zipfile
from pathlib import Path

import openpyxl
import pytest

import app.processing.spreadsheet_reader as spreadsheet_reader
from app.errors import CorruptedFileError, FileTooLargeError
from app.processing.models import FileType, PageSource
from app.processing.spreadsheet_reader import read_csv, read_xls, read_xlsx


def save_workbook(path: Path, workbook: openpyxl.Workbook) -> Path:
    workbook.save(path)
    workbook.close()
    return path


def test_xlsx_reads_nonempty_sheets_and_skips_empty_sheet(tmp_path: Path) -> None:
    workbook = openpyxl.Workbook()
    first = workbook.active
    first.title = "First"
    first.append(["Name", "Value"])
    first.append(["Ada", 10])
    workbook.create_sheet("Empty")
    third = workbook.create_sheet("Third")
    third.append(["Item", "Count"])
    third.append(["Book", 2])
    path = save_workbook(tmp_path / "sheets.xlsx", workbook)

    result = read_xlsx(path)

    assert len(result.tables) == 2
    assert [page.page_number for page in result.pages] == [1, 2]
    assert all(page.source is PageSource.sheet for page in result.pages)
    assert result.pages[0].text.startswith("Sheet: First")
    assert result.pages[1].text.startswith("Sheet: Third")
    assert any("Sheet 'Empty' is empty and was skipped." == w for w in result.warnings)


def test_xlsx_converts_cell_values(tmp_path: Path) -> None:
    workbook = openpyxl.Workbook()
    worksheet = workbook.active
    worksheet.append(["integer", "float", "date", "datetime", "boolean", "empty", "tail"])
    worksheet.append(
        [
            1250,
            10.5,
            datetime.date(2026, 12, 14),
            datetime.datetime(2026, 12, 14, 15, 30, 45),
            True,
            None,
            "kept",
        ]
    )
    path = save_workbook(tmp_path / "values.xlsx", workbook)

    result = read_xlsx(path)
    row = result.tables[0].rows[0]

    assert row == [
        "1250",
        "10.5",
        "2026-12-14",
        "2026-12-14 15:30:45",
        "TRUE",
        None,
        "kept",
    ]


def test_xlsx_merged_cells_keep_top_left_value(tmp_path: Path) -> None:
    workbook = openpyxl.Workbook()
    worksheet = workbook.active
    worksheet.merge_cells("A1:B1")
    worksheet["A1"] = "Merged title"
    path = save_workbook(tmp_path / "merged.xlsx", workbook)

    result = read_xlsx(path)

    assert result.tables[0].headers == ["Merged title"]
    assert result.pages[0].text.count("Merged title") == 1


def test_xlsx_blank_and_duplicate_headers_are_normalized(tmp_path: Path) -> None:
    workbook = openpyxl.Workbook()
    worksheet = workbook.active
    worksheet.append(["", "name", "name"])
    worksheet.append(["row", "Ada", "Lovelace"])
    path = save_workbook(tmp_path / "headers.xlsx", workbook)

    result = read_xlsx(path)

    assert result.tables[0].headers == ["column_1", "name", "name_2"]


def test_xlsx_ragged_rows_are_padded_and_blank_rows_dropped(
    tmp_path: Path,
) -> None:
    workbook = openpyxl.Workbook()
    worksheet = workbook.active
    worksheet.append(["name", "age", "note", None])
    worksheet.append(["Ada"])
    worksheet.append([None, None, None, None])
    worksheet.append(["Grace", 37])
    path = save_workbook(tmp_path / "ragged.xlsx", workbook)

    result = read_xlsx(path)

    assert result.tables[0].headers == ["name", "age", "note"]
    assert result.tables[0].rows == [
        ["Ada", None, None],
        ["Grace", "37", None],
    ]


def test_xlsx_row_limit_includes_header_and_warns(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(spreadsheet_reader, "MAX_ROWS_PER_SHEET", 5)
    workbook = openpyxl.Workbook()
    worksheet = workbook.active
    worksheet.append(["value"])
    for row_number in range(1, 20):
        worksheet.append([row_number])
    path = save_workbook(tmp_path / "large.xlsx", workbook)

    result = read_xlsx(path)

    assert len(result.tables[0].rows) == 4
    assert "Sheet 'Sheet' was truncated to the first 5 rows." in result.warnings


def test_xlsx_decompressed_size_limit(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(spreadsheet_reader, "MAX_UNCOMPRESSED_BYTES", 1000)
    workbook = openpyxl.Workbook()
    worksheet = workbook.active
    for row in range(30):
        worksheet.append([f"row-{row}-" + "x" * 50 for _ in range(10)])
    path = save_workbook(tmp_path / "large-content.xlsx", workbook)

    with pytest.raises(
        FileTooLargeError,
        match="The workbook is too large when decompressed.",
    ):
        read_xlsx(path)


def test_corrupt_xlsx_files_raise_corrupted_file_error(tmp_path: Path) -> None:
    malformed_path = tmp_path / "malformed.xlsx"
    with zipfile.ZipFile(malformed_path, "w") as archive:
        archive.writestr("[Content_Types].xml", "not valid XML")
        archive.writestr("xl/workbook.xml", "not valid XML")

    valid_path = save_workbook(tmp_path / "valid.xlsx", openpyxl.Workbook())
    truncated_path = tmp_path / "truncated.xlsx"
    truncated_path.write_bytes(valid_path.read_bytes()[:20])

    with pytest.raises(CorruptedFileError, match="The workbook could not be read:"):
        read_xlsx(malformed_path)
    with pytest.raises(CorruptedFileError, match="The workbook could not be read:"):
        read_xlsx(truncated_path)


def test_empty_xlsx_returns_empty_document_with_warning(tmp_path: Path) -> None:
    path = save_workbook(tmp_path / "empty.xlsx", openpyxl.Workbook())

    result = read_xlsx(path)

    assert result.pages == []
    assert result.tables == []
    assert "The file contains no data." in result.warnings


def test_xls_reads_numbers_text_and_dates(tmp_path: Path) -> None:
    xlwt = pytest.importorskip("xlwt")
    workbook = xlwt.Workbook()
    worksheet = workbook.add_sheet("Data")
    worksheet.write(0, 0, "number")
    worksheet.write(0, 1, "text")
    worksheet.write(0, 2, "date")
    worksheet.write(1, 0, 1250)
    worksheet.write(1, 1, "Café")
    date_style = xlwt.easyxf(num_format_str="YYYY-MM-DD")
    worksheet.write(1, 2, datetime.datetime(2026, 12, 14), date_style)
    path = tmp_path / "data.xls"
    workbook.save(str(path))

    result = read_xls(path)

    assert result.file_type is FileType.xls
    assert result.tables[0].rows == [["1250", "Café", "2026-12-14"]]


def test_garbage_xls_raises_corrupted_file_error(tmp_path: Path) -> None:
    path = tmp_path / "garbage.xls"
    path.write_bytes(b"not an Excel workbook")

    with pytest.raises(CorruptedFileError, match="The workbook could not be read:"):
        read_xls(path)


@pytest.mark.parametrize(
    "content",
    [
        "name,amount\nAda,10\nGrace,20\n",
        "name;amount\nAda;10\nGrace;20\n",
        "name\tamount\nAda\t10\nGrace\t20\n",
    ],
)
def test_csv_sniffs_delimiters(tmp_path: Path, content: str) -> None:
    path = tmp_path / "data.csv"
    path.write_text(content, encoding="utf-8")

    result = read_csv(path)

    assert result.tables[0].headers == ["name", "amount"]
    assert result.tables[0].rows == [["Ada", "10"], ["Grace", "20"]]


def test_csv_reads_utf8_bom(tmp_path: Path) -> None:
    path = tmp_path / "bom.csv"
    path.write_bytes("\ufeffname,value\nAda,1\n".encode("utf-8"))

    result = read_csv(path)

    assert result.tables[0].headers == ["name", "value"]


def test_csv_preserves_quoted_commas_and_newlines(tmp_path: Path) -> None:
    path = tmp_path / "quoted.csv"
    path.write_text('name,address\nAda,"New York, NY\nSuite 2"\n', encoding="utf-8")

    result = read_csv(path)

    assert result.tables[0].rows == [["Ada", "New York, NY\nSuite 2"]]


def test_csv_retries_latin1_after_unicode_decode_error(tmp_path: Path) -> None:
    path = tmp_path / "latin1.csv"
    path.write_bytes(b"name\nCaf\xe9\n")

    result = read_csv(path)

    assert result.tables[0].rows == [["Café"]]
    assert (
        "The file was not valid UTF-8 and was read as latin-1; some characters may be wrong."
        in result.warnings
    )


def test_csv_ragged_rows_are_padded_and_blank_lines_skipped(tmp_path: Path) -> None:
    path = tmp_path / "ragged.csv"
    path.write_text("a,b,c\none\n\n two,three\n", encoding="utf-8")

    result = read_csv(path)

    assert result.tables[0].rows == [
        ["one", None, None],
        ["two", "three", None],
    ]


def test_whitespace_only_csv_returns_empty_document(tmp_path: Path) -> None:
    path = tmp_path / "whitespace.csv"
    path.write_text("   \n\t  \n", encoding="utf-8")

    result = read_csv(path)

    assert result.pages == []
    assert result.tables == []
    assert "The file contains no data." in result.warnings


def test_filename_argument_overrides_path_name(tmp_path: Path) -> None:
    path = tmp_path / "stored.csv"
    path.write_text("name\nAda\n", encoding="utf-8")

    assert read_csv(path, filename="display.csv").filename == "display.csv"
    assert read_csv(path).filename == "stored.csv"


def test_csv_sheet_name_comes_from_display_filename(tmp_path):
    from app.processing.spreadsheet_reader import read_csv

    stored = tmp_path / "3f2a9c0d.csv"
    stored.write_text("name,amount\nAda,10\n", encoding="utf-8")

    document = read_csv(stored, filename="invoice_2026.csv")

    assert document.tables[0].sheet_name == "invoice_2026"
    assert document.pages[0].text.startswith("Sheet: invoice_2026")
