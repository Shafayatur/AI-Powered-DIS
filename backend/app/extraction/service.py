"""High-level invoice extraction service."""

from typing import Callable

from app.extraction.extractor import ExtractionRun, extract_raw
from app.extraction.factory import get_provider
from app.extraction.llm import LLMProvider
from app.extraction.normalize import normalize_extraction
from app.extraction.schema import InvoiceExtraction
from app.processing.models import NormalizedDocument


def extract_invoice(
    document: NormalizedDocument,
    provider: LLMProvider | None = None,
    *,
    max_chars: int | None = None,
    progress: Callable[[int, int], None] | None = None,
    ambiguous_date_order: str | None = None,
) -> tuple[InvoiceExtraction, ExtractionRun]:
    """Extract and normalize invoice fields from a document."""
    resolved_provider = provider if provider is not None else get_provider()
    run = extract_raw(
        document,
        resolved_provider,
        max_chars=max_chars,
        progress=progress,
    )
    invoice = normalize_extraction(
        run,
        document,
        ambiguous_date_order=ambiguous_date_order,
    )
    return invoice, run
