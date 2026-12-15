from datetime import date
from decimal import Decimal

from app.extraction.schema import FieldMeta, InvoiceExtraction, LineItem
from app.processing.models import FileType, NormalizedDocument, Page, PageSource
from app.validation.models import ValidationIssue, ValidationResult
from app.validation.validator import validate_invoice


def consistent_invoice(**updates) -> InvoiceExtraction:
    values = {
        "invoice_number": "INV-001",
        "invoice_date": date(2026, 12, 14),
        "supplier_name": "Acme Ltd.",
        "customer_name": "Example Buyer",
        "subtotal": Decimal("100.00"),
        "tax": Decimal("10.00"),
        "total": Decimal("110.00"),
        "currency": "USD",
        "line_items": [
            LineItem(
                description="Consulting",
                quantity=Decimal("2"),
                unit_price=Decimal("50.00"),
                amount=Decimal("100.00"),
            )
        ],
    }
    values.update(updates)
    return InvoiceExtraction(**values)


def codes_for(invoice: InvoiceExtraction, **kwargs) -> set[str]:
    return validate_invoice(invoice, today=date(2026, 12, 14), **kwargs).codes()


def test_consistent_invoice_is_valid() -> None:
    result = validate_invoice(consistent_invoice(), today=date(2026, 12, 14))
    assert result.status == "valid"
    assert not result.needs_review
    assert result.issues == []


def test_missing_and_unreadable_fields_have_required_severities() -> None:
    invoice = InvoiceExtraction(
        field_meta={
            "invoice_number": FieldMeta(raw="?", issues=[]),
            "invoice_date": FieldMeta(raw="bad date"),
        }
    )
    result = validate_invoice(invoice, today=date(2026, 1, 1))
    by_code = {issue.code: issue.severity for issue in result.issues}

    assert by_code["unreadable_value:invoice_number"] == "error"
    assert by_code["unreadable_value:invoice_date"] == "error"
    assert by_code["missing_field:supplier_name"] == "error"
    assert by_code["missing_field:total"] == "error"
    assert by_code["missing_field:customer_name"] == "warning"
    assert by_code["missing_field:subtotal"] == "warning"
    assert by_code["missing_field:tax"] == "warning"
    assert by_code["missing_field:currency"] == "warning"


def test_negative_values_zero_total_tax_rate_and_tax_exceeding_subtotal() -> None:
    invoice = consistent_invoice(
        subtotal=Decimal("-100"),
        tax=Decimal("40"),
        total=Decimal("0"),
        line_items=[
            LineItem(
                quantity=Decimal("-1"),
                unit_price=Decimal("3"),
                amount=Decimal("-3"),
            )
        ],
    )
    codes = codes_for(invoice)
    assert "negative_value:subtotal" in codes
    assert "negative_value:line_1" in codes
    line_negative = next(
        issue
        for issue in validate_invoice(invoice, today=date(2026, 12, 14)).issues
        if issue.code == "negative_value:line_1"
    )
    assert line_negative.message == "Line 1 has a negative value (-1.00)."
    assert "zero_total" in codes
    assert "tax_exceeds_subtotal" in codes
    assert "tax_rate_unusual" not in codes  # subtotal is not positive

    high_tax = consistent_invoice(
        subtotal=Decimal("100"),
        tax=Decimal("40"),
        total=Decimal("140"),
    )
    high_tax_codes = codes_for(high_tax)
    assert "tax_rate_unusual" in high_tax_codes
    assert "tax_exceeds_subtotal" not in high_tax_codes

    exceeds = consistent_invoice(
        subtotal=Decimal("30"),
        tax=Decimal("40"),
        total=Decimal("70"),
    )
    exceeds_codes = codes_for(exceeds)
    assert "tax_exceeds_subtotal" in exceeds_codes
    assert "tax_rate_unusual" not in exceeds_codes


def test_line_item_mismatch_tolerance_boundary() -> None:
    at_boundary = consistent_invoice(
        subtotal=Decimal("1.01"),
        tax=Decimal("0"),
        total=Decimal("1.01"),
        line_items=[
            LineItem(quantity=Decimal("1"), unit_price=Decimal("1"), amount=Decimal("1.01"))
        ],
    )
    over_boundary = at_boundary.model_copy(
        update={
            "line_items": [
                LineItem(
                    quantity=Decimal("1"),
                    unit_price=Decimal("1"),
                    amount=Decimal("1.02"),
                )
            ]
        }
    )

    assert "line_amount_mismatch" not in codes_for(at_boundary)
    issue = next(
        issue
        for issue in validate_invoice(over_boundary, today=date(2026, 12, 14)).issues
        if issue.code == "line_amount_mismatch"
    )
    assert issue.severity == "error"
    assert issue.details["difference"] == "0.02"
    assert "0.02" in issue.message


