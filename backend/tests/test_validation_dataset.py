import importlib.util
import json
from datetime import date
from decimal import Decimal
from pathlib import Path

from app.extraction.schema import InvoiceExtraction, LineItem
from app.validation.models import KnownInvoice
from app.validation.validator import validate_invoice

ROOT = Path(__file__).resolve().parents[2]
GENERATOR_PATH = ROOT / "evaluation" / "generate_dataset.py"
SPEC = importlib.util.spec_from_file_location("validation_dataset_generator", GENERATOR_PATH)
generator = importlib.util.module_from_spec(SPEC)
assert SPEC.loader is not None
SPEC.loader.exec_module(generator)

FILTERED_CODES = {
    "line_amount_mismatch",
    "subtotal_mismatch",
    "total_mismatch",
    "duplicate_invoice",
}


def _filtered(codes: set[str]) -> set[str]:
    return {
        code
        for code in codes
        if code in FILTERED_CODES or code.startswith("missing_field:")
    }


def _invoice(values: dict) -> InvoiceExtraction:
    return InvoiceExtraction(
        invoice_number=values["invoice_number"],
        invoice_date=(
            date.fromisoformat(values["invoice_date"])
            if values["invoice_date"] is not None
            else None
        ),
        supplier_name=values["supplier_name"],
        customer_name=values["customer_name"],
        subtotal=(
            Decimal(values["subtotal"])
            if values["subtotal"] is not None
            else None
        ),
        tax=Decimal(values["tax"]) if values["tax"] is not None else None,
        total=Decimal(values["total"]) if values["total"] is not None else None,
        currency=values["currency"],
        line_items=[
            LineItem(
                description=item["description"],
                quantity=Decimal(item["quantity"]),
                unit_price=Decimal(item["unit_price"]),
                amount=Decimal(item["amount"]),
            )
            for item in values["line_items"]
        ],
    )


def test_generated_dataset_validation_codes(tmp_path) -> None:
    generator.generate(tmp_path, seed=1)
    labels = json.loads((tmp_path / "labels.json").read_text(encoding="utf-8"))
    known: list[KnownInvoice] = []
    disagreements: list[str] = []

    ordered_labels = sorted(
        labels.items(),
        key=lambda item: item[1].get("duplicate_of") is not None,
    )
    for relative_path, label in ordered_labels:
        if label["expected_status"] != "processed":
            continue
        values = label["invoice"]
        invoice = _invoice(values)
        produced = _filtered(
            validate_invoice(
                invoice,
                known_invoices=known,
                document_id=relative_path,
                today=date(2026, 12, 14),
            ).codes()
        )
        expected = set(label["expected_validation_issues"])
        if expected != produced:
            disagreements.append(
                f"{relative_path}: expected={sorted(expected)}, produced={sorted(produced)}"
            )
        known.append(
            KnownInvoice(
                document_id=relative_path,
                supplier_name=invoice.supplier_name,
                invoice_number=invoice.invoice_number,
                total=invoice.total,
                invoice_date=invoice.invoice_date,
            )
        )

    assert not disagreements, "; ".join(disagreements)
