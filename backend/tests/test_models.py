import pytest
from pydantic import ValidationError

from app.errors import (
    CorruptedFileError,
    EmptyFileError,
    FileTooLargeError,
    OCRError,
    PasswordProtectedError,
    UnsupportedFileTypeError,
)
from app.processing.models import (
    FileType,
    NormalizedDocument,
    Page,
    PageSource,
    Table,
)


def test_page_table_and_document_models() -> None:
    page = Page(
        page_number=1,
        text="Invoice",
        source=PageSource.text,
        ocr_confidence=0.9,
    )
    table = Table(sheet_name="Sheet1", headers=["Item"], rows=[["Paper"], [None]])
    document = NormalizedDocument(
        filename="invoice.pdf",
        file_type=FileType.pdf,
        pages=[page],
        tables=[table],
    )

    assert page.warnings == []
    assert table.row_count == 2
    assert document.page_count == 1
    assert document.is_empty is False


@pytest.mark.parametrize(
    "page_data",
    [
        {"page_number": 0, "text": "", "source": PageSource.text},
        {
            "page_number": 1,
            "text": "",
            "source": PageSource.ocr,
            "ocr_confidence": 1.5,
        },
    ],
)
def test_page_rejects_invalid_values(page_data: dict[str, object]) -> None:
    with pytest.raises(ValidationError):
        Page(**page_data)


def test_full_text_includes_page_markers_and_blank_line_separator() -> None:
    document = NormalizedDocument(
        filename="pages.pdf",
        file_type=FileType.pdf,
        pages=[
            Page(page_number=1, text="First page", source=PageSource.text),
            Page(page_number=2, text="Second page", source=PageSource.text),
        ],
    )

    assert document.full_text == (
        "--- Page 1 ---\nFirst page\n\n--- Page 2 ---\nSecond page"
    )


@pytest.mark.parametrize(
    ("pages", "tables", "expected"),
    [
        ([], [], True),
        ([Page(page_number=1, text=" \n", source=PageSource.text)], [], True),
        ([], [Table(sheet_name="Sheet1", headers=[], rows=[])], False),
        (
            [Page(page_number=1, text="Content", source=PageSource.text)],
            [],
            False,
        ),
    ],
)
def test_is_empty(pages: list[Page], tables: list[Table], expected: bool) -> None:
    document = NormalizedDocument(
        filename="document",
        file_type=FileType.csv,
        pages=pages,
        tables=tables,
    )

    assert document.is_empty is expected


@pytest.mark.parametrize(
    ("error_type", "code", "default_message"),
    [
        (
            UnsupportedFileTypeError,
            "UNSUPPORTED_FILE_TYPE",
            "This file type is not supported.",
        ),
        (
            FileTooLargeError,
            "FILE_TOO_LARGE",
            "This file exceeds the upload size limit.",
        ),
        (EmptyFileError, "EMPTY_FILE", "The uploaded file is empty."),
        (
            CorruptedFileError,
            "CORRUPTED_FILE",
            "The file could not be read because it is corrupted.",
        ),
        (
            PasswordProtectedError,
            "PASSWORD_PROTECTED",
            "The file is password-protected and cannot be processed.",
        ),
        (
            OCRError,
            "OCR_FAILED",
            "Text could not be extracted from the image.",
        ),
    ],
)
def test_processing_errors(error_type, code: str, default_message: str) -> None:
    error = error_type()

    assert error.code == code
    assert error.message == default_message
    assert error.to_dict() == {"code": code, "message": default_message}


def test_processing_error_custom_message() -> None:
    error = UnsupportedFileTypeError("Please upload a PDF.")

    assert error.message == "Please upload a PDF."
    assert error.to_dict() == {
        "code": "UNSUPPORTED_FILE_TYPE",
        "message": "Please upload a PDF.",
    }
