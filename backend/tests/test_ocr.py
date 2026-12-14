import shutil

import pytesseract
import pytest
from PIL import Image, ImageDraw, ImageFilter, ImageFont

import app.processing.ocr as ocr_module
from app.errors import OCRError
from app.processing.ocr import OcrResult, OcrUnavailableError, ocr_image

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


@requires_tesseract
def test_ocr_image_extracts_clear_text() -> None:
    result = ocr_image(make_text_image(["Invoice 12345"]))

    assert "invoice" in result.text.casefold()
    assert "12345" in result.text
    assert result.confidence is not None
    assert 0.5 < result.confidence <= 1
    assert result.word_count > 0


@requires_tesseract
def test_blank_image_returns_empty_text() -> None:
    result = ocr_image(make_text_image([]))

    assert result.text == ""
    assert result.word_count == 0


@requires_tesseract
def test_transparent_rgba_and_palette_images_are_supported() -> None:
    rgba = Image.new("RGBA", (1400, 500), (255, 255, 255, 0))
    ImageDraw.Draw(rgba).text(
        (50, 50),
        "Invoice 12345",
        fill=(0, 0, 0, 255),
        font=ImageFont.load_default(size=48),
    )
    palette = make_text_image(["Invoice 12345"]).convert("P")
    palette.info["transparency"] = 255

    assert isinstance(ocr_image(rgba), OcrResult)
    assert isinstance(ocr_image(palette), OcrResult)


@requires_tesseract
def test_blurred_downscaled_image_is_processed() -> None:
    image = make_text_image(["Invoice 12345"])
    blurred_downscaled = image.filter(ImageFilter.GaussianBlur(radius=2)).resize(
        (700, 250)
    )

    result = ocr_image(blurred_downscaled)

    assert result.confidence is not None or result.text == ""


def _tesseract_data(word: str, confidence: int) -> dict[str, list[object]]:
    return {
        "text": [word],
        "conf": [str(confidence)],
        "block_num": [1],
        "par_num": [1],
        "line_num": [1],
    }


def test_confident_standard_variant_runs_once(monkeypatch: pytest.MonkeyPatch) -> None:
    calls = 0

    def image_to_data(*_args, **_kwargs):
        del _args, _kwargs
        nonlocal calls
        calls += 1
        return _tesseract_data("Invoice", 90)

    monkeypatch.setattr(ocr_module.pytesseract, "image_to_data", image_to_data)

    result = ocr_image(make_text_image(["Invoice 12345"]))

    assert calls == 1
    assert result.text == "Invoice"
    assert result.confidence == 0.9


def test_low_confidence_runs_strong_variant_and_returns_higher_result(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    results = iter(
        [
            _tesseract_data("unclear", 40),
            _tesseract_data("Invoice", 85),
        ]
    )
    calls = 0

    def image_to_data(*_args, **_kwargs):
        del _args, _kwargs
        nonlocal calls
        calls += 1
        return next(results)

    monkeypatch.setattr(ocr_module.pytesseract, "image_to_data", image_to_data)

    result = ocr_image(make_text_image(["Invoice 12345"]))

    assert calls == 2
    assert result.text == "Invoice"
    assert result.confidence == 0.85


def test_strong_pass_failure_returns_standard_result(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    calls = 0

    def image_to_data(*_args, **_kwargs):
        nonlocal calls
        calls += 1
        if calls == 1:
            return _tesseract_data("Invoice", 40)
        raise RuntimeError("Tesseract process timeout")

    monkeypatch.setattr(ocr_module.pytesseract, "image_to_data", image_to_data)

    result = ocr_image(make_text_image(["Invoice 12345"]))

    assert calls == 2
    assert result.text == "Invoice"
    assert result.confidence == 0.4


def test_first_pass_failure_still_raises(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    calls = 0

    def image_to_data(*_args, **_kwargs):
        nonlocal calls
        calls += 1
        raise RuntimeError("First-pass OCR failed")

    monkeypatch.setattr(ocr_module.pytesseract, "image_to_data", image_to_data)

    with pytest.raises(OCRError, match="First-pass OCR failed"):
        ocr_image(make_text_image(["Invoice 12345"]))

    assert calls == 1


def test_missing_tesseract_raises_unavailable_error(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def missing_tesseract(*_args, **_kwargs):
        del _args, _kwargs
        raise pytesseract.TesseractNotFoundError()

    monkeypatch.setattr(
        ocr_module.pytesseract, "image_to_data", missing_tesseract
    )

    with pytest.raises(
        OcrUnavailableError,
        match="Tesseract OCR is not installed or not found on PATH.",
    ):
        ocr_image(make_text_image(["Invoice"]))


def test_runtime_error_raises_ocr_error(monkeypatch: pytest.MonkeyPatch) -> None:
    def runtime_error(*_args, **_kwargs):
        del _args, _kwargs
        raise RuntimeError("OCR failed\nmore details")

    monkeypatch.setattr(ocr_module.pytesseract, "image_to_data", runtime_error)

    with pytest.raises(OCRError, match="OCR failed"):
        ocr_image(make_text_image(["Invoice"]))
