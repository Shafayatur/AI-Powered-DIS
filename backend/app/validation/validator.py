"""Pure rule-based invoice validation."""

from datetime import date, timedelta
from decimal import Decimal
from collections.abc import Sequence

from app.extraction.schema import FIELD_NAMES, InvoiceExtraction
from app.processing.models import NormalizedDocument
from app.validation.duplicates import find_duplicates
from app.validation.models import KnownInvoice, ValidationIssue, ValidationResult

DEFAULT_TOLERANCE = Decimal("0.01")
_SEVERITY_ORDER = {"error": 0, "warning": 1, "info": 2}


def _money(value: Decimal) -> str:
    return f"{value:,.2f}"


def _issue(
    code: str,
    severity: str,
    message: str,
    *,
    field: str | None = None,
    details: dict[str, str] | None = None,
) -> ValidationIssue:
    return ValidationIssue(
        code=code,
        severity=severity,  # type: ignore[arg-type]
        field=field,
        message=message,
        details=details or {},
    )


def _missing_fields(invoice: InvoiceExtraction) -> list[ValidationIssue]:
    issues = []
    required = {"invoice_number", "invoice_date", "supplier_name", "total"}
    for field in FIELD_NAMES:
        if getattr(invoice, field) is not None:
            continue
        metadata = invoice.field_meta.get(field)
        if metadata is not None and metadata.raw is not None:
            issues.append(
                _issue(
                    f"unreadable_value:{field}",
                    "error",
                    f"The {field.replace('_', ' ')} value was present but could not be read.",
                    field=field,
                    details={"raw": metadata.raw},
                )
            )
            continue
        severity = "error" if field in required else "warning"
        issues.append(
            _issue(
                f"missing_field:{field}",
                severity,
                f"The {field.replace('_', ' ')} is missing.",
                field=field,
            )
        )
    return issues


def _negative_issue(field: str, value: Decimal, label: str | None = None) -> ValidationIssue:
    if field.startswith("line_"):
        line_number = field.removeprefix("line_")
        message = f"Line {line_number} has a negative value ({_money(value)})."
    else:
        message = (
            f"{label or field.replace('_', ' ').capitalize()} "
            f"is negative ({_money(value)})."
        )
    return _issue(
        f"negative_value:{field}",
        "warning",
        message,
        field=field,
        details={"value": _money(value)},
    )


def _numeric_sanity(invoice: InvoiceExtraction) -> list[ValidationIssue]:
    issues: list[ValidationIssue] = []
    for field in ("subtotal", "tax", "total"):
        value = getattr(invoice, field)
        if value is not None and value < 0:
            issues.append(_negative_issue(field, value))
    if invoice.total == 0:
        issues.append(
            _issue("zero_total", "warning", "The invoice total is zero.", field="total")
        )
    for index, item in enumerate(invoice.line_items, start=1):
        if any(value is not None and value < 0 for value in (item.quantity, item.unit_price, item.amount)):
            negative = next(
                value
                for value in (item.quantity, item.unit_price, item.amount)
                if value is not None and value < 0
            )
            issues.append(_negative_issue(f"line_{index}", negative, f"Line {index} contains a negative value"))

    if invoice.tax is not None and invoice.subtotal is not None:
        if invoice.tax > invoice.subtotal:
            issues.append(
                _issue(
                    "tax_exceeds_subtotal",
                    "warning",
                    f"Tax ({_money(invoice.tax)}) exceeds the subtotal ({_money(invoice.subtotal)}).",
                    field="tax",
                    details={
                        "subtotal": _money(invoice.subtotal),
                        "tax": _money(invoice.tax),
                    },
                )
            )
        elif (
            invoice.subtotal > 0
            and invoice.tax / invoice.subtotal > Decimal("0.30")
        ):
            issues.append(
                _issue(
                    "tax_rate_unusual",
                    "warning",
                    "The tax rate appears unusually high; this is a heuristic check.",
                    field="tax",
                    details={
                        "subtotal": _money(invoice.subtotal),
                        "tax": _money(invoice.tax),
                    },
                )
            )
    return issues


def _line_item_checks(
    invoice: InvoiceExtraction,
    tolerance: Decimal,
) -> list[ValidationIssue]:
    if not invoice.line_items:
        return [_issue("no_line_items", "info", "No line items were provided.")]
    issues = []
    for index, item in enumerate(invoice.line_items, start=1):
        if item.quantity is None or item.unit_price is None or item.amount is None:
            continue
        expected = item.quantity * item.unit_price
        difference = abs(expected - item.amount)
        if difference > tolerance:
            issues.append(
                _issue(
                    "line_amount_mismatch",
                    "error",
                    (
                        f"Line {index} amount {_money(item.amount)} differs from "
                        f"the expected {_money(expected)} by {_money(difference)}."
                    ),
                    field=f"line_items.{index}.amount",
                    details={
                        "line": str(index),
                        "expected": _money(expected),
                        "found": _money(item.amount),
                        "difference": _money(difference),
                    },
                )
            )
    return issues


def _subtotal_check(
    invoice: InvoiceExtraction,
    tolerance: Decimal,
) -> list[ValidationIssue]:
    lines = invoice.line_items
    if (
        invoice.subtotal is None
        or not lines
        or any(item.amount is None for item in lines)
    ):
        return []
    line_sum = sum((item.amount for item in lines if item.amount is not None), Decimal("0"))
    difference = abs(line_sum - invoice.subtotal)
    limit = tolerance * max(1, len(lines))
    if difference <= limit:
        return []
    return [
        _issue(
            "subtotal_mismatch",
            "error",
            (
                f"Line amounts total {_money(line_sum)} but the subtotal is "
                f"{_money(invoice.subtotal)}; the difference is {_money(difference)}."
            ),
            field="subtotal",
            details={
                "expected": _money(line_sum),
                "found": _money(invoice.subtotal),
                "difference": _money(difference),
            },
        )
    ]


