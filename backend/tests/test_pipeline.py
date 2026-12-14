import io
import shutil
from pathlib import Path
from typing import cast

import openpyxl
import pymupdf
import pytest
from PIL import Image, ImageDraw, ImageFont

import app.processing.pdf_ocr as pdf_ocr
import app.processing.pipeline as pipeline
from app.errors import CorruptedFileError, ProcessingError, UnsupportedFileTypeError
from app.processing.models import FileType, PageSource
from app.processing.pipeline import process_file, process_stored_file
from app.processing.upload import save_upload

requires_tesseract = pytest.mark.skipif(
    shutil.which("tesseract") is None,
    reason="Tesseract is not installed",
)


def make_text_png_bytes(text: str) -> bytes:
    image = Image.new("RGB", (1400, 500), "white")
    ImageDraw.Draw(image).text(
        (50, 50),
        text,
        fill="black",
        font=ImageFont.load_default(size=48),
    )
    output = io.BytesIO()
    image.save(output, format="PNG")
    return output.getvalue()


def create_pdf(path: Path, pages: list[tuple[str, str]]) -> Path:
    with pymupdf.open() as document:
        for page_kind, content in pages:
            page = document.new_page()
            if page_kind == "digital":
                page.insert_text((72, 72), content)
            elif page_kind == "scanned":
                page.insert_image(page.rect, stream=make_text_png_bytes(content))
        document.save(path)
    return path


def create_xlsx(path: Path) -> Path:
    workbook = openpyxl.Workbook()
    worksheet = workbook.active
    worksheet.append(["item", "count"])
    worksheet.append(["Invoice 12345", 2])
    workbook.save(path)
    workbook.close()
    return path


def create_xls(path: Path) -> Path:
    xlwt = pytest.importorskip("xlwt")
    workbook = xlwt.Workbook()
    worksheet = workbook.add_sheet("Data")
    worksheet.write(0, 0, "item")
    worksheet.write(0, 1, "count")
    worksheet.write(1, 0, "Invoice 12345")
    worksheet.write(1, 1, 2)
    workbook.save(str(path))
    return path


