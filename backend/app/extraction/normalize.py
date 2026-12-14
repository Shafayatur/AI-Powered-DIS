"""Deterministic normalization and grounding for extracted invoice fields."""

import re
from datetime import date
from decimal import Decimal, InvalidOperation

from app.extraction.extractor import ExtractionRun
from app.extraction.schema import FIELD_NAMES, InvoiceExtraction, FieldMeta, LineItem
from app.processing.models import NormalizedDocument


def parse_amount(text: str | None) -> tuple[Decimal | None, list[str]]:
    """Parse an exact monetary string without floating-point arithmetic."""
    if text is None or not text.strip():
        return None, []

    value = text.strip()
    currency_pattern = (
        r"(?<![A-Za-z])(?:US\$|BDT|USD|EUR|GBP|INR|Rs\.?|Tk\.?|Taka|"
        r"[$€£৳₹])(?![A-Za-z])"
    )
    value = re.sub(currency_pattern, "", value, flags=re.IGNORECASE)
    value = re.sub(r"[\s\u00a0\u202f'\u2019]", "", value)

    if not value:
        return None, ["unparseable_amount"]

    surrounding_negative = value.startswith("(") and value.endswith(")")
    if surrounding_negative:
        value = value[1:-1]
    trailing_negative = value.endswith("-")
    if trailing_negative:
        value = value[:-1]
    leading_negative = value.startswith("-")
    if leading_negative:
        value = value[1:]
    negative = trailing_negative or surrounding_negative or leading_negative
    issues: list[str] = []
    dot_count = value.count(".")
    comma_count = value.count(",")

    if "." in value and "," in value:
        decimal_separator = "." if value.rfind(".") > value.rfind(",") else ","
        grouping_separator = "," if decimal_separator == "." else "."
        decimal_part = value.rsplit(decimal_separator, 1)[1]
        if not decimal_part or not decimal_part.isdigit():
            return None, ["unparseable_amount"]
        integer_part = value.rsplit(decimal_separator, 1)[0]
        integer_part = integer_part.replace(grouping_separator, "")
        normalized = f"{integer_part}.{decimal_part}"
    elif dot_count or comma_count:
        separator = "." if dot_count else ","
        count = dot_count if dot_count else comma_count
        parts = value.split(separator)
        if count > 1:
            normalized = "".join(parts)
            if not normalized.isdigit():
                return None, ["unparseable_amount"]
        else:
            if len(parts) != 2 or not parts[0] or not parts[1].isdigit():
                return None, ["unparseable_amount"]
            if len(parts[1]) == 3 and not re.fullmatch(r"0+", parts[0]):
                issues.append("ambiguous_number_format")
                normalized = "".join(parts)
            else:
                normalized = ".".join(parts)
    else:
        normalized = value

    if not re.fullmatch(r"\d+(?:\.\d+)?", normalized):
        return None, ["unparseable_amount"]

    try:
        amount = Decimal(normalized)
    except InvalidOperation:
        return None, ["unparseable_amount"]
    if negative:
        amount = -amount
    return amount, issues


_MONTHS = {
    "jan": 1,
    "january": 1,
    "feb": 2,
    "february": 2,
    "mar": 3,
    "march": 3,
    "apr": 4,
    "april": 4,
    "may": 5,
    "jun": 6,
    "june": 6,
    "jul": 7,
    "july": 7,
    "aug": 8,
    "august": 8,
    "sep": 9,
    "sept": 9,
    "september": 9,
    "oct": 10,
    "october": 10,
    "nov": 11,
    "november": 11,
    "dec": 12,
    "december": 12,
}


def _make_date(year: int, month: int, day: int) -> date | None:
    try:
        return date(year, month, day)
    except ValueError:
        return None


