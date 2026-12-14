from pathlib import Path

from PIL import Image, ImageSequence

from app.errors import CorruptedFileError, OCRError
from app.processing.models import FileType, NormalizedDocument, Page, PageSource
from app.processing.ocr import (
    LOW_CONFIDENCE_THRESHOLD,
    OcrUnavailableError,
    ocr_image,
)

_IMAGE_READ_ERRORS = (
    Image.UnidentifiedImageError,
    OSError,
    SyntaxError,
    Image.DecompressionBombError,
)


def read_image(
    path: Path,
    filename: str | None = None,
    language: str = "eng",
) -> NormalizedDocument:
    """OCR each frame of an image and return a normalized document."""
    pages: list[Page] = []
    warnings: list[str] = []
    failed_pages = 0
    pages_to_review = 0

    try:
        with Image.open(path) as image:
            for index, frame in enumerate(ImageSequence.Iterator(image)):
                page_number = index + 1
                try:
                    frame_image = frame.copy()
                    frame_image.load()
                except _IMAGE_READ_ERRORS as error:
                    raise CorruptedFileError(
                        f"The image could not be read: {_short_error(error)}"
                    ) from error

                try:
                    result = ocr_image(frame_image, language=language)
                except OcrUnavailableError:
                    raise
                except OCRError as error:
                    failed_pages += 1
                    pages.append(
                        Page(
                            page_number=page_number,
                            text="",
                            source=PageSource.ocr,
                            ocr_confidence=None,
                            warnings=["ocr_failed"],
                        )
                    )
                    warnings.append(
                        f"Page {page_number} could not be read: {_short_error(error)}"
                    )
                    continue

                page_warnings: list[str] = []
                no_text = not result.text.strip()
                low_confidence = (
                    result.confidence is not None
                    and result.confidence < LOW_CONFIDENCE_THRESHOLD
                )
                if no_text:
                    page_warnings.append("no_text_detected")
                if low_confidence:
                    page_warnings.append("low_ocr_confidence")
                if no_text or low_confidence:
                    pages_to_review += 1

                pages.append(
                    Page(
                        page_number=page_number,
                        text=result.text,
                        source=PageSource.ocr,
                        ocr_confidence=result.confidence,
                        warnings=page_warnings,
                    )
                )
    except _IMAGE_READ_ERRORS as error:
        raise CorruptedFileError(
            f"The image could not be read: {_short_error(error)}"
        ) from error

    if pages and failed_pages == len(pages):
        raise OCRError("Text could not be extracted from the image.")
    if pages_to_review:
        warnings.append(
            f"{pages_to_review} of {len(pages)} pages have low OCR confidence or no text and should be reviewed."
        )

    return NormalizedDocument(
        filename=filename or path.name,
        file_type=FileType.image,
        pages=pages,
        warnings=warnings,
    )


def _short_error(error: Exception) -> str:
    messages = str(error).strip().splitlines()
    message = messages[0] if messages else type(error).__name__
    return message[:200]
