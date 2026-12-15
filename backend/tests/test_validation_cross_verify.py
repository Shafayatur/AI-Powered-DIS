from datetime import date
from decimal import Decimal

from app.extraction.schema import InvoiceExtraction, LineItem
from app.validation.cross_verify import cross_verify


def invoice(**updates) -> InvoiceExtraction:
    values = {
        "invoice_number": "INV-001",
        "supplier_name": "Acme Ltd.",
        "customer_name": "Buyer Co.",
        "invoice_date": date(2026, 1, 1),
        "currency": "USD",
        "subtotal": Decimal("100.00"),
        "tax": Decimal("10.00"),
        "total": Decimal("110.00"),
        "line_items": [
            LineItem(amount=Decimal("100.00")),
        ],
    }
    values.update(updates)
    return InvoiceExtraction(**values)


def test_identical_extractions_have_no_cross_issues() -> None:
    assert cross_verify(invoice(), invoice()) == []


def test_total_mismatch() -> None:
    issues = cross_verify(invoice(), invoice(total=Decimal("112.00")))
    assert [issue.code for issue in issues] == ["cross_mismatch:total"]
    assert issues[0].details == {"source_a": "110.00", "source_b": "112.00"}


def test_different_invoice_numbers_stop_comparison() -> None:
    issues = cross_verify(invoice(), invoice(invoice_number="INV-002", total=None))
    assert [issue.code for issue in issues] == ["not_same_invoice"]


def test_one_sided_missing_field_is_informational() -> None:
    issues = cross_verify(invoice(), invoice(customer_name=None))
    assert [issue.code for issue in issues] == ["cross_missing:customer_name"]
    assert issues[0].severity == "info"


def test_line_count_difference_is_reported() -> None:
    issues = cross_verify(
        invoice(),
        invoice(line_items=[LineItem(amount=Decimal("50")), LineItem(amount=Decimal("50"))]),
    )
    assert any(issue.code == "cross_mismatch:line_items.count" for issue in issues)