def parse_date_text(
    text: str | None,
    ambiguous_order: str | None = None,
) -> tuple[date | None, list[str]]:
    """Parse invoice dates with explicit, deterministic month handling."""
    if text is None or not text.strip():
        return None, []
    if ambiguous_order not in {None, "dmy", "mdy"}:
        return None, ["unparseable_date"]

    value = text.strip()

    iso_match = re.match(
        r"^(\d{4})([-/.])(\d{1,2})\2(\d{1,2})(?:[T ]\d{1,2}:\d{2}(?::\d{2})?(?:\.\d+)?(?:Z|[+-]\d{2}:\d{2})?)?$",
        value,
    )
    if iso_match:
        year, month, day = int(iso_match.group(1)), int(iso_match.group(3)), int(iso_match.group(4))
        result = _make_date(year, month, day)
        return (result, []) if result is not None else (None, ["invalid_date"])

    for pattern in (
        r"^(\d{1,2})(?:st|nd|rd|th)?[- ]([A-Za-z]+)[- ](\d{2}|\d{4})$",
        r"^([A-Za-z]+)[ ](\d{1,2})(?:st|nd|rd|th)?,?[ ](\d{2}|\d{4})$",
        r"^(\d{1,2})(?:st|nd|rd|th)?[ ]([A-Za-z]+)[ ](\d{2}|\d{4})$",
    ):
        match = re.match(pattern, value, re.IGNORECASE)
        if match:
            if pattern.startswith("^([A-Za-z]+)"):
                month_name, day_text, year_text = match.groups()
            else:
                day_text, month_name, year_text = match.groups()
            month = _MONTHS.get(month_name.lower())
            if month is None:
                continue
            year = int(year_text)
            issues = []
            if len(year_text) == 2:
                year += 2000
                issues.append("two_digit_year")
            result = _make_date(year, month, int(day_text))
            return (result, issues) if result is not None else (None, ["invalid_date"])

    numeric_match = re.match(
        r"^(\d{1,2})([-/.])(\d{1,2})\2(\d{2}|\d{4})$",
        value,
    )
    if numeric_match:
        first, separator, second, year_text = numeric_match.groups()
        first_number, second_number = int(first), int(second)
        year = int(year_text)
        issues: list[str] = []
        if len(year_text) == 2:
            year += 2000
            issues.append("two_digit_year")

        if first_number > 12:
            day, month = first_number, second_number
        elif second_number > 12:
            month, day = first_number, second_number
        elif ambiguous_order is None:
            return None, ["ambiguous_date"]
        else:
            if ambiguous_order == "dmy":
                day, month = first_number, second_number
                issues.append("assumed_day_first")
            else:
                month, day = first_number, second_number
                issues.append("assumed_month_first")

        result = _make_date(year, month, day)
        return (result, issues) if result is not None else (None, ["invalid_date"])

    return None, ["unparseable_date"]


def normalize_currency(text: str | None) -> tuple[str | None, list[str]]:
    """Normalize a currency code or common currency symbol."""
    if text is None or not text.strip():
        return None, []

    value = text.strip()
    upper = value.upper()
    compact = re.sub(r"\s+", "", upper)
    if re.fullmatch(r"[A-Z]{3}", upper):
        recognized_codes = {
            "AUD", "BDT", "BRL", "CAD", "CHF", "CNY", "CZK", "DKK",
            "AED", "EGP", "EUR", "GBP", "HKD", "HUF", "IDR", "INR",
            "JPY", "KES", "KRW", "LKR", "MYR", "MXN", "NGN", "NOK",
            "NPR", "NZD", "PHP", "PKR", "PLN", "QAR", "SAR", "SEK",
            "SGD", "THB", "TRY", "USD", "VND", "ZAR",
        }
        if upper in recognized_codes:
            return upper, []
        return upper, ["unrecognized_currency"]
    if value == "€":
        return "EUR", []
    if value == "£":
        return "GBP", []
    if value.casefold() in {"৳", "tk", "tk.", "taka"}:
        return "BDT", []
    if value == "₹":
        return "INR", []
    if value == "$":
        return "USD", ["assumed_usd_from_dollar_sign"]
    compact = re.sub(r"[().]", "", compact)
    if compact in {"US$", "USDOLLAR", "USDOLLARS"}:
        return "USD", []

    normalized = re.sub(r"\s+", " ", value).strip().upper()
    return normalized, ["unrecognized_currency"]


def is_grounded(
    value: str | None,
    evidence: str | None,
    document_text: str,
) -> tuple[bool | None, list[str]]:
    """Check that raw value and evidence are grounded in document text."""
    if value is None:
        return None, []
    if evidence is None or not evidence.strip():
        return False, ["missing_evidence"]

    def comparable(text: str) -> str:
        return re.sub(r"\s+", "", text).casefold()

    document_normalized = comparable(document_text)
    evidence_normalized = comparable(evidence)
    value_normalized = comparable(value)
    if evidence_normalized not in document_normalized:
        return False, ["evidence_not_in_document"]
    if value_normalized not in evidence_normalized:
        return False, ["value_not_in_evidence"]
    return True, []