def test_dispatch_digital_pdf_does_not_call_ocr(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    path = create_pdf(
        tmp_path / "digital.pdf",
        [("digital", "Digital invoice 12345 has readable content.")],
    )

    def fail_ocr(*args, **kwargs):
        raise AssertionError("digital PDF should not invoke OCR")

    monkeypatch.setattr(pdf_ocr, "ocr_image", fail_ocr)

    result = process_file(path, FileType.pdf)

    assert result.file_type is FileType.pdf
    assert "invoice" in result.pages[0].text.casefold()
    assert result.pages[0].source is PageSource.text


@requires_tesseract
def test_dispatch_png(tmp_path: Path) -> None:
    path = tmp_path / "invoice.png"
    path.write_bytes(make_text_png_bytes("Invoice 12345"))

    result = process_file(path, FileType.image)

    assert result.file_type is FileType.image
    assert "invoice" in result.pages[0].text.casefold()
    assert "12345" in result.pages[0].text


def test_dispatch_xlsx(tmp_path: Path) -> None:
    path = create_xlsx(tmp_path / "invoice.xlsx")

    result = process_file(path, FileType.xlsx)

    assert result.file_type is FileType.xlsx
    assert "Invoice 12345" in result.tables[0].rows[0][0]


def test_dispatch_xls(tmp_path: Path) -> None:
    path = create_xls(tmp_path / "invoice.xls")

    result = process_file(path, FileType.xls)

    assert result.file_type is FileType.xls
    assert "Invoice 12345" in result.tables[0].rows[0][0]


def test_dispatch_csv(tmp_path: Path) -> None:
    path = tmp_path / "invoice.csv"
    path.write_text("item,count\nInvoice 12345,2\n", encoding="utf-8")

    result = process_file(path, FileType.csv)

    assert result.file_type is FileType.csv
    assert "Invoice 12345" in result.tables[0].rows[0][0]


@requires_tesseract
def test_mixed_pdf_only_ocr_processes_the_scanned_page(tmp_path: Path) -> None:
    path = create_pdf(
        tmp_path / "mixed.pdf",
        [
            ("digital", "This digital invoice page has enough readable text."),
            ("scanned", "Invoice 12345"),
        ],
    )

    result = process_file(path, FileType.pdf)

    assert result.pages[0].source is PageSource.text
    assert "digital invoice" in result.pages[0].text.casefold()
    assert result.pages[1].source is PageSource.ocr
    assert "invoice" in result.pages[1].text.casefold()
    assert "12345" in result.pages[1].text


@requires_tesseract
def test_progress_order_and_callback_failures_do_not_stop_processing(
    tmp_path: Path,
) -> None:
    path = create_pdf(
        tmp_path / "scanned.pdf",
        [("scanned", "Invoice 12345"), ("scanned", "Invoice 67890")],
    )
    events: list[tuple[str, int, int]] = []

    def progress(stage: str, current: int, total: int) -> None:
        events.append((stage, current, total))
        raise RuntimeError("progress callback failed")

    result = process_file(path, FileType.pdf, progress=progress)

    assert events == [
        ("reading", 0, 1),
        ("reading", 1, 1),
        ("ocr", 1, 2),
        ("ocr", 2, 2),
    ]
    assert result.page_count == 2
    assert all(page.source is PageSource.ocr for page in result.pages)


def test_empty_document_gets_no_readable_content_warning(tmp_path: Path) -> None:
    path = tmp_path / "empty.csv"
    path.write_text(" \n\t \n", encoding="utf-8")

    result = process_file(path, FileType.csv)

    assert result.is_empty
    assert "No readable content was found in this file." in result.warnings


def test_unsupported_file_type_raises() -> None:
    with pytest.raises(UnsupportedFileTypeError):
        process_file(Path("unused"), cast(FileType, "invalid"))


def test_processing_error_from_reader_propagates_unchanged(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    expected_error = UnsupportedFileTypeError("reader rejected file")

    def fail_read(*args, **kwargs):
        raise expected_error

    monkeypatch.setattr(pipeline, "read_csv", fail_read)

    with pytest.raises(UnsupportedFileTypeError) as error:
        process_file(tmp_path / "input.csv", FileType.csv)

    assert error.value is expected_error


def test_unexpected_reader_error_is_wrapped(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    def fail_read(*args, **kwargs):
        raise RuntimeError("reader broke\nadditional detail")

    monkeypatch.setattr(pipeline, "read_csv", fail_read)

    with pytest.raises(ProcessingError) as error:
        process_file(tmp_path / "input.csv", FileType.csv)

    assert error.value.code == "PROCESSING_FAILED"
    assert error.value.message == (
        "Unexpected error while processing the file: reader broke"
    )


def _process_stored_bytes(
    content: bytes,
    filename: str,
    upload_dir: Path,
) -> object:
    stored = save_upload(
        io.BytesIO(content),
        filename,
        upload_dir=upload_dir,
        max_bytes=2 * 1024 * 1024,
    )
    return process_stored_file(stored)


def test_stored_pdf_is_uploaded_and_processed(tmp_path: Path) -> None:
    path = create_pdf(
        tmp_path / "source.pdf",
        [("digital", "Stored invoice 12345 has enough readable text.")],
    )

    result = _process_stored_bytes(path.read_bytes(), "invoice.pdf", tmp_path)

    assert result.file_type is FileType.pdf
    assert result.filename == "invoice.pdf"
    assert "12345" in result.pages[0].text


@requires_tesseract
def test_stored_png_is_uploaded_and_processed(tmp_path: Path) -> None:
    result = _process_stored_bytes(
        make_text_png_bytes("Invoice 12345"),
        "invoice.png",
        tmp_path,
    )

    assert result.file_type is FileType.image
    assert "invoice" in result.pages[0].text.casefold()
    assert "12345" in result.pages[0].text


def test_stored_xlsx_is_uploaded_and_processed(tmp_path: Path) -> None:
    path = create_xlsx(tmp_path / "source.xlsx")

    result = _process_stored_bytes(path.read_bytes(), "invoice.xlsx", tmp_path)

    assert result.file_type is FileType.xlsx
    assert "Invoice 12345" in result.tables[0].rows[0][0]


def test_stored_csv_is_uploaded_and_processed(tmp_path: Path) -> None:
    result = _process_stored_bytes(
        b"item,count\nInvoice 12345,2\n",
        "invoice.csv",
        tmp_path,
    )

    assert result.file_type is FileType.csv
    assert "Invoice 12345" in result.tables[0].rows[0][0]


def test_uploaded_corrupt_pdf_is_rejected_by_reader(tmp_path: Path) -> None:
    stored = save_upload(
        io.BytesIO(b"%PDF-1.4 random bytes"),
        "corrupt.pdf",
        upload_dir=tmp_path,
        max_bytes=1024,
    )

    with pytest.raises(CorruptedFileError):
        process_stored_file(stored)
