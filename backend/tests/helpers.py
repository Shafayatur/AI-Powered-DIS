"""Reusable synthetic API test data."""

from contextlib import contextmanager
from pathlib import Path

import pymupdf
from sqlalchemy.orm import Session

from app.extraction.schema import LlmField, LlmInvoiceExtraction, LlmLineItem

INVOICE_LINES = (
    "INVOICE #A-1001",
    "Date: 2026-12-01",
    "Supplier: Acme Ltd",
    "Customer: Beta Corp",
    "Widget 11 x 100.00 = 1,100.00",
    "Subtotal: 1,100.00",
    "Tax: 150.00",
    "Total: 1,250.00 USD",
)


def build_invoice_pdf(path: Path, *, supplier: str = "Acme Ltd") -> bytes:
    with pymupdf.open() as document:
        page = document.new_page(width=595, height=842)
        lines = list(INVOICE_LINES)
        lines[2] = f"Supplier: {supplier}"
        for index, line in enumerate(lines):
            page.insert_text((50, 55 + index * 28), line, fontsize=12)
        document.save(path)
    return path.read_bytes()


def fake_reply(*, total: str = "1,250.00", supplier: str = "Acme Ltd") -> str:
    values = {
        "invoice_number": ("A-1001", "INVOICE #A-1001"),
        "invoice_date": ("2026-12-01", "Date: 2026-12-01"),
        "supplier_name": (supplier, f"Supplier: {supplier}"),
        "customer_name": ("Beta Corp", "Customer: Beta Corp"),
        "subtotal": ("1,100.00", "Subtotal: 1,100.00"),
        "tax": ("150.00", "Tax: 150.00"),
        "total": (total, f"Total: {total} USD"),
        "currency": ("USD", "USD"),
    }
    extraction = LlmInvoiceExtraction(
        **{
            name: LlmField(value=value, certainty="high", evidence=evidence)
            for name, (value, evidence) in values.items()
        },
        line_items=[
            LlmLineItem(
                description="Widget",
                quantity="11",
                unit_price="100.00",
                amount="1,100.00",
            )
        ],
    )
    return extraction.model_dump_json()


def session_factory_for(db_engine):
    @contextmanager
    def factory():
        session = Session(db_engine, expire_on_commit=False)
        try:
            yield session
            session.commit()
        except Exception:
            session.rollback()
            raise
        finally:
            session.close()

    return factory
