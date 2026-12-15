"""Compare invoice extractions from independent document sources."""

from decimal import Decimal

from app.extraction.schema import InvoiceExtraction
from app.validation.duplicates import normalize_invoice_number, normalize_party_name
from app.validation.models import ValidationIssue
from app.validation.validator import DEFAULT_TOLERANCE, _money


def _display(value: object) -> str:
    if isinstance(value, Decimal):
        return _money(value)
    if value is None:
        return ""
    if hasattr(value, "isoformat"):
        return value.isoformat()
    return str(value)


def _difference(
    code: str,
    field: str,
    left: object,
    right: object,
    *,
    severity: str = "error",
) -> ValidationIssue:
    return ValidationIssue(
        code=code,
        severity=severity,  # type: ignore[arg-type]
        field=field,
        message=f"The sources disagree about {field.replace('_', ' ')}.",
        details={"source_a": _display(left), "source_b": _display(right)},
    )


def _compare_scalar(
    issues: list[ValidationIssue],
    field: str,
    left: object,
    right: object,
    equal: bool,
) -> None:
    if left is None and right is None:
        return
    if left is None or right is None:
        issues.append(
            _difference(
                f"cross_missing:{field}",
                field,
                left,
                right,
                severity="info",
            )
        )
    elif not equal:
        issues.append(_difference(f"cross_mismatch:{field}", field, left, right))


def cross_verify(
    a: InvoiceExtraction,
    b: InvoiceExtraction,
    *,
    tolerance: Decimal = DEFAULT_TOLERANCE,
) -> list[ValidationIssue]:
    """Compare corresponding invoice fields without modifying either extraction."""
    if (
        a.invoice_number is not None
        and b.invoice_number is not None
        and normalize_invoice_number(a.invoice_number)
        != normalize_invoice_number(b.invoice_number)
    ):
        return [
            _difference(
                "not_same_invoice",
                "invoice_number",
                a.invoice_number,
                b.invoice_number,
            )
        ]

    issues: list[ValidationIssue] = []
    _compare_scalar(
        issues,
        "supplier_name",
        a.supplier_name,
        b.supplier_name,
        normalize_party_name(a.supplier_name) == normalize_party_name(b.supplier_name),
    )
    _compare_scalar(
        issues,
        "customer_name",
        a.customer_name,
        b.customer_name,
        normalize_party_name(a.customer_name) == normalize_party_name(b.customer_name),
    )
    _compare_scalar(
        issues,
        "invoice_date",
        a.invoice_date,
        b.invoice_date,
        a.invoice_date == b.invoice_date,
    )
    _compare_scalar(
        issues,
        "currency",
        a.currency,
        b.currency,
        (
            a.currency.casefold() == b.currency.casefold()
            if a.currency is not None and b.currency is not None
            else a.currency == b.currency
        ),
    )
    for field in ("subtotal", "tax", "total"):
        left = getattr(a, field)
        right = getattr(b, field)
        _compare_scalar(
            issues,
            field,
            left,
            right,
            left is not None and right is not None and abs(left - right) <= tolerance,
        )

    if len(a.line_items) != len(b.line_items):
        issues.append(
            _difference(
                "cross_mismatch:line_items.count",
                "line_items.count",
                len(a.line_items),
                len(b.line_items),
            )
        )
    for index, (left_item, right_item) in enumerate(
        zip(a.line_items, b.line_items),
        start=1,
    ):
        left_amount = left_item.amount
        right_amount = right_item.amount
        field = f"line_items.{index}.amount"
        if left_amount is None and right_amount is None:
            continue
        if left_amount is None or right_amount is None:
            issues.append(
                _difference(
                    f"cross_missing:{field}",
                    field,
                    left_amount,
                    right_amount,
                    severity="info",
                )
            )
        elif abs(left_amount - right_amount) > tolerance:
            issues.append(
                _difference(
                    f"cross_mismatch:{field}",
                    field,
                    left_amount,
                    right_amount,
                )
            )
    return issues
