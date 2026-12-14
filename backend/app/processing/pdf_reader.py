from pathlib import Path

import pymupdf

from app.errors import CorruptedFileError, PasswordProtectedError, ProcessingError
from app.processing.models import FileType, NormalizedDocument, Page, PageSource

NO_TEXT_LAYER_WARNING = "no_text_layer"
MIN_TEXT_CHARS = 20


def read_pdf(path: Path, filename: str | None = None) -> NormalizedDocument:
    """Extract text from each page of a digital PDF."""
    pages: list[Page] = []
    document_warnings: list[str] = []
    pages_without_text = 0

    try:
        with pymupdf.open(path) as document:
            if document.needs_pass:
                raise PasswordProtectedError()

            page_count = document.page_count
            if page_count == 0:
                raise CorruptedFileError("The PDF contains no pages.")

            for index in range(page_count):
                page_number = index + 1
                try:
                    # Plain text extraction flattens tables; OCR for flagged pages is separate.
                    text = _extract_page_text(document, index)
                except ProcessingError:
                    raise
                except Exception as error:
                    pages_without_text += 1
                    pages.append(
                        Page(
                            page_number=page_number,
                            text="",
                            source=PageSource.text,
                            warnings=[NO_TEXT_LAYER_WARNING, "page_extraction_failed"],
                        )
                    )
                    document_warnings.append(
                        f"Page {page_number} could not be read: {_short_error(error)}"
                    )
                    continue

                page_warnings: list[str] = []
                if sum(not character.isspace() for character in text) < MIN_TEXT_CHARS:
                    pages_without_text += 1
                    page_warnings.append(NO_TEXT_LAYER_WARNING)
                pages.append(
                    Page(
                        page_number=page_number,
                        text=text,
                        source=PageSource.text,
                        warnings=page_warnings,
                    )
                )

            if all("page_extraction_failed" in page.warnings for page in pages):
                raise CorruptedFileError("Every page in the PDF failed to extract.")
    except ProcessingError:
        raise
    except Exception as error:
        raise CorruptedFileError(
            f"The PDF could not be read: {_short_error(error)}"
        ) from error

    if pages_without_text:
        document_warnings.append(
            f"{pages_without_text} of {len(pages)} pages have no text layer and may need OCR."
        )

    return NormalizedDocument(
        filename=filename or path.name,
        file_type=FileType.pdf,
        pages=pages,
        warnings=document_warnings,
    )


def pages_needing_ocr(document: NormalizedDocument) -> list[int]:
    """Return page numbers marked as needing OCR, in document order."""
    return [
        page.page_number
        for page in document.pages
        if NO_TEXT_LAYER_WARNING in page.warnings
    ]


def _extract_page_text(document: pymupdf.Document, index: int) -> str:
    page = document.load_page(index)
    return page.get_text("text", sort=True).strip()


def _short_error(error: Exception) -> str:
    messages = str(error).strip().splitlines()
    message = messages[0] if messages else type(error).__name__
    return message[:200]