def test_subtotal_tolerance_scales_with_line_count() -> None:
    lines = [
        LineItem(amount=Decimal("10.00")),
        LineItem(amount=Decimal("10.00")),
    ]
    at_boundary = consistent_invoice(
        subtotal=Decimal("20.02"),
        tax=Decimal("0"),
        total=Decimal("20.02"),
        line_items=lines,
    )
    over_boundary = at_boundary.model_copy(
        update={"subtotal": Decimal("20.03"), "total": Decimal("20.03")}
    )

    assert "subtotal_mismatch" not in codes_for(at_boundary)
    assert "subtotal_mismatch" in codes_for(over_boundary)


def test_total_mismatch_skipped_without_tax_and_uses_effective_subtotal() -> None:
    mismatch = consistent_invoice(total=Decimal("120"))
    assert "total_mismatch" in codes_for(mismatch)

    no_tax = consistent_invoice(tax=None, total=Decimal("1000"))
    assert "total_mismatch" not in codes_for(no_tax)

    inferred_sum = consistent_invoice(
        subtotal=None,
        tax=Decimal("10"),
        total=Decimal("110"),
        line_items=[
            LineItem(amount=Decimal("40")),
            LineItem(amount=Decimal("60")),
        ],
    )
    assert "total_mismatch" not in codes_for(inferred_sum)


def test_evidence_certainty_and_ambiguous_format_issues() -> None:
    invoice = consistent_invoice(
        field_meta={
            "supplier_name": FieldMeta(grounded=False, certainty="low"),
            "total": FieldMeta(
                grounded=True,
                certainty="medium",
                issues=["ambiguous_number_format"],
            ),
            "invoice_date": FieldMeta(
                grounded=True,
                certainty="high",
                issues=["ambiguous_date"],
            ),
            "currency": FieldMeta(
                grounded=True,
                issues=["assumed_usd_from_dollar_sign"],
            ),
        }
    )
    result = validate_invoice(invoice, today=date(2026, 12, 14))
    by_code = {issue.code: issue.severity for issue in result.issues}

    assert by_code["ungrounded_value:supplier_name"] == "error"
    assert by_code["low_certainty:supplier_name"] == "warning"
    assert by_code["medium_certainty:total"] == "info"
    assert by_code["ambiguous_number_format:total"] == "warning"
    assert by_code["ambiguous_date:invoice_date"] == "warning"
    assert by_code["assumed_usd_from_dollar_sign:currency"] == "info"


def test_propagated_date_and_currency_issues_have_plain_messages() -> None:
    invoice = consistent_invoice(
        field_meta={
            "currency": FieldMeta(issues=["unrecognized_currency"]),
            "invoice_date": FieldMeta(
                issues=[
                    "assumed_day_first",
                    "assumed_month_first",
                    "invalid_date",
                    "unparseable_date",
                    "two_digit_year",
                ]
            ),
        }
    )
    result = validate_invoice(invoice, today=date(2026, 12, 14))
    by_code = {issue.code: issue for issue in result.issues}

    assert by_code["unrecognized_currency:currency"].severity == "warning"
    assert by_code["assumed_day_first:invoice_date"].severity == "warning"
    assert "assuming day-first order" in by_code["assumed_day_first:invoice_date"].message
    assert by_code["assumed_month_first:invoice_date"].severity == "warning"
    assert by_code["invalid_date:invoice_date"].severity == "warning"
    assert by_code["unparseable_date:invoice_date"].severity == "warning"
    assert by_code["two_digit_year:invoice_date"].severity == "info"


def test_future_date_and_ocr_quality_warning() -> None:
    invoice = consistent_invoice(invoice_date=date(2026, 12, 16))
    document = NormalizedDocument(
        filename="scan.pdf",
        file_type=FileType.pdf,
        pages=[
            Page(
                page_number=1,
                text="",
                source=PageSource.ocr,
                warnings=["no_text_detected"],
            ),
            Page(
                page_number=2,
                text="recognized text",
                source=PageSource.ocr,
                warnings=["low_ocr_confidence"],
            ),
        ],
    )
    result = validate_invoice(
        invoice,
        document=document,
        today=date(2026, 12, 14),
    )
    issue_map = {issue.code: issue for issue in result.issues}
    assert issue_map["future_date"].severity == "warning"
    assert issue_map["low_ocr_quality"].details["pages"] == "1, 2"


def test_needs_review_and_result_codes() -> None:
    info_only = ValidationResult(
        issues=[
            ValidationIssue(
                code="no_line_items",
                severity="info",
                message="No lines.",
            )
        ]
    )
    assert info_only.status == "valid"
    assert info_only.needs_review is False
    assert info_only.codes() == {"no_line_items"}

    warning = ValidationResult(
        issues=[
            ValidationIssue(
                code="check",
                severity="warning",
                message="Review this.",
            )
        ]
    )
    assert warning.status == "needs_review"
    assert warning.needs_review is True


def test_no_line_items_is_informational() -> None:
    result = validate_invoice(
        consistent_invoice(line_items=[]),
        today=date(2026, 12, 14),
    )
    issue = next(issue for issue in result.issues if issue.code == "no_line_items")
    assert issue.severity == "info"