def _normalize_text(text: str | None) -> str | None:
    if text is None:
        return None
    normalized = re.sub(r"\s+", " ", text).strip()
    return normalized or None


def normalize_extraction(
    run: ExtractionRun,
    document: NormalizedDocument,
    *,
    ambiguous_date_order: str | None = None,
) -> InvoiceExtraction:
    """Convert a raw extraction run into a pure typed invoice model."""
    source = run.extraction
    result = InvoiceExtraction()
    warnings = list(run.warnings)

    for field_name in FIELD_NAMES:
        field = getattr(source, field_name)
        raw = field.value
        issues: list[str] = []

        if field_name in {"invoice_number", "supplier_name", "customer_name"}:
            typed = _normalize_text(raw)
            if field_name == "invoice_number" and typed:
                typed = typed[1:].lstrip() if typed.startswith("#") else typed
        elif field_name == "invoice_date":
            parsed_date, parse_issues = parse_date_text(
                raw,
                ambiguous_order=ambiguous_date_order,
            )
            typed = parsed_date
            issues.extend(parse_issues)
        elif field_name in {"subtotal", "tax", "total"}:
            parsed_amount, parse_issues = parse_amount(raw)
            typed = parsed_amount
            issues.extend(parse_issues)
        elif field_name == "currency":
            parsed_currency, parse_issues = normalize_currency(raw)
            typed = parsed_currency
            issues.extend(parse_issues)
        else:
            typed = None

        setattr(result, field_name, typed)
        grounded, grounding_issues = is_grounded(
            raw,
            field.evidence,
            document.full_text,
        )
        issues.extend(grounding_issues)
        result.field_meta[field_name] = FieldMeta(
            raw=raw,
            certainty=field.certainty,
            evidence=field.evidence,
            grounded=grounded,
            issues=issues,
        )

        if raw is not None and typed is None:
            raw_preview = raw[:60]
            warnings.append(
                f"{field_name} could not be read: '{raw_preview}'"
            )

    result.line_items = []
    for index, item in enumerate(source.line_items, start=1):
        raw_description = item.description
        raw_quantity = item.quantity
        raw_unit_price = item.unit_price
        raw_amount = item.amount
        raw_values = (
            raw_description,
            raw_quantity,
            raw_unit_price,
            raw_amount,
        )
        if all(value is None for value in raw_values):
            warnings.append(f"Line item {index} was empty and was skipped.")
            continue

        description = _normalize_text(raw_description)
        quantity, quantity_issues = parse_amount(raw_quantity)
        unit_price, unit_price_issues = parse_amount(raw_unit_price)
        amount, amount_issues = parse_amount(raw_amount)
        line_values = (
            ("quantity", raw_quantity, quantity, quantity_issues),
            ("unit_price", raw_unit_price, unit_price, unit_price_issues),
            ("amount", raw_amount, amount, amount_issues),
        )
        for part, raw_value, typed_value, parse_issues in line_values:
            if raw_value is not None and typed_value is None:
                warnings.append(
                    f"Line item {index}: {part} could not be read: "
                    f"'{raw_value}'"
                )
            for issue in parse_issues:
                if issue == "ambiguous_number_format":
                    warnings.append(
                        f"Line item {index}: {part} has an ambiguous number "
                        f"format ('{raw_value}')"
                    )
                elif issue != "unparseable_amount":
                    warnings.append(
                        f"Line item {index}: {part} has issue {issue} "
                        f"('{raw_value}')"
                    )

        result.line_items.append(
            LineItem(
                description=description,
                quantity=quantity,
                unit_price=unit_price,
                amount=amount,
                raw={
                    "description": raw_description,
                    "quantity": raw_quantity,
                    "unit_price": raw_unit_price,
                    "amount": raw_amount,
                },
            )
        )

    if source.notes:
        warnings.append(f"Model note: {source.notes[:500]}")
    result.warnings = warnings
    result.model_name = run.model
    result.prompt_version = run.prompt_version
    return result
