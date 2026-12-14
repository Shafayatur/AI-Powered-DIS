from dataclasses import dataclass

import pytesseract
from PIL import Image, ImageFilter, ImageOps, ImageStat

from app.errors import OCRError

LOW_CONFIDENCE_THRESHOLD = 0.60


class OcrUnavailableError(OCRError):
    def __init__(self) -> None:
        super().__init__("Tesseract OCR is not installed or not found on PATH.")


@dataclass(frozen=True)
class OcrResult:
    text: str
    confidence: float | None
    word_count: int


def ocr_image(
    image: Image.Image,
    language: str = "eng",
    timeout_seconds: int = 60,
) -> OcrResult:
    """Extract text and confidence from an image with adaptive preprocessing."""
    normalized = _normalize_image(image)
    standard = _standard_variant(normalized)
    standard_result = _run_ocr(standard, language, timeout_seconds)

    if (
        standard_result.confidence is None
        or standard_result.confidence < LOW_CONFIDENCE_THRESHOLD
    ):
        try:
            strong_result = _run_ocr(
                _strong_variant(standard), language, timeout_seconds
            )
        except OcrUnavailableError:
            raise
        except OCRError:
            return standard_result
        return max(
            (standard_result, strong_result),
            key=lambda result: (
                result.confidence if result.confidence is not None else -1
            ),
        )

    return standard_result


def _normalize_image(image: Image.Image) -> Image.Image:
    oriented = ImageOps.exif_transpose(image)
    has_transparency = oriented.mode in ("RGBA", "LA") or (
        oriented.mode == "P" and "transparency" in oriented.info
    )
    if has_transparency:
        foreground = oriented.convert("RGBA")
        background = Image.new("RGBA", foreground.size, (255, 255, 255, 255))
        normalized = Image.alpha_composite(background, foreground).convert("RGB")
    else:
        normalized = oriented.convert("RGB")
    return normalized.convert("L")


def _standard_variant(image: Image.Image) -> Image.Image:
    standard = ImageOps.autocontrast(image, cutoff=1)
    width, height = standard.size
    longest_side = max(width, height)

    if longest_side < 1500:
        return standard.resize(
            (width * 2, height * 2),
            resample=Image.Resampling.LANCZOS,
        )
    if longest_side > 3500:
        scale = 3500 / longest_side
        return standard.resize(
            (max(1, round(width * scale)), max(1, round(height * scale))),
            resample=Image.Resampling.LANCZOS,
        )
    return standard


def _strong_variant(image: Image.Image) -> Image.Image:
    filtered = image.filter(ImageFilter.MedianFilter(size=3))
    threshold = ImageStat.Stat(filtered).mean[0]
    return filtered.point(lambda pixel: 255 if pixel > threshold else 0)


def _run_ocr(
    image: Image.Image,
    language: str,
    timeout_seconds: int,
) -> OcrResult:
    try:
        data = pytesseract.image_to_data(
            image,
            lang=language,
            output_type=pytesseract.Output.DICT,
            timeout=timeout_seconds,
        )
    except pytesseract.TesseractNotFoundError as error:
        raise OcrUnavailableError() from error
    except OCRError:
        raise
    except RuntimeError as error:
        raise OCRError(_short_error(error)) from error

    return _result_from_data(data)


def _result_from_data(data: dict[str, list[object]]) -> OcrResult:
    lines: dict[tuple[int, int, int], list[str]] = {}
    confidences: list[float] = []
    word_count = 0

    for index, value in enumerate(data["text"]):
        word = str(value).strip()
        if not word:
            continue

        key = (
            int(data["block_num"][index]),
            int(data["par_num"][index]),
            int(data["line_num"][index]),
        )
        lines.setdefault(key, []).append(word)
        word_count += 1

        try:
            confidence = float(data["conf"][index])
        except (TypeError, ValueError):
            continue
        if confidence >= 0:
            confidences.append(confidence)

    blocks: dict[int, list[str]] = {}
    for key, words in lines.items():
        block_number = key[0]
        blocks.setdefault(block_number, []).append(" ".join(words))
    text = "\n\n".join("\n".join(block_lines) for block_lines in blocks.values())

    confidence = None
    if confidences:
        mean_confidence = sum(confidences) / len(confidences) / 100
        confidence = max(0.0, min(1.0, mean_confidence))

    return OcrResult(text=text, confidence=confidence, word_count=word_count)


def _short_error(error: Exception) -> str:
    messages = str(error).strip().splitlines()
    message = messages[0] if messages else type(error).__name__
    return message[:200]
