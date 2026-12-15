"""Pure helpers for applying manual invoice corrections."""

from app.api.schemas import CorrectionRequest
from app.extraction.schema import FieldMeta, InvoiceExtraction, LineItem

_SCALAR_FIELDS = (
    "invoice_number",
    "invoice_date",
    "supplier_name",
    "customer_name",
    "subtotal",
    "tax",
    "total",
    "currency",
)


def _raw_value(value: object) -> str | None:
    if value is None:
        return None
    return value.isoformat() if hasattr(value, "isoformat") else str(value)


def apply_corrections(
    current: InvoiceExtraction,
    request: CorrectionRequest,
) -> tuple[InvoiceExtraction, list[str]]:
    """Return a corrected copy and the names of fields whose values changed."""
    updates: dict[str, object] = {}
    metadata = dict(current.field_meta)
    warnings = list(current.warnings)
    changed: list[str] = []

    for field in _SCALAR_FIELDS:
        if field not in request.fields.model_fields_set:
            continue
        value = getattr(request.fields, field)
        if value == getattr(current, field):
            continue
        updates[field] = value
        metadata[field] = FieldMeta(
            raw=_raw_value(value),
            certainty="high" if value is not None else None,
            evidence=None,
            grounded=None,
            issues=["manually_corrected"],
        )
        warning_prefix = f"{field} could not be read"
        warnings = [
            warning
            for warning in warnings
            if not warning.startswith(warning_prefix)
        ]
        changed.append(field)

    if "line_items" in request.model_fields_set:
        new_items = [
            LineItem(
                description=item.description,
                quantity=item.quantity,
                unit_price=item.unit_price,
                amount=item.amount,
                raw={},
            )
            for item in request.line_items
        ]
        if new_items != current.line_items:
            updates["line_items"] = new_items
            warnings = [
                warning
                for warning in warnings
                if not warning.startswith("Line item")
            ]
            changed.append("line_items")

    if updates:
        updates["field_meta"] = metadata
        updates["warnings"] = warnings
    return current.model_copy(update=updates), changed
