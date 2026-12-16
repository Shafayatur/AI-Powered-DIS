"""Fixtures for search tests backed by the PostgreSQL models."""

from datetime import date
from decimal import Decimal
from uuid import uuid4

from sqlalchemy.orm import Session

from app.db.models import (
    Document,
    DocumentPage,
    Extraction,
    ValidationIssueRow,
)
from app.db.repository import upsert_embedding
from app.search.embedder import Embedder


def add_search_document(
    session: Session,
    embedder: Embedder,
    *,
    filename: str = "invoice.pdf",
    text: str = "",
    supplier: str | None = "Northstar",
    invoice_number: str | None = "INV-001",
    customer: str | None = "Acme",
    status: str = "processed",
    review_state: str = "not_required",
    invoice_date: date | None = date(2026, 1, 15),
    total: Decimal | None = Decimal("125.00"),
    currency: str | None = "USD",
    issue_code: str | None = None,
    embedding_text: str | None = None,
    embedding_vector: list[float] | None = None,
    is_current: bool = True,
    add_embedding: bool = True,
) -> tuple[Document, Extraction]:
    document = Document(
        original_filename=filename,
        stored_path=f"/tmp/{uuid4()}-{filename}",
        file_type="pdf",
        extension=".pdf",
        size_bytes=1,
        sha256=uuid4().hex + uuid4().hex[:32],
        status=status,
        review_state=review_state,
        page_count=1,
    )
    session.add(document)
    session.flush()
    extraction = Extraction(
        document_id=document.id,
        version=1,
        is_current=is_current,
        source="llm",
        result={},
        invoice_number=invoice_number,
        invoice_date=invoice_date,
        supplier_name=supplier,
        customer_name=customer,
        subtotal=total,
        total=total,
        currency=currency,
    )
    session.add(extraction)
    session.flush()
    if text:
        session.add(
            DocumentPage(
                document_id=document.id,
                page_number=1,
                text=text,
                source="text",
                warnings=[],
            )
        )
    if issue_code:
        session.add(
            ValidationIssueRow(
                document_id=document.id,
                extraction_id=extraction.id,
                code=issue_code,
                severity="warning",
                message="Search test issue.",
                details={},
            )
        )
    if add_embedding:
        vector = (
            embedding_vector
            if embedding_vector is not None
            else embedder.embed_query(embedding_text or text or "default invoice")
        )
        upsert_embedding(
            session,
            document.id,
            extraction.id,
            embedder.name,
            "search card",
            vector,
        )
    session.flush()
    return document, extraction
