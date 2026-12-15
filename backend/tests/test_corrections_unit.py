from datetime import date
from decimal import Decimal

from app.api.schemas import CorrectionRequest
from app.extraction.schema import FieldMeta, InvoiceExtraction, LineItem
from app.services.corrections import apply_corrections


def test_apply_corrections_distinguishes_absent_null_and_strips_strings() -> None:
    current = InvoiceExtraction(
        invoice_number="INV-1",
        invoice_date=date(2026, 12, 1),
        supplier_name="Acme",
        total=Decimal("1250.00"),
        field_meta={
            "invoice_number": FieldMeta(raw="INV-1", certainty="medium"),
            "supplier_name": FieldMeta(raw="Acme", certainty="low"),
        },
    )
    request = CorrectionRequest(
        expected_version=1,
        fields={"invoice_number": "  INV-1  ", "supplier_name": "  "},
    )

    updated, changed = apply_corrections(current, request)

    assert changed == ["supplier_name"]
    assert updated.invoice_number == "INV-1"
    assert updated.supplier_name is None
    assert updated.field_meta["invoice_number"] == current.field_meta["invoice_number"]
    assert updated.field_meta["supplier_name"].raw is None
    assert updated.field_meta["supplier_name"].certainty is None
    assert updated.field_meta["supplier_name"].issues == ["manually_corrected"]


def test_apply_corrections_detects_changes_and_replaces_line_items() -> None:
    current = InvoiceExtraction(
        total=Decimal("1250.00"),
        line_items=[
            LineItem(
                description="Old",
                quantity=Decimal("1"),
                unit_price=Decimal("10.00"),
                amount=Decimal("10.00"),
                raw={"amount": "10"},
            )
        ],
        field_meta={"total": FieldMeta(raw="old total", certainty="low")},
    )
    request = CorrectionRequest(
        expected_version=1,
        fields={"total": Decimal("1300.00")},
        line_items=[{"description": " New ", "quantity": "2", "amount": "20.00"}],
    )

    updated, changed = apply_corrections(current, request)

    assert changed == ["total", "line_items"]
    assert updated.total == Decimal("1300.00")
    assert updated.field_meta["total"].raw == "1300.00"
    assert updated.field_meta["total"].certainty == "high"
    assert updated.line_items[0].description == "New"
    assert updated.line_items[0].raw == {}


def test_changed_scalar_removes_its_unreadable_warning_only() -> None:
    current = InvoiceExtraction(
        total=Decimal("100.00"),
        warnings=[
            "total could not be read from the document",
            "Model note: please verify the invoice",
            "Line item 1 could not be read",
        ],
    )
    request = CorrectionRequest(
        expected_version=1,
        fields={"total": Decimal("125.00")},
    )

    updated, changed = apply_corrections(current, request)

    assert changed == ["total"]
    assert updated.warnings == [
        "Model note: please verify the invoice",
        "Line item 1 could not be read",
    ]


def test_replacing_line_items_removes_line_warnings_and_keeps_other_warnings() -> None:
    current = InvoiceExtraction(
        line_items=[LineItem(description="Old", amount=Decimal("10.00"))],
        warnings=[
            "Line item 1 could not be read",
            "Line item 2 amount is uncertain",
            "Model note: please verify the invoice",
            "total could not be read from the document",
        ],
    )
    request = CorrectionRequest(
        expected_version=1,
        line_items=[{"description": "New", "amount": "12.00"}],
    )

    updated, changed = apply_corrections(current, request)

    assert changed == ["line_items"]
    assert updated.warnings == [
        "Model note: please verify the invoice",
        "total could not be read from the document",
    ]


def test_unrelated_warning_is_retained_when_no_warning_matches_changed_field() -> None:
    current = InvoiceExtraction(
        supplier_name="Old supplier",
        warnings=["Model note: retain this warning"],
    )
    request = CorrectionRequest(
        expected_version=1,
        fields={"supplier_name": "New supplier"},
    )

    updated, _changed = apply_corrections(current, request)

    assert updated.warnings == ["Model note: retain this warning"]
