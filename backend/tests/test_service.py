from app.extraction.factory import get_provider
from app.extraction.llm import LLMResponse
from app.extraction.fakes import FakeProvider
from app.extraction.service import extract_invoice
from app.processing.models import FileType, NormalizedDocument, Page, PageSource


def make_document(text: str) -> NormalizedDocument:
    return NormalizedDocument(
        filename="invoice.pdf",
        file_type=FileType.pdf,
        pages=[
            Page(
                page_number=1,
                text=text,
                source=PageSource.text,
            )
        ],
    )


def test_extract_invoice_end_to_end() -> None:
    provider = FakeProvider(
        [
            LLMResponse(
                '{"invoice_number":{"value":"A-1001","certainty":"high","evidence":"A-1001"},'
                '"total":{"value":"1,250.00","certainty":"high","evidence":"1,250.00"}}',
                "gemini-test",
                12,
                6,
            )
        ]
    )

    invoice, run = extract_invoice(
        make_document("INVOICE A-1001\nTotal: 1,250.00"),
        provider,
    )

    assert invoice.invoice_number == "A-1001"
    assert invoice.total is not None
    assert str(invoice.total) == "1250.00"
    assert run.llm_calls == 1


def test_extract_invoice_empty_document() -> None:
    provider = FakeProvider([])
    invoice, run = extract_invoice(make_document(""), provider)

    assert run.llm_calls == 0
    assert invoice.invoice_number is None
    assert invoice.total is None
    assert "The document has no text to extract from." in invoice.warnings
