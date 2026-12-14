from datetime import date
from decimal import Decimal

import pytest

from app.extraction.extractor import ExtractionRun
from app.extraction.normalize import (
    is_grounded,
    normalize_currency,
    normalize_extraction,
    parse_amount,
    parse_date_text,
)
from app.extraction.schema import (
    FIELD_NAMES,
    InvoiceExtraction,
    LlmField,
    LlmInvoiceExtraction,
    LlmLineItem,
)
from app.processing.models import FileType, NormalizedDocument, Page, PageSource


@pytest.mark.parametrize(
    ("raw", "expected", "issues"),
    [
        ("1,250.00", Decimal("1250.00"), []),
        ("1.250,00", Decimal("1250.00"), []),
        ("1 250,50", Decimal("1250.50"), []),
        ("$1,250.00", Decimal("1250.00"), []),
        ("Tk. 12,500.00", Decimal("12500.00"), []),
        ("Rs. 1,250", Decimal("1250"), ["ambiguous_number_format"]),
        ("Tk.1,250.50", Decimal("1250.50"), []),
        ("USD 1,250.00", Decimal("1250.00"), []),
        ("৳ 12,500.00", Decimal("12500.00"), []),
        ("(1,250.00)", Decimal("-1250.00"), []),
        ("$-45.50", Decimal("-45.50"), []),
        ("USD -45.50", Decimal("-45.50"), []),
        ("-$1,250.00", Decimal("-1250.00"), []),
        ("$(1,250.00)", Decimal("-1250.00"), []),
        ("1,250.00-", Decimal("-1250.00"), []),
        ("-45.5", Decimal("-45.5"), []),
        ("0.500", Decimal("0.500"), []),
        ("0,500", Decimal("0.500"), []),
        ("1250", Decimal("1250"), []),
        ("12,5", Decimal("12.5"), []),
        ("1,25,000.00", Decimal("125000.00"), []),
        ("1,250", Decimal("1250"), ["ambiguous_number_format"]),
        ("1.250", Decimal("1250"), ["ambiguous_number_format"]),
        ("1.500", Decimal("1500"), ["ambiguous_number_format"]),
        ("abc", None, ["unparseable_amount"]),
        ("", None, []),
    ],
)
def test_parse_amount_table(raw, expected, issues) -> None:
    value, actual_issues = parse_amount(raw)
    assert value == expected
    assert actual_issues == issues
    assert value is None or isinstance(value, Decimal)


@pytest.mark.parametrize(
    ("raw", "order", "expected", "issues"),
    [
        ("2026-12-14", None, date(2026, 12, 14), []),
        ("2026/12/14", None, date(2026, 12, 14), []),
        ("14 Dec 2026", None, date(2026, 12, 14), []),
        ("14 December 2026", None, date(2026, 12, 14), []),
        ("December 14, 2026", None, date(2026, 12, 14), []),
        ("Dec 14, 2026", None, date(2026, 12, 14), []),
        ("14-Dec-2026", None, date(2026, 12, 14), []),
        ("2026-12-14T10:00:00", None, date(2026, 12, 14), []),
        ("2026-12-14T10:00:00Z", None, date(2026, 12, 14), []),
        ("2026-12-14T10:00:00+06:00", None, date(2026, 12, 14), []),
        ("2026-12-14 10:00", None, date(2026, 12, 14), []),
        ("14th December 2026", None, date(2026, 12, 14), []),
        ("December 14th, 2026", None, date(2026, 12, 14), []),
        ("1st Jan 2026", None, date(2026, 1, 1), []),
        ("14.12.2026", None, date(2026, 12, 14), []),
        ("13/12/2026", None, date(2026, 12, 13), []),
        ("12/13/2026", None, date(2026, 12, 13), []),
        ("05/06/2026", None, None, ["ambiguous_date"]),
        ("05/06/2026", "dmy", date(2026, 6, 5), ["assumed_day_first"]),
        ("05/06/2026", "mdy", date(2026, 5, 6), ["assumed_month_first"]),
        ("14/12/26", None, date(2026, 12, 14), ["two_digit_year"]),
        ("31/02/2026", None, None, ["invalid_date"]),
        ("Q4 2026", None, None, ["unparseable_date"]),
    ],
)
def test_parse_date_table(raw, order, expected, issues) -> None:
    value, actual_issues = parse_date_text(raw, order)
    assert value == expected
    assert actual_issues == issues


@pytest.mark.parametrize(
    ("raw", "expected", "issues"),
    [
        ("USD", "USD", []),
        ("usd", "USD", []),
        ("€", "EUR", []),
        ("£", "GBP", []),
        ("৳", "BDT", []),
        ("Tk.", "BDT", []),
        ("$", "USD", ["assumed_usd_from_dollar_sign"]),
        ("xyz", "XYZ", ["unrecognized_currency"]),
        ("PKR", "PKR", []),
        (None, None, []),
    ],
)
def test_normalize_currency(raw, expected, issues) -> None:
    value, actual_issues = normalize_currency(raw)
    assert value == expected
    assert actual_issues == issues


