from pydantic import BaseModel

import pytest

from app.extraction.cache import CachedProvider
from app.extraction.extractor import ExtractionError, extract_raw, render_document_chunks
from app.extraction.fakes import FakeProvider
from app.extraction.llm import LLMRateLimitedError, LLMResponse
from app.extraction.prompts import SYSTEM_PROMPT
from app.extraction.schema import LlmInvoiceExtraction
from app.processing.models import FileType, NormalizedDocument, Page, PageSource


def document(pages: list[tuple[str, str, float | None]]) -> NormalizedDocument:
    return NormalizedDocument(
        filename="invoice.pdf",
        file_type=FileType.pdf,
        pages=[
            Page(
                page_number=index,
                text=text,
                source=PageSource(source),
                ocr_confidence=confidence,
            )
            for index, (text, source, confidence) in enumerate(pages, start=1)
        ],
    )


def test_chunks_are_packed_and_ocr_pages_have_markers() -> None:
    doc = document(
        [
            ("First page", "text", None),
            ("Second page", "ocr", 0.52),
            ("", "text", None),
        ]
    )
    chunks = render_document_chunks(doc, 120)

    assert len(chunks) == 1
    assert "--- Page 1 ---" in chunks[0]
    assert "confidence 0.52" in chunks[0]
    assert "recognition errors" in chunks[0]
    assert "--- Page 3 ---" not in chunks[0]


def test_oversized_page_is_split_on_lines() -> None:
    doc = document(
        [("\n".join(f"line-{number}" for number in range(20)), "text", None)]
    )
    chunks = render_document_chunks(doc, 35)

    assert len(chunks) > 1
    assert all(len(chunk) <= 35 for chunk in chunks)
    assert all("(continued)" in chunk for chunk in chunks[1:])


def test_normal_document_extracts_one_call() -> None:
    provider = FakeProvider(
        [
            LLMResponse(
                '{"invoice_number":{"value":"A-1001","certainty":"high","evidence":"#A-1001"},'
                '"total":{"value":"1250.00","certainty":"high","evidence":"1250.00"}}',
                "gemini-test",
                20,
                8,
            )
        ]
    )
    run = extract_raw(document([("INVOICE #A-1001 Total 1250.00", "text", None)]), provider)

    assert len(provider.calls) == 1
    assert run.extraction.invoice_number.value == "A-1001"
    assert run.extraction.total.value == "1250.00"
    assert run.model == "gemini-test"
    assert run.input_tokens == 20
    assert run.output_tokens == 8
    assert run.prompt_version == "extract-v1"


def test_markdown_code_fence_parses() -> None:
    provider = FakeProvider(
        [
            LLMResponse(
                '```json\n{"invoice_number":{"value":"A-1","certainty":"high"}}\n```',
                "gemini-test",
                None,
                None,
            )
        ]
    )
    run = extract_raw(document([("A-1", "text", None)]), provider)
    assert run.extraction.invoice_number.value == "A-1"


def test_empty_document_makes_no_call() -> None:
    provider = FakeProvider([])
    run = extract_raw(document([("", "text", None)]), provider)

    assert run.chunks == 0
    assert run.llm_calls == 0
    assert run.warnings == ["The document has no text to extract from."]


def test_malformed_reply_triggers_one_repair_call() -> None:
    provider = FakeProvider(
        [
            LLMResponse("not json", "gemini-test", 1, 1),
            LLMResponse(
                '{"invoice_number":{"value":"R-2","certainty":"high"}}',
                "gemini-test",
                2,
                2,
            ),
        ]
    )
    run = extract_raw(document([("R-2", "text", None)]), provider)

    assert run.llm_calls == 2
    assert run.extraction.invoice_number.value == "R-2"
    repair_prompt = provider.calls[1]["user_prompt"]
    assert "Your previous reply was not valid" in repair_prompt


def test_two_malformed_replies_raise_extraction_error() -> None:
    provider = FakeProvider(
        [
            LLMResponse("not json", "gemini-test", None, None),
            LLMResponse("still not json", "gemini-test", None, None),
        ]
    )

    with pytest.raises(ExtractionError) as error:
        extract_raw(document([("bad", "text", None)]), provider)

    assert "part 1 of 1" in error.value.message
    assert len(provider.calls) == 2


