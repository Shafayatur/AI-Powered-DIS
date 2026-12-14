import shutil
from pathlib import Path

import pytest
from PIL import Image, ImageDraw, ImageFont

import app.processing.image_reader as image_reader
from app.errors import CorruptedFileError, OCRError
from app.processing.models import FileType, PageSource
from app.processing.ocr import (
    OcrResult,
    OcrUnavailableError,
)
from app.processing.image_reader import read_image

requires_tesseract = pytest.mark.skipif(
    shutil.which("tesseract") is None,
    reason="Tesseract is not installed",
)


def make_text_image(lines: list[str]) -> Image.Image:
    image = Image.new("RGB", (1400, 500), "white")
    draw = ImageDraw.Draw(image)
    font = ImageFont.load_default(size=48)
    for index, line in enumerate(lines):
        draw.text((50, 50 + index * 90), line, fill="black", font=font)
    return image


@pytest.mark.parametrize(
    ("extension", "image_format"),
    [(".png", "PNG"), (".jpg", "JPEG")],
)
@requires_tesseract
def test_read_image_png_and_jpg(
    tmp_path: Path, extension: str, image_format: str
) -> None:
    path = tmp_path / f"invoice{extension}"
    make_text_image(["Invoice 12345"]).save(path, format=image_format)

    result = read_image(path, filename="chosen-name")

    assert result.page_count == 1
    assert result.file_type is FileType.image
    assert result.pages[0].source is PageSource.ocr
    assert "invoice" in result.pages[0].text.casefold()
    assert "12345" in result.pages[0].text
    assert result.filename == "chosen-name"


@requires_tesseract
def test_read_three_frame_tiff(tmp_path: Path) -> None:
    path = tmp_path / "three-frames.tiff"
    frames = [
        make_text_image([f"Invoice {number}1234"])
        for number in range(1, 4)
    ]
    frames[0].save(path, save_all=True, append_images=frames[1:])

    result = read_image(path)

    assert result.page_count == 3
    assert [page.page_number for page in result.pages] == [1, 2, 3]
    assert all(page.source is PageSource.ocr for page in result.pages)
    assert all("invoice" in page.text.casefold() for page in result.pages)


@requires_tesseract
def test_blank_image_has_page_and_document_warnings(tmp_path: Path) -> None:
    path = tmp_path / "blank.png"
    make_text_image([]).save(path)

    result = read_image(path)

    assert "no_text_detected" in result.pages[0].warnings
    assert any("1 of 1 pages" in warning for warning in result.warnings)


def test_corrupt_png_raises_corrupted_file_error(tmp_path: Path) -> None:
    path = tmp_path / "corrupt.png"
    path.write_bytes(b"\x89PNG\r\n\x1a\nrandom bytes")

    with pytest.raises(CorruptedFileError, match="image could not be read"):
        read_image(path)


def test_truncated_png_raises_corrupted_file_error(tmp_path: Path) -> None:
    valid_path = tmp_path / "valid.png"
    make_text_image(["Invoice 12345"]).save(valid_path)
    truncated_path = tmp_path / "truncated.png"
    truncated_path.write_bytes(valid_path.read_bytes()[:33])

    with pytest.raises(CorruptedFileError, match="image could not be read"):
        read_image(truncated_path)


def test_ocr_failure_is_isolated_to_one_tiff_frame(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    path = tmp_path / "partial-failure.tiff"
    frames = [make_text_image([f"Invoice {number}1234"]) for number in range(1, 4)]
    frames[0].save(path, save_all=True, append_images=frames[1:])
    calls = 0

    def ocr_one_frame(image: Image.Image, language: str = "eng") -> OcrResult:
        del image, language
        nonlocal calls
        calls += 1
        if calls == 2:
            raise OCRError("Simulated OCR failure")
        return OcrResult(text=f"Invoice {calls}1234", confidence=0.9, word_count=2)

    monkeypatch.setattr(image_reader, "ocr_image", ocr_one_frame)

    result = read_image(path)

    assert result.pages[0].text == "Invoice 11234"
    assert result.pages[1].text == ""
    assert result.pages[1].warnings == ["ocr_failed"]
    assert result.pages[2].text == "Invoice 31234"
    assert any("Page 2 could not be read" in warning for warning in result.warnings)


def test_ocr_unavailable_error_propagates(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    path = tmp_path / "image.png"
    make_text_image(["Invoice 12345"]).save(path)

    def ocr_unavailable(image: Image.Image, language: str = "eng") -> OcrResult:
        del image, language
        raise OcrUnavailableError()

    monkeypatch.setattr(image_reader, "ocr_image", ocr_unavailable)

    with pytest.raises(OcrUnavailableError):
        read_image(path)