def test_is_grounded_cases() -> None:
    assert is_grounded("A-1001", "A-1001", "Invoice A-1001") == (True, [])
    assert is_grounded(" A - 1001 ", "A-1001", "Invoice A-1001") == (True, [])
    assert is_grounded("A", None, "A") == (False, ["missing_evidence"])
    assert is_grounded("A", "A", "Document") == (False, ["evidence_not_in_document"])
    assert is_grounded("A", "B", "A B") == (False, ["value_not_in_evidence"])
    assert is_grounded(None, "A", "A") == (None, [])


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


def test_normalize_realistic_extraction() -> None:
    raw = LlmInvoiceExtraction(
        invoice_number=LlmField(
            value="A-1001",
            certainty="high",
            evidence="INVOICE #A-1001",
        ),
        invoice_date=LlmField(
            value="2026-12-14",
            certainty="high",
            evidence="2026-12-14",
        ),
        total=LlmField(
            value="1,250.00",
            certainty="high",
            evidence="Total: 1,250.00 USD",
        ),
        currency=LlmField(
            value="USD",
            certainty="high",
            evidence="USD",
        ),
    )
    run = ExtractionRun(
        extraction=raw,
        model="gemini-test",
        prompt_version="extract-v1",
        chunks=1,
        llm_calls=1,
        input_tokens=10,
        output_tokens=5,
        warnings=[],
    )
    document = make_document(
        "INVOICE #A-1001\nDate: 2026-12-14\nTotal: 1,250.00 USD"
    )

    invoice = normalize_extraction(run, document)

    assert invoice.invoice_number == "A-1001"
    assert invoice.invoice_date == date(2026, 12, 14)
    assert invoice.total == Decimal("1250.00")
    assert invoice.currency == "USD"
    assert set(invoice.field_meta) == set(FIELD_NAMES)
    assert all(
        meta.grounded is True
        for field_name, meta in invoice.field_meta.items()
        if getattr(invoice, field_name) is not None
    )
    assert invoice.model_name == "gemini-test"
    assert invoice.prompt_version == "extract-v1"

    dumped = invoice.model_dump(mode="json")
    restored = InvoiceExtraction.model_validate(dumped)
    assert restored.total == Decimal("1250.00")
    assert dumped["invoice_date"] == "2026-12-14"


def test_normalize_ungrounded_unparseable_and_line_items() -> None:
    raw = LlmInvoiceExtraction(
        supplier_name=LlmField(
            value="Invented Supplier",
            certainty="low",
            evidence="not in the document",
        ),
        subtotal=LlmField(value="abc", certainty="low", evidence="abc"),
        line_items=[
            LlmLineItem(
                description="Service",
                quantity="2",
                unit_price="$10.00",
                amount="20.00",
            ),
            LlmLineItem(),
        ],
        notes="Check this manually",
    )
    run = ExtractionRun(
        extraction=raw,
        model="gemini-test",
        prompt_version="extract-v1",
        chunks=1,
        llm_calls=1,
        input_tokens=None,
        output_tokens=None,
        warnings=["existing warning"],
    )
    document = make_document("Invoice text has no supplier")

    invoice = normalize_extraction(run, document)

    assert invoice.supplier_name == "Invented Supplier"
    assert invoice.field_meta["supplier_name"].grounded is False
    assert invoice.subtotal is None
    assert invoice.field_meta["subtotal"].raw == "abc"
    assert any("subtotal could not be read" in warning for warning in invoice.warnings)
    assert len(invoice.line_items) == 1
    assert invoice.line_items[0].quantity == Decimal("2")
    assert invoice.line_items[0].unit_price == Decimal("10.00")
    assert invoice.line_items[0].amount == Decimal("20.00")
    assert invoice.line_items[0].raw["description"] == "Service"
    assert any("Line item 2" in warning for warning in invoice.warnings)
    assert "Model note: Check this manually" in invoice.warnings


def test_ambiguous_line_item_amount_is_reported() -> None:
    raw = LlmInvoiceExtraction(
        line_items=[
            LlmLineItem(
                description="Widget",
                quantity="1",
                unit_price="1.250",
                amount="1.250",
            )
        ]
    )
    run = ExtractionRun(
        extraction=raw,
        model="gemini-test",
        prompt_version="extract-v1",
        chunks=1,
        llm_calls=1,
        input_tokens=None,
        output_tokens=None,
        warnings=[],
    )

    invoice = normalize_extraction(run, make_document("Widget 1.250"))

    assert invoice.line_items[0].amount == Decimal("1250")
    assert any(
        "Line item 1: amount has an ambiguous number format ('1.250')"
        == warning
        for warning in invoice.warnings
    )
