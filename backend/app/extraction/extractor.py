"""Chunking and extraction orchestration for normalized documents."""

from dataclasses import dataclass
from typing import Callable

from pydantic import BaseModel, ValidationError

from app.config import get_settings
from app.errors import ProcessingError
from app.extraction.llm import (
    LLMError,
    LLMNotConfiguredError,
    LLMProvider,
    LLMRateLimitedError,
)
from app.extraction.prompts import (
    PROMPT_VERSION,
    SYSTEM_PROMPT,
    build_repair_prompt,
    build_user_prompt,
)
from app.extraction.schema import FIELD_NAMES, LlmInvoiceExtraction
from app.processing.models import NormalizedDocument, PageSource


class ExtractionError(ProcessingError):
    def __init__(
        self,
        message: str = "The model response could not be extracted.",
    ) -> None:
        super().__init__("EXTRACTION_FAILED", message)


@dataclass(frozen=True)
class ExtractionRun:
    extraction: LlmInvoiceExtraction
    model: str | None
    prompt_version: str
    chunks: int
    llm_calls: int
    input_tokens: int | None
    output_tokens: int | None
    warnings: list[str]


def _page_header(page) -> str:
    if page.source == PageSource.ocr:
        if page.ocr_confidence is None:
            return (
                f"--- Page {page.page_number} "
                "(OCR text; may contain recognition errors) ---"
            )
        return (
            f"--- Page {page.page_number} "
            f"(OCR text, confidence {page.ocr_confidence:g}; "
            "may contain recognition errors) ---"
        )
    return f"--- Page {page.page_number} ---"


def _split_text_lines(text: str, max_chars: int) -> list[str]:
    """Split text on line boundaries, splitting an individual long line if needed."""
    pieces: list[str] = []
    current = ""
    for line in text.splitlines():
        candidate = line if not current else f"{current}\n{line}"
        if len(candidate) <= max_chars:
            current = candidate
            continue
        if current:
            pieces.append(current)
            current = ""
        if len(line) <= max_chars:
            current = line
        else:
            for start in range(0, len(line), max_chars):
                pieces.append(line[start:start + max_chars])
    if current:
        pieces.append(current)
    return pieces or [""]


def render_document_chunks(
    document: NormalizedDocument,
    max_chars: int,
) -> list[str]:
    """Render and pack document pages into bounded text chunks."""
    if max_chars <= 0:
        max_chars = 1

    units: list[str] = []
    for page in document.pages:
        if not page.text.strip():
            continue

        header = _page_header(page)
        rendered = f"{header}\n{page.text}"
        if len(rendered) <= max_chars:
            units.append(rendered)
            continue

        text_capacity = max_chars - len(header) - 1
        continued_header = (
            f"{header[:-4]} (continued) ---"
            if header.endswith(" ---")
            else f"{header} (continued)"
        )
        text_capacity = max_chars - max(
            len(header),
            len(continued_header),
        ) - 1
        if text_capacity < 1:
            text_capacity = 1
        pieces = _split_text_lines(page.text, text_capacity)
        for index, piece in enumerate(pieces):
            continued_header = (
                f"{header[:-4]} (continued) ---"
                if header.endswith(" ---")
                else f"{header} (continued)"
            )
            unit_header = header if index == 0 else continued_header
            units.append(f"{unit_header}\n{piece}")

    chunks: list[str] = []
    current = ""
    for unit in units:
        candidate = unit if not current else f"{current}\n\n{unit}"
        if len(candidate) <= max_chars:
            current = candidate
        else:
            if current:
                chunks.append(current)
            current = unit
    if current:
        chunks.append(current)
    return chunks


def _parse_response(text: str) -> LlmInvoiceExtraction:
    cleaned = text.strip()
    if not cleaned:
        raise ValueError("The model reply was empty.")

    if cleaned.startswith("```"):
        lines = cleaned.splitlines()
        if lines and lines[0].lstrip().startswith("```"):
            lines = lines[1:]
        if lines and lines[-1].strip() == "```":
            lines = lines[:-1]
        cleaned = "\n".join(lines).strip()

    if not cleaned.startswith("{"):
        first = cleaned.find("{")
        last = cleaned.rfind("}")
        if 0 <= first <= last:
            cleaned = cleaned[first:last + 1]
    return LlmInvoiceExtraction.model_validate_json(cleaned)


def _validation_summary(error: Exception) -> str:
    if isinstance(error, ValidationError):
        items = [
            f"{'.'.join(str(part) for part in issue['loc'])}: {issue['msg']}"
            for issue in error.errors()
        ]
        summary = "; ".join(items[:3])
        return summary[:300]
    summary = str(error).splitlines()[0] if str(error) else type(error).__name__
    return summary[:300]


def _discard_bad_response(
    provider: LLMProvider,
    *,
    system_prompt: str,
    user_prompt: str,
) -> None:
    discard = getattr(provider, "discard", None)
    if callable(discard):
        try:
            discard(
                system_prompt=system_prompt,
                user_prompt=user_prompt,
                response_model=LlmInvoiceExtraction,
            )
        except Exception:
            pass


