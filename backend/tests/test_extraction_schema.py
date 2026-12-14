from datetime import date
from decimal import Decimal

import pytest
from pydantic import ValidationError

from app.extraction.schema import (
    FIELD_NAMES,
    InvoiceExtraction,
    LlmInvoiceExtraction,
)


def test_empty_llm_invoice_extraction_uses_defaults() -> None:
    extraction = LlmInvoiceExtraction.model_validate({})

    for field_name in FIELD_NAMES:
        field = getattr(extraction, field_name)
        assert field.value is None
        assert field.certainty is None
        assert field.evidence is None
    assert extraction.line_items == []
    assert extraction.notes is None


def test_partial_llm_invoice_extraction_ignores_unknown_fields() -> None:
    extraction = LlmInvoiceExtraction.model_validate(
        {
            "invoice_number": {
                "value": "A-1001",
                "certainty": "high",
                "evidence": "INVOICE #A-1001",
            },
            "unrecognized": "ignored",
        }
    )

    assert extraction.invoice_number.value == "A-1001"
    assert extraction.total.value is None
    assert "unrecognized" not in extraction.model_dump()


def test_llm_field_rejects_unknown_certainty() -> None:
    with pytest.raises(ValidationError):
        LlmInvoiceExtraction.model_validate(
            {"invoice_number": {"certainty": "certain"}}
        )


def test_invoice_extraction_round_trips_json_dates_and_decimals() -> None:
    extraction = InvoiceExtraction(
        invoice_date=date(2026, 12, 14),
        subtotal=Decimal("1250.00"),
        total=Decimal("1250.00"),
    )

    dumped = extraction.model_dump(mode="json")
    restored = InvoiceExtraction.model_validate(dumped)

    assert dumped["invoice_date"] == "2026-12-14"
    assert dumped["subtotal"] == "1250.00"
    assert restored.invoice_date == date(2026, 12, 14)
    assert restored.subtotal == Decimal("1250.00")


def test_field_names_contains_scalar_fields_in_order() -> None:
    assert FIELD_NAMES == (
        "invoice_number",
        "invoice_date",
        "supplier_name",
        "customer_name",
        "subtotal",
        "tax",
        "total",
        "currency",
    )
