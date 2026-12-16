"""Pure formatting for compact invoice search cards."""

from app.extraction.schema import InvoiceExtraction


def build_document_card(
    invoice: InvoiceExtraction,
    text_excerpt: str = "",
    *,
    max_chars: int = 1500,
) -> str:
    parts: list[str] = []
    if invoice.invoice_number:
        parts.append(f"Invoice {invoice.invoice_number}")
    if invoice.supplier_name:
        parts.append(f"issued by {invoice.supplier_name}")
    if invoice.customer_name:
        parts.append(f"to {invoice.customer_name}")
    if invoice.invoice_date:
        parts.append(f"on {invoice.invoice_date.isoformat()}")
    if parts and not invoice.invoice_number:
        parts[0] = parts[0][0].upper() + parts[0][1:]
    sections: list[str] = []
    if parts:
        sections.append(f"{' '.join(parts)}.")
    if invoice.total is not None:
        total = f"Total {invoice.total}"
        if invoice.currency:
            total += f" {invoice.currency}"
        sections.append(f"{total}.")
    elif invoice.currency:
        sections.append(f"Currency {invoice.currency}.")

    descriptions = [
        item.description.strip()
        for item in invoice.line_items
        if item.description and item.description.strip()
    ][:20]
    if descriptions:
        sections.append(f"Items: {'; '.join(descriptions)}")

    model_note = next(
        (warning for warning in invoice.warnings if warning.startswith("Model note:")),
        None,
    )
    if model_note:
        sections.append(f"Notes: {model_note}")

    excerpt = " ".join(text_excerpt[:600].split())
    if excerpt:
        sections.append(f"Excerpt: {excerpt}")
    return "\n".join(sections)[:max_chars]