def test_llm_rate_limit_propagates() -> None:
    provider = FakeProvider([LLMRateLimitedError()])
    with pytest.raises(LLMRateLimitedError):
        extract_raw(document([("invoice", "text", None)]), provider)


def test_progress_per_chunk_and_raising_callback_is_ignored() -> None:
    provider = FakeProvider(
        [
            LLMResponse(
                '{"invoice_number":{"value":"1","certainty":"high"}}',
                "gemini-test",
                None,
                None,
            ),
            LLMResponse(
                '{"invoice_number":{"value":"2","certainty":"high"}}',
                "gemini-test",
                None,
                None,
            ),
        ]
    )
    progress_values: list[tuple[int, int]] = []
    run = extract_raw(
        document([("first", "text", None), ("second", "text", None)]),
        provider,
        max_chars=30,
        progress=lambda current, total: progress_values.append((current, total)),
    )
    assert run.chunks >= 1
    assert progress_values == [(index, run.chunks) for index in range(1, run.chunks + 1)]

    extract_raw(
        document([("invoice", "text", None)]),
        FakeProvider(
            [LLMResponse(
                '{"invoice_number":{"value":"1","certainty":"high"}}',
                "gemini-test",
                None,
                None,
            )]
        ),
        progress=lambda _current, _total: (_ for _ in ()).throw(RuntimeError()),
    )


def test_multi_chunk_merge() -> None:
    provider = FakeProvider(
        [
            LLMResponse(
                '{"invoice_number":{"value":"A-1","certainty":"high"},'
                '"total":{"value":"100","certainty":"high"},'
                '"line_items":[{"description":"first","amount":"100"}]}',
                "gemini-test",
                None,
                None,
            ),
            LLMResponse(
                '{"invoice_number":{"value":"A-2","certainty":"medium"},'
                '"total":{"value":"150","certainty":"high"},'
                '"line_items":[{"description":"second","amount":"150"}]}',
                "gemini-test",
                None,
                None,
            ),
        ]
    )
    run = extract_raw(
        document([("AAAA", "text", None), ("BBBB", "text", None)]),
        provider,
        max_chars=30,
    )

    assert run.extraction.invoice_number.value == "A-1"
    assert run.extraction.total.value == "150"
    assert [item.description for item in run.extraction.line_items] == [
        "first",
        "second",
    ]
    assert any("invoice_number" in warning for warning in run.warnings)


def test_cache_interplay_discards_malformed_answer(tmp_path) -> None:
    inner = FakeProvider(
        [
            LLMResponse("not json", "gemini-test", 1, 1),
            LLMResponse(
                '{"invoice_number":{"value":"repair","certainty":"high"}}',
                "gemini-test",
                2,
                2,
            ),
            LLMResponse(
                '{"invoice_number":{"value":"third","certainty":"high"}}',
                "gemini-test",
                3,
                3,
            ),
        ]
    )
    provider = CachedProvider(inner, tmp_path)

    first = extract_raw(document([("invoice", "text", None)]), provider)
    provider.discard(
        system_prompt=SYSTEM_PROMPT,
        user_prompt=provider.inner.calls[0]["user_prompt"],
        response_model=LlmInvoiceExtraction,
    )
    second = extract_raw(document([("invoice", "text", None)]), provider)

    assert first.extraction.invoice_number.value == "repair"
    assert second.extraction.invoice_number.value == "third"


def test_document_text_never_appears_in_system_prompt() -> None:
    secret = "UNIQUE-DOCUMENT-TEXT"
    provider = FakeProvider(
        [
            LLMResponse(
                '{"invoice_number":{"value":"1","certainty":"high"}}',
                "gemini-test",
                None,
                None,
            )
        ]
    )
    extract_raw(document([(secret, "text", None)]), provider)

    assert secret not in SYSTEM_PROMPT
    assert secret in provider.calls[0]["user_prompt"]
    assert "<document>" in provider.calls[0]["user_prompt"]
