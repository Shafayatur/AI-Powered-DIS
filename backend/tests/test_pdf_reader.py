from pathlib import Path

import pymupdf
import pytest

from app.errors import CorruptedFileError, PasswordProtectedError
from app.processing.models import PageSource
from app.processing.pdf_reader import (
    MIN_TEXT_CHARS,
    NO_TEXT_LAYER_WARNING,
    pages_needing_ocr,
    read_pdf,
)


def create_pdf(path: Path, page_texts: list[str | None]) -> Path:
    with pymupdf.open() as document:
        for text in page_texts:
            page = document.new_page()
            if text:
                page.insert_text((72, 72), text)
        document.save(path)
    return path


def test_reads_three_page_digital_pdf(tmp_path: Path) -> None:
    page_texts = [
        f"Page {number} has enough useful text for extraction."
        for number in range(1, 4)
    ]
    path = create_pdf(tmp_path / "digital.pdf", page_texts)

    result = read_pdf(path)

    assert result.page_count == 3
    assert [page.page_number for page in result.pages] == [1, 2, 3]
    assert all(page.source is PageSource.text for page in result.pages)
    assert all(text in page.text for text, page in zip(page_texts, result.pages))
    assert all(page.warnings == [] for page in result.pages)
    assert result.warnings == []
    assert result.is_empty is False


def test_text_is_extracted_in_visual_order(tmp_path: Path) -> None:
    path = tmp_path / "ordered.pdf"
    with pymupdf.open() as document:
        page = document.new_page()
        page.insert_text((72, 72), "Upper line comes before the lower line.")
        page.insert_text((72, 180), "Lower line comes after the upper line.")
        document.save(path)

    result = read_pdf(path)
    text = result.pages[0].text

    assert text.index("Upper line") < text.index("Lower line")


def test_blank_page_is_flagged_for_ocr(tmp_path: Path) -> None:
    path = create_pdf(
        tmp_path / "blank-middle.pdf",
        [
            "First page contains enough text to avoid an OCR warning.",
            None,
            "Third page contains enough text to avoid an OCR warning.",
        ],
    )

    result = read_pdf(path)

    assert result.page_count == 3
    assert NO_TEXT_LAYER_WARNING in result.pages[1].warnings
    assert any("1 of 3 pages" in warning for warning in result.warnings)
    assert pages_needing_ocr(result) == [2]


def test_image_only_page_is_flagged_for_ocr(tmp_path: Path) -> None:
    path = tmp_path / "image-only.pdf"
    with pymupdf.open() as document:
        page = document.new_page()
        pixmap = pymupdf.Pixmap(
            pymupdf.csRGB, pymupdf.IRect(0, 0, 8, 8), 0
        )
        pixmap.clear_with(255)
        page.insert_image(pymupdf.Rect(72, 72, 172, 172), pixmap=pixmap)
        document.save(path)

    result = read_pdf(path)

    assert result.pages[0].text == ""
    assert NO_TEXT_LAYER_WARNING in result.pages[0].warnings
    assert pages_needing_ocr(result) == [1]


def test_password_protected_pdf_raises(tmp_path: Path) -> None:
    path = tmp_path / "protected.pdf"
    with pymupdf.open() as document:
        page = document.new_page()
        page.insert_text((72, 72), "This page contains enough text.")
        document.save(
            path,
            encryption=pymupdf.PDF_ENCRYPT_AES_256,
            user_pw="secret",
            owner_pw="owner",
        )

    with pytest.raises(PasswordProtectedError):
        read_pdf(path)


@pytest.mark.parametrize("damaged_content", [b"%PDF-1.4\x00random bytes"])
def test_damaged_pdf_raises_corrupted_file_error(
    tmp_path: Path, damaged_content: bytes
) -> None:
    path = tmp_path / "damaged.pdf"
    path.write_bytes(damaged_content)

    with pytest.raises(CorruptedFileError):
        read_pdf(path)


def test_truncated_pdf_raises_corrupted_file_error(tmp_path: Path) -> None:
    valid_path = create_pdf(
        tmp_path / "valid.pdf",
        ["This page contains enough text for a valid PDF."],
    )
    truncated_path = tmp_path / "truncated.pdf"
    truncated_path.write_bytes(valid_path.read_bytes()[:16])

    with pytest.raises(CorruptedFileError):
        read_pdf(truncated_path)


def test_zero_byte_pdf_raises_corrupted_file_error(tmp_path: Path) -> None:
    path = tmp_path / "empty.pdf"
    path.write_bytes(b"")

    with pytest.raises(CorruptedFileError):
        read_pdf(path)


def test_page_extraction_failure_does_not_stop_other_pages(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    path = create_pdf(
        tmp_path / "partial-failure.pdf",
        [
            "First page contains enough text for extraction.",
            "Second page will fail during extraction.",
            "Third page contains enough text for extraction.",
        ],
    )
    original_get_text = pymupdf.Page.get_text

    def fail_second_page(page, *args, **kwargs):
        if page.number == 1:
            raise RuntimeError("simulated extraction failure")
        return original_get_text(page, *args, **kwargs)

    monkeypatch.setattr(pymupdf.Page, "get_text", fail_second_page)
    result = read_pdf(path)

    assert "First page" in result.pages[0].text
    assert result.pages[1].text == ""
    assert result.pages[1].warnings == [
        NO_TEXT_LAYER_WARNING,
        "page_extraction_failed",
    ]
    assert "Third page" in result.pages[2].text
    assert any("Page 2 could not be read" in warning for warning in result.warnings)
    assert pages_needing_ocr(result) == [2]


def test_reads_one_hundred_pages_with_sequential_numbering(tmp_path: Path) -> None:
    page_texts = [
        f"Page number {number} has enough text to be a digital page."
        for number in range(1, 101)
    ]
    path = create_pdf(tmp_path / "hundred-pages.pdf", page_texts)

    result = read_pdf(path)

    assert result.page_count == 100
    assert [page.page_number for page in result.pages] == list(range(1, 101))
    assert all(len(page.text.replace(" ", "")) >= MIN_TEXT_CHARS for page in result.pages)


def test_filename_argument_overrides_path_name(tmp_path: Path) -> None:
    path = create_pdf(tmp_path / "stored-name.pdf", ["Text that has enough characters."])

    assert read_pdf(path, filename="display-name.pdf").filename == "display-name.pdf"
    assert read_pdf(path).filename == "stored-name.pdf"
