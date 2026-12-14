import math
from pathlib import Path
from typing import Callable

import pymupdf
from PIL import Image

from app.errors import CorruptedFileError, ProcessingError
from app.processing.models import NormalizedDocument, Page, PageSource
from app.processing.ocr import (
    LOW_CONFIDENCE_THRESHOLD,
    OcrUnavailableError,
    ocr_image,
)
from app.processing.pdf_reader import pages_needing_ocr

_REVIEW_WARNINGS = {
    "low_ocr_confidence",
    "no_text_detected",
    "ocr_no_improvement",
    "ocr_failed",
}


def apply_ocr_to_flagged_pages(
    path: Path,
    document: NormalizedDocument,
    language: str = "eng",
    dpi: int = 200,
    max_pixels: int = 20_000_000,
    *,
    progress: Callable[[int, int], None] | None = None,
) -> NormalizedDocument:
    """Apply OCR to PDF pages marked as lacking a usable text layer."""
    flagged_pages = pages_needing_ocr(document)
    if not flagged_pages:
        return document

    final_pages: list[Page] = []
    failure_warnings: list[str] = []
    replaced_pages = 0
    flagged = set(flagged_pages)
    handled_flagged_pages = 0

    try:
        with pymupdf.open(path) as pdf:
            # OCR runs sequentially; parallelism can be considered after measurement.
            for original_page in document.pages:
                page_number = original_page.page_number
                if page_number not in flagged:
                    final_pages.append(_copy_page(original_page))
                    continue

                pdf_page = None
                pixmap = None
                image = None
                result = None
                page_error: Exception | None = None
                try:
                    pdf_page = pdf.load_page(page_number - 1)
                    zoom = dpi / 72
                    rect = pdf_page.rect
                    pixel_count = rect.width * zoom * rect.height * zoom
                    if pixel_count > max_pixels:
                        zoom *= math.sqrt(max_pixels / pixel_count)

                    pixmap = pdf_page.get_pixmap(
                        matrix=pymupdf.Matrix(zoom, zoom),
                        colorspace=pymupdf.csGRAY,
                        alpha=False,
                    )
                    image = Image.frombytes(
                        "L",
                        (pixmap.width, pixmap.height),
                        pixmap.samples,
                    )
                    result = ocr_image(image, language=language)
                except OcrUnavailableError:
                    raise
                except Exception as error:
                    page_error = error
                finally:
                    del pdf_page, pixmap, image

                if page_error is not None:
                    final_pages.append(_copy_page_with_warning(original_page, "ocr_failed"))
                    failure_warnings.append(
                        f"Page {page_number} OCR failed: {_short_error(page_error)}"
                    )
                    handled_flagged_pages += 1
                    _report_progress(
                        progress, handled_flagged_pages, len(flagged_pages)
                    )
                    continue

                assert result is not None
                if _non_whitespace_count(result.text) > _non_whitespace_count(
                    original_page.text
                ):
                    page_warnings: list[str] = []
                    if not result.text.strip():
                        page_warnings.append("no_text_detected")
                    if (
                        result.confidence is not None
                        and result.confidence < LOW_CONFIDENCE_THRESHOLD
                    ):
                        page_warnings.append("low_ocr_confidence")
                    final_pages.append(
                        Page(
                            page_number=page_number,
                            text=result.text,
                            source=PageSource.ocr,
                            ocr_confidence=result.confidence,
                            warnings=page_warnings,
                        )
                    )
                    replaced_pages += 1
                else:
                    final_pages.append(
                        _copy_page_with_warning(original_page, "ocr_no_improvement")
                    )
                handled_flagged_pages += 1
                _report_progress(progress, handled_flagged_pages, len(flagged_pages))
    except ProcessingError:
        raise
    except Exception as error:
        raise CorruptedFileError(
            f"The PDF could not be reopened for OCR: {_short_error(error)}"
        ) from error

    warnings = [
        warning
        for warning in document.warnings
        if "no text layer" not in warning
    ]
    warnings.append(
        f"OCR applied to {replaced_pages} of {len(flagged_pages)} pages without a text layer."
    )
    warnings.extend(failure_warnings)

    pages_to_review = sum(
        any(warning in _REVIEW_WARNINGS for warning in page.warnings)
        for page in final_pages
    )
    if pages_to_review:
        warnings.append(
            f"{pages_to_review} of {len(final_pages)} pages have low OCR confidence or no text and should be reviewed."
        )

    return NormalizedDocument(
        filename=document.filename,
        file_type=document.file_type,
        pages=final_pages,
        tables=document.tables,
        warnings=warnings,
    )


def _copy_page(page: Page) -> Page:
    return Page(
        page_number=page.page_number,
        text=page.text,
        source=page.source,
        ocr_confidence=page.ocr_confidence,
        warnings=list(page.warnings),
    )


def _copy_page_with_warning(page: Page, warning: str) -> Page:
    copied = _copy_page(page)
    if warning not in copied.warnings:
        copied.warnings.append(warning)
    return copied


def _non_whitespace_count(text: str) -> int:
    return sum(not character.isspace() for character in text)


def _short_error(error: Exception) -> str:
    messages = str(error).strip().splitlines()
    message = messages[0] if messages else type(error).__name__
    return message[:200]


def _report_progress(
    progress: Callable[[int, int], None] | None,
    current: int,
    total: int,
) -> None:
    if progress is None:
        return
    try:
        progress(current, total)
    except Exception:
        pass
