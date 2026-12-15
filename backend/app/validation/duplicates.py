"""Duplicate-invoice matching helpers."""

import re
from collections.abc import Sequence

from app.extraction.schema import InvoiceExtraction
from app.validation.models import KnownInvoice, ValidationIssue

_LEGAL_SUFFIXES = {
    "ltd",
    "limited",
    "inc",
    "llc",
    "corp",
    "corporation",
    "co",
    "company",
    "gmbh",
    "plc",
    "pvt",
    "pty",
}


def normalize_party_name(name: str | None) -> str:
    if not name:
        return ""
    normalized = name.casefold().replace("&", " and ")
    normalized = re.sub(r"[\W_]", " ", normalized)
    words = normalized.split()
    while len(words) > 1 and words[-1] in _LEGAL_SUFFIXES:
        words.pop()
    return " ".join(words)


def normalize_invoice_number(value: str | None) -> str:
    if not value:
        return ""
    return "".join(character for character in value.casefold() if character.isalnum())


def find_duplicates(
    invoice: InvoiceExtraction,
    known: Sequence[KnownInvoice],
    document_id: str | None = None,
) -> list[ValidationIssue]:
    supplier = normalize_party_name(invoice.supplier_name)
    invoice_number = normalize_invoice_number(invoice.invoice_number)
    if not supplier or not invoice_number:
        return []

    matches: list[ValidationIssue] = []
    for candidate in known:
        if document_id is not None and candidate.document_id == document_id:
            continue
        if (
            normalize_party_name(candidate.supplier_name) != supplier
            or normalize_invoice_number(candidate.invoice_number) != invoice_number
        ):
            continue

        same_total = invoice.total == candidate.total
        same_date = invoice.invoice_date == candidate.invoice_date
        details = {"duplicate_of": candidate.document_id}
        if same_total and same_date:
            matches.append(
                ValidationIssue(
                    code="duplicate_invoice",
                    severity="error",
                    field="invoice_number",
                    message="This invoice matches a previously seen invoice.",
                    details=details,
                )
            )
        else:
            differences = []
            if not same_total:
                differences.append("total")
                details["current_total"] = (
                    "" if invoice.total is None else str(invoice.total)
                )
                details["known_total"] = (
                    "" if candidate.total is None else str(candidate.total)
                )
            if not same_date:
                differences.append("invoice_date")
                details["current_invoice_date"] = (
                    "" if invoice.invoice_date is None else invoice.invoice_date.isoformat()
                )
                details["known_invoice_date"] = (
                    ""
                    if candidate.invoice_date is None
                    else candidate.invoice_date.isoformat()
                )
            matches.append(
                ValidationIssue(
                    code="possible_duplicate",
                    severity="warning",
                    field="invoice_number",
                    message=(
                        "A matching supplier and invoice number were found, "
                        f"but {' and '.join(differences)} differ."
                    ),
                    details=details,
                )
            )
        if len(matches) == 5:
            break
    return matches