def _call_progress(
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


def _merge_results(
    results: list[LlmInvoiceExtraction],
) -> tuple[LlmInvoiceExtraction, list[str]]:
    if not results:
        return LlmInvoiceExtraction(), []

    certainty_rank = {"low": 1, "medium": 2, "high": 3}
    merged = LlmInvoiceExtraction()
    warnings: list[str] = []

    for field_name in FIELD_NAMES:
        candidates: list[tuple[int, object, str | None]] = []
        non_null_values: list[str] = []
        for index, result in enumerate(results):
            field = getattr(result, field_name)
            if field.value is not None:
                rank = certainty_rank.get(field.certainty, 0)
                candidates.append((rank, index, field.value))
                non_null_values.append(field.value)

        if candidates:
            if field_name in {"subtotal", "tax", "total"}:
                selected = max(
                    candidates,
                    key=lambda candidate: (candidate[0], candidate[1]),
                )
            else:
                selected = max(
                    candidates,
                    key=lambda candidate: (
                        candidate[0],
                        -candidate[1],
                    ),
                )
            getattr(merged, field_name).value = selected[2]

            source_field = getattr(results[selected[1]], field_name)
            if source_field is not None:
                getattr(merged, field_name).certainty = source_field.certainty
                getattr(merged, field_name).evidence = source_field.evidence

        if len(set(non_null_values)) > 1:
            warnings.append(
                f"Different values for {field_name} were found in "
                "different parts of the document."
            )

    merged.line_items = [
        item
        for result in results
        for item in result.line_items
    ]
    notes = [
        result.notes.strip()
        for result in results
        if result.notes and result.notes.strip()
    ]
    merged.notes = "; ".join(notes) if notes else None
    return merged, warnings


def extract_raw(
    document: NormalizedDocument,
    provider: LLMProvider,
    *,
    max_chars: int | None = None,
    progress: Callable[[int, int], None] | None = None,
) -> ExtractionRun:
    """Extract raw structured invoice fields from a normalized document."""
    resolved_max_chars = (
        get_settings().llm_chunk_chars
        if max_chars is None
        else max_chars
    )
    chunks = render_document_chunks(document, resolved_max_chars)
    if not chunks:
        return ExtractionRun(
            extraction=LlmInvoiceExtraction(),
            model=None,
            prompt_version=PROMPT_VERSION,
            chunks=0,
            llm_calls=0,
            input_tokens=None,
            output_tokens=None,
            warnings=["The document has no text to extract from."],
        )

    results: list[LlmInvoiceExtraction] = []
    llm_calls = 0
    input_tokens: int | None = None
    output_tokens: int | None = None
    last_model: str | None = None
    total_chunks = len(chunks)

    for index, chunk in enumerate(chunks, start=1):
        user_prompt = build_user_prompt(chunk, index, total_chunks)
        response = provider.generate_json(
            system_prompt=SYSTEM_PROMPT,
            user_prompt=user_prompt,
            response_model=LlmInvoiceExtraction,
        )
        llm_calls += 1
        last_model = response.model
        if response.input_tokens is not None:
            input_tokens = (
                response.input_tokens
                if input_tokens is None
                else input_tokens + response.input_tokens
            )
        if response.output_tokens is not None:
            output_tokens = (
                response.output_tokens
                if output_tokens is None
                else output_tokens + response.output_tokens
            )

        try:
            extraction = _parse_response(response.text)
        except Exception as error:
            error_summary = _validation_summary(error)
            _discard_bad_response(
                provider,
                system_prompt=SYSTEM_PROMPT,
                user_prompt=user_prompt,
            )
            repair_prompt = build_repair_prompt(user_prompt, error_summary)
            try:
                repair_response = provider.generate_json(
                    system_prompt=SYSTEM_PROMPT,
                    user_prompt=repair_prompt,
                    response_model=LlmInvoiceExtraction,
                )
                llm_calls += 1
                last_model = repair_response.model
                if repair_response.input_tokens is not None:
                    input_tokens = (
                        repair_response.input_tokens
                        if input_tokens is None
                        else input_tokens + repair_response.input_tokens
                    )
                if repair_response.output_tokens is not None:
                    output_tokens = (
                        repair_response.output_tokens
                        if output_tokens is None
                        else output_tokens + repair_response.output_tokens
                    )
                extraction = _parse_response(repair_response.text)
            except (LLMError, LLMRateLimitedError, LLMNotConfiguredError):
                raise
            except Exception as repair_error:
                repair_summary = _validation_summary(repair_error)
                _discard_bad_response(
                    provider,
                    system_prompt=SYSTEM_PROMPT,
                    user_prompt=repair_prompt,
                )
                _call_progress(progress, index, total_chunks)
                raise ExtractionError(
                    "The model returned a response that could not be read "
                    f"as valid invoice data (part {index} of {total_chunks})."
                ) from None

        results.append(extraction)
        _call_progress(progress, index, total_chunks)

    if total_chunks > 1:
        merged, warnings = _merge_results(results)
    else:
        merged = results[0]
        warnings = []

    return ExtractionRun(
        extraction=merged,
        model=last_model,
        prompt_version=PROMPT_VERSION,
        chunks=total_chunks,
        llm_calls=llm_calls,
        input_tokens=input_tokens,
        output_tokens=output_tokens,
        warnings=warnings,
    )
