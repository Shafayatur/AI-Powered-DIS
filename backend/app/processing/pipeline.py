from pathlib import Path
from typing import Callable

from app.errors import ProcessingError, UnsupportedFileTypeError
from app.processing.image_reader import read_image
from app.processing.models import FileType, NormalizedDocument
from app.processing.pdf_ocr import apply_ocr_to_flagged_pages
from app.processing.pdf_reader import pages_needing_ocr, read_pdf
from app.processing.spreadsheet_reader import read_csv, read_xls, read_xlsx
from app.processing.upload import StoredFile

ProgressCallback = Callable[[str, int, int], None]


def process_file(
    path: Path,
    file_type: FileType,
    filename: str | None = None,
    language: str = "eng",
    progress: ProgressCallback | None = None,
) -> NormalizedDocument:
    """Dispatch a stored path to the appropriate document reader."""
    try:
        _report_progress(progress, "reading", 0, 1)

        if file_type == FileType.pdf:
            document = read_pdf(path, filename=filename)
            _report_progress(progress, "reading", 1, 1)
            if pages_needing_ocr(document):
                document = apply_ocr_to_flagged_pages(
                    path,
                    document,
                    language=language,
                    progress=lambda current, total: _report_progress(
                        progress, "ocr", current, total
                    ),
                )
        elif file_type == FileType.image:
            document = read_image(path, filename=filename, language=language)
            _report_progress(progress, "reading", 1, 1)
        elif file_type == FileType.xlsx:
            document = read_xlsx(path, filename=filename)
            _report_progress(progress, "reading", 1, 1)
        elif file_type == FileType.xls:
            document = read_xls(path, filename=filename)
            _report_progress(progress, "reading", 1, 1)
        elif file_type == FileType.csv:
            document = read_csv(path, filename=filename)
            _report_progress(progress, "reading", 1, 1)
        else:
            raise UnsupportedFileTypeError("This file type is not supported.")

        if document.is_empty:
            return document.model_copy(
                update={
                    "warnings": [
                        *document.warnings,
                        "No readable content was found in this file.",
                    ]
                }
            )
        return document
    except ProcessingError:
        raise
    except Exception as error:
        message = str(error).strip().splitlines()
        short_message = message[0] if message else type(error).__name__
        raise ProcessingError(
            "PROCESSING_FAILED",
            f"Unexpected error while processing the file: {short_message[:200]}",
        ) from error


def process_stored_file(
    stored: StoredFile,
    language: str = "eng",
    progress: ProgressCallback | None = None,
) -> NormalizedDocument:
    """Process an upload using its stored path, type, and display filename."""
    return process_file(
        stored.stored_path,
        stored.file_type,
        filename=stored.original_filename,
        language=language,
        progress=progress,
    )


def _report_progress(
    progress: ProgressCallback | None,
    stage: str,
    current: int,
    total: int,
) -> None:
    if progress is None:
        return
    try:
        progress(stage, current, total)
    except Exception:
        pass
