from datetime import date
from decimal import Decimal

from app.extraction.schema import InvoiceExtraction
from app.validation.duplicates import (
    find_duplicates,
    normalize_invoice_number,
    normalize_party_name,
)
from app.validation.models import KnownInvoice
from app.validation.validator import validate_invoice


def invoice(**updates) -> InvoiceExtraction:
    values = {
        "supplier_name": "ACME Ltd.",
        "invoice_number": "INV-001",
        "total": Decimal("125.00"),
        "invoice_date": date(2026, 1, 1),
    }
    values.update(updates)
    return InvoiceExtraction(**values)


def known(**updates) -> KnownInvoice:
    values = {
        "document_id": "previous.pdf",
        "supplier_name": "Acme Limited",
        "invoice_number": "inv 001",
        "total": Decimal("125.00"),
        "invoice_date": date(2026, 1, 1),
    }
    values.update(updates)
    return KnownInvoice(**values)


def test_normalization_handles_suffixes_and_invoice_punctuation() -> None:
    assert normalize_party_name("ACME Ltd.") == normalize_party_name("Acme Limited")
    assert normalize_party_name("Acme Co., Ltd.") == normalize_party_name("Acme Limited")
    assert normalize_party_name("XYZ (Pvt.) Ltd.") == normalize_party_name("XYZ")
    assert normalize_party_name("Ltd.") == "ltd"
    assert normalize_invoice_number("INV-001") == normalize_invoice_number("inv 001")


def test_exact_duplicate_across_file_types() -> None:
    issues = find_duplicates(invoice(), [known()])
    assert len(issues) == 1
    assert issues[0].code == "duplicate_invoice"
    assert issues[0].severity == "error"
    assert issues[0].details == {"duplicate_of": "previous.pdf"}


def test_possible_duplicate_total_difference() -> None:
    issues = find_duplicates(
        invoice(),
        [known(total=Decimal("126.00"))],
    )
    assert len(issues) == 1
    assert issues[0].code == "possible_duplicate"
    assert issues[0].severity == "warning"
    assert issues[0].details["current_total"] == "125.00"
    assert issues[0].details["known_total"] == "126.00"


def test_duplicate_matching_excludes_different_supplier_and_same_document() -> None:
    assert find_duplicates(invoice(), [known(supplier_name="Other Company")]) == []
    assert find_duplicates(invoice(), [known()], document_id="previous.pdf") == []


def test_missing_supplier_or_number_does_not_match() -> None:
    candidate = known()
    assert find_duplicates(invoice(supplier_name=None), [candidate]) == []
    assert find_duplicates(invoice(invoice_number=None), [candidate]) == []


def test_date_difference_is_possible_duplicate() -> None:
    issues = find_duplicates(
        invoice(),
        [known(invoice_date=date(2026, 1, 2))],
    )
    assert len(issues) == 1
    assert issues[0].code == "possible_duplicate"
    assert issues[0].details["known_invoice_date"] == "2026-01-02"


def test_duplicate_matches_are_capped_at_five() -> None:
    entries = [known(document_id=f"doc-{index}") for index in range(10)]
    assert len(find_duplicates(invoice(), entries)) == 5


def test_duplicate_flag_depends_on_processing_order() -> None:
    copy_invoice = invoice()
    original_invoice = invoice()

    copy_first = validate_invoice(
        copy_invoice,
        document_id="copy.xlsx",
        today=date(2026, 1, 1),
    )
    assert "duplicate_invoice" not in copy_first.codes()

    # Duplicate detection flags the later-processed document because it only sees prior invoices.
    original_after_copy = validate_invoice(
        original_invoice,
        document_id="original.pdf",
        known_invoices=[
            KnownInvoice(
                document_id="copy.xlsx",
                supplier_name=copy_invoice.supplier_name,
                invoice_number=copy_invoice.invoice_number,
                total=copy_invoice.total,
                invoice_date=copy_invoice.invoice_date,
            )
        ],
        today=date(2026, 1, 1),
    )
    assert "duplicate_invoice" in original_after_copy.codes()