def _total_check(
    invoice: InvoiceExtraction,
    tolerance: Decimal,
) -> list[ValidationIssue]:
    if invoice.tax is None or invoice.total is None:
        return []
    subtotal = invoice.subtotal
    if subtotal is None:
        if not invoice.line_items or any(item.amount is None for item in invoice.line_items):
            return []
        subtotal = sum(
            (item.amount for item in invoice.line_items if item.amount is not None),
            Decimal("0"),
        )
    expected = subtotal + invoice.tax
    difference = abs(expected - invoice.total)
    if difference <= tolerance:
        return []
    return [
        _issue(
            "total_mismatch",
            "error",
            (
                f"Subtotal plus tax is {_money(expected)} but the total is "
                f"{_money(invoice.total)}; the difference is {_money(difference)}."
            ),
            field="total",
            details={
                "expected": _money(expected),
                "found": _money(invoice.total),
                "difference": _money(difference),
            },
        )
    ]


def _evidence_checks(invoice: InvoiceExtraction) -> list[ValidationIssue]:
    issues = []
    propagated = {
        "ambiguous_date": "warning",
        "ambiguous_number_format": "warning",
        "assumed_usd_from_dollar_sign": "info",
        "unrecognized_currency": "warning",
        "assumed_day_first": "warning",
        "assumed_month_first": "warning",
        "invalid_date": "warning",
        "unparseable_date": "warning",
        "two_digit_year": "info",
    }
    messages = {
        "ambiguous_date": "The date format is ambiguous; please confirm it.",
        "ambiguous_number_format": "The number format is ambiguous; please confirm it.",
        "assumed_usd_from_dollar_sign": "A dollar sign was interpreted as USD.",
        "unrecognized_currency": "The currency could not be recognized.",
        "assumed_day_first": "The invoice date was read assuming day-first order; please confirm it.",
        "assumed_month_first": "The invoice date was read assuming month-first order; please confirm it.",
        "invalid_date": "The invoice date is not a valid calendar date.",
        "unparseable_date": "The invoice date could not be read.",
        "two_digit_year": "The invoice date uses a two-digit year that was interpreted as 20xx.",
    }
    for field_name, metadata in invoice.field_meta.items():
        if metadata.grounded is False:
            issues.append(
                _issue(
                    f"ungrounded_value:{field_name}",
                    "error",
                    f"The {field_name.replace('_', ' ')} is not supported by document evidence.",
                    field=field_name,
                )
            )
        if metadata.certainty == "low":
            issues.append(
                _issue(
                    f"low_certainty:{field_name}",
                    "warning",
                    f"The {field_name.replace('_', ' ')} has low certainty.",
                    field=field_name,
                )
            )
        elif metadata.certainty == "medium":
            issues.append(
                _issue(
                    f"medium_certainty:{field_name}",
                    "info",
                    f"The {field_name.replace('_', ' ')} has medium certainty.",
                    field=field_name,
                )
            )
        for problem in metadata.issues:
            severity = propagated.get(problem)
            if severity:
                issues.append(
                    _issue(
                        f"{problem}:{field_name}",
                        severity,
                        messages[problem],
                        field=field_name,
                    )
                )
    return issues


def _date_checks(invoice: InvoiceExtraction, today: date) -> list[ValidationIssue]:
    if invoice.invoice_date is None or invoice.invoice_date <= today + timedelta(days=1):
        return []
    return [
        _issue(
            "future_date",
            "warning",
            f"The invoice date {invoice.invoice_date.isoformat()} is more than one day in the future.",
            field="invoice_date",
            details={"invoice_date": invoice.invoice_date.isoformat()},
        )
    ]


def _ocr_checks(document: NormalizedDocument | None) -> list[ValidationIssue]:
    if document is None:
        return []
    warnings = {"low_ocr_confidence", "no_text_detected", "ocr_failed"}
    page_numbers = [
        str(page.page_number)
        for page in document.pages
        if warnings.intersection(page.warnings)
    ]
    if not page_numbers:
        return []
    return [
        _issue(
            "low_ocr_quality",
            "warning",
            "One or more pages have OCR quality warnings.",
            field="document",
            details={"pages": ", ".join(page_numbers)},
        )
    ]


def _sort_issues(issues: list[ValidationIssue]) -> list[ValidationIssue]:
    return sorted(issues, key=lambda issue: (_SEVERITY_ORDER[issue.severity], issue.code))


def validate_invoice(
    invoice: InvoiceExtraction,
    *,
    document: NormalizedDocument | None = None,
    known_invoices: Sequence[KnownInvoice] = (),
    document_id: str | None = None,
    tolerance: Decimal = DEFAULT_TOLERANCE,
    today: date | None = None,
) -> ValidationResult:
    """Run deterministic completeness, arithmetic, evidence, and duplicate checks."""
    issues: list[ValidationIssue] = []
    issues.extend(_missing_fields(invoice))
    issues.extend(_numeric_sanity(invoice))
    issues.extend(_line_item_checks(invoice, tolerance))
    issues.extend(_subtotal_check(invoice, tolerance))
    issues.extend(_total_check(invoice, tolerance))
    issues.extend(_evidence_checks(invoice))
    issues.extend(_date_checks(invoice, today or date.today()))
    issues.extend(_ocr_checks(document))
    issues.extend(find_duplicates(invoice, known_invoices, document_id))
    return ValidationResult(issues=_sort_issues(issues))
