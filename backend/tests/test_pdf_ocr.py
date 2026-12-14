import io
import shutil
from pathlib import Path

import pymupdf
import pytest
from PIL import Image, ImageDraw, ImageFont

import app.processing.pdf_ocr as pdf_ocr
from app.errors import CorruptedFileError, OCRError
from app.processing.models import FileType, NormalizedDocument, Page, PageSource
from app.processing.ocr import (
    OcrResult,
    OcrUnavailableError,
)
from app.processing.pdf_ocr import apply_ocr_to_flagged_pages
from app.processing.pdf_reader import NO_TEXT_LAYER_WARNING, read_pdf

requires_tesseract = pytest.mark.skipif(
    shutil.which("tesseract") is None,
    reason="Tesseract is not installed",
)


def make_text_png_bytes(text: str) -> bytes:
    image = Image.new("RGB", (1400, 500), "white")
    draw = ImageDraw.Draw(image)
    draw.text(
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
                page.insert_image(
                    page.rect,
                    stream=make_text_png_bytes(content),
                )
        document.save(path)
    return path


@requires_tesseract
def test_ocr_replaces_text_on_two_scanned_pages_and_preserves_input(
    tmp_path: Path,
) -> None:
    path = create_pdf(
        tmp_path / "scanned.pdf",
        [("scanned", "Invoice 12345"), ("scanned", "Invoice 67890")],
    )
    document = read_pdf(path)
    original_snapshot = document.model_dump()

    result = apply_ocr_to_flagged_pages(path, document)

    assert len(result.pages) == 2
    assert all(page.source is PageSource.ocr for page in result.pages)
    assert all("invoice" in page.text.casefold() for page in result.pages)
    assert "12345" in result.pages[0].text
    assert "67890" in result.pages[1].text
    assert all(NO_TEXT_LAYER_WARNING not in page.warnings for page in result.pages)
    assert result is not document
    assert document.model_dump() == original_snapshot


@requires_tesseract
def test_mixed_pdf_preserves_digital_pages_and_order(tmp_path: Path) -> None:
    path = create_pdf(
        tmp_path / "mixed.pdf",
        [
            ("digital", "First digital page has more than twenty characters."),
            ("scanned", "Invoice 12345"),
            ("digital", "Third digital page also has enough text characters."),
        ],
    )
    document = read_pdf(path)

    result = apply_ocr_to_flagged_pages(path, document)

    assert [page.page_number for page in result.pages] == [1, 2, 3]
    assert result.pages[0] == document.pages[0]
    assert result.pages[0].source is PageSource.text
    assert result.pages[1].source is PageSource.ocr
    assert "invoice" in result.pages[1].text.casefold()
    assert "12345" in result.pages[1].text
    assert result.pages[2] == document.pages[2]
    assert result.pages[2].source is PageSource.text


def test_digital_only_document_is_returned_without_opening_pdf(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    path = create_pdf(
        tmp_path / "digital-only.pdf",
        [("digital", "This digital page contains plenty of readable text.")],
    )
    document = read_pdf(path)

    def unexpected_call(*args, **kwargs):
        raise AssertionError("OCR should not be called for a digital-only PDF")

    monkeypatch.setattr(pdf_ocr, "ocr_image", unexpected_call)
    monkeypatch.setattr(pdf_ocr.pymupdf, "open", unexpected_call)

    assert apply_ocr_to_flagged_pages(path, document) is document


@requires_tesseract
def test_blank_page_keeps_no_improvement_warning_and_document_review_warning(
    tmp_path: Path,
) -> None:
    path = create_pdf(
        tmp_path / "blank-middle.pdf",
        [
            ("scanned", "Invoice 12345"),
            ("blank", ""),
            ("scanned", "Invoice 67890"),
        ],
    )
    document = read_pdf(path)

    result = apply_ocr_to_flagged_pages(path, document)

    assert "ocr_no_improvement" in result.pages[1].warnings
    assert any("pages have low OCR confidence or no text" in w for w in result.warnings)


def test_single_page_ocr_failure_is_isolated(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    path = create_pdf(
        tmp_path / "partial-failure.pdf",
        [
            ("scanned", "Invoice 12345"),
            ("digital", "tiny"),
            ("scanned", "Invoice 67890"),
        ],
    )
    document = read_pdf(path)
    calls = 0

    def ocr_page(image: Image.Image, language: str = "eng") -> OcrResult:
        nonlocal calls
        calls += 1
        if calls == 2:
            raise OCRError("simulated OCR failure")
        return OcrResult(
            text=f"Invoice {calls}12345",
            confidence=0.9,
            word_count=2,
        )

    monkeypatch.setattr(pdf_ocr, "ocr_image", ocr_page)

    result = apply_ocr_to_flagged_pages(path, document)

    assert result.pages[0].source is PageSource.ocr
    assert result.pages[1].text == "tiny"
    assert "ocr_failed" in result.pages[1].warnings
    assert result.pages[2].source is PageSource.ocr
    assert any("Page 2 OCR failed" in warning for warning in result.warnings)


def test_ocr_unavailable_error_propagates(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    path = create_pdf(tmp_path / "scanned.pdf", [("scanned", "Invoice 12345")])
    document = read_pdf(path)

    def unavailable(image: Image.Image, language: str = "eng") -> OcrResult:
        raise OcrUnavailableError()

    monkeypatch.setattr(pdf_ocr, "ocr_image", unavailable)

    with pytest.raises(OcrUnavailableError):
        apply_ocr_to_flagged_pages(path, document)


def test_corrupt_pdf_cannot_be_reopened_for_ocr(tmp_path: Path) -> None:
    path = tmp_path / "corrupt.pdf"
    path.write_bytes(b"not a valid PDF")
    document = NormalizedDocument(
        filename="corrupt.pdf",
        file_type=FileType.pdf,
        pages=[
            Page(
                page_number=1,
                text="",
                source=PageSource.text,
                warnings=[NO_TEXT_LAYER_WARNING],
            )
        ],
    )

    with pytest.raises(
        CorruptedFileError,
        match="The PDF could not be reopened for OCR:",
    ):
        apply_ocr_to_flagged_pages(path, document)


def test_max_pixels_limits_rendered_image_size(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    path = create_pdf(tmp_path / "scanned.pdf", [("scanned", "Invoice 12345")])
    document = read_pdf(path)
    image_sizes: list[tuple[int, int]] = []

    def record_size(image: Image.Image, language: str = "eng") -> OcrResult:
        image_sizes.append(image.size)
        return OcrResult(
            text="Invoice 12345 extracted from this scanned page",
            confidence=0.9,
            word_count=7,
        )

    monkeypatch.setattr(pdf_ocr, "ocr_image", record_size)

    apply_ocr_to_flagged_pages(path, document, max_pixels=50_000)

    assert len(image_sizes) == 1
    width, height = image_sizes[0]
    assert width * height <= 50_500


def test_progress_reports_each_flagged_page_and_ignores_callback_errors(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    path = create_pdf(
        tmp_path / "progress.pdf",
        [
            ("scanned", "Invoice 12345"),
            ("scanned", "Invoice 67890"),
            ("scanned", "Invoice 24680"),
        ],
    )
    document = read_pdf(path)
    events: list[tuple[int, int]] = []

    def fake_ocr(image: Image.Image, language: str = "eng") -> OcrResult:
        return OcrResult(
            text="Invoice contains enough extracted text",
            confidence=0.9,
            word_count=5,
        )

    def progress(current: int, total: int) -> None:
        events.append((current, total))
        raise RuntimeError("progress callback failed")

    monkeypatch.setattr(pdf_ocr, "ocr_image", fake_ocr)

    result = apply_ocr_to_flagged_pages(
        path,
        document,
        progress=progress,
    )

    assert events == [(1, 3), (2, 3), (3, 3)]
    assert all(page.source is PageSource.ocr for page in result.pages)
