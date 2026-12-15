from datetime import date
from decimal import Decimal

import pytest
from sqlalchemy import func, select, text
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.db.init_db import init_db
from app.db.models import (
    Document,
    DocumentPage,
    Extraction,
    Job,
    ProcessingEvent,
    ValidationIssueRow,
)
from app.extraction.schema import InvoiceExtraction, LineItem

pytestmark = pytest.mark.db


def new_document() -> Document:
    return Document(
        original_filename="invoice.pdf",
        stored_path="/tmp/invoice.pdf",
        file_type="pdf",
        extension=".pdf",
        size_bytes=1234,
        sha256="a" * 64,
    )


def test_document_relationships_and_delete_cascade(db_session: Session) -> None:
    document = new_document()
    extraction = Extraction(
        document_id=document.id,
        version=1,
        is_current=True,
        source="llm",
        result={},
    )
    document.pages.append(
        DocumentPage(page_number=1, text="Invoice content", source="text")
    )
    document.extractions.append(extraction)
    document.validation_issues.append(
        ValidationIssueRow(
            extraction=extraction,
            code="review",
            severity="warning",
            message="Needs review",
        )
    )
    document.events.append(
        ProcessingEvent(event_type="queued", message="Added to queue")
    )
    document.jobs.append(Job())
    db_session.add(document)
    db_session.commit()

    document_id = document.id
    db_session.delete(document)
    db_session.commit()

    for model in (
        DocumentPage,
        Extraction,
        ValidationIssueRow,
        ProcessingEvent,
        Job,
    ):
        assert db_session.scalar(
            select(func.count()).select_from(model)
        ) == 0
    assert db_session.get(Document, document_id) is None


def test_unique_document_page_number_is_enforced(db_session: Session) -> None:
    document = new_document()
    db_session.add(document)
    db_session.flush()
    db_session.add_all(
        [
            DocumentPage(
                document_id=document.id,
                page_number=1,
                text="first",
                source="text",
            ),
            DocumentPage(
                document_id=document.id,
                page_number=1,
                text="duplicate",
                source="text",
            ),
        ]
    )
    with pytest.raises(IntegrityError):
        db_session.flush()
    db_session.rollback()


def test_one_current_extraction_and_multiple_historical(db_session: Session) -> None:
    document = new_document()
    db_session.add(document)
    db_session.flush()
    db_session.add(
        Extraction(
            document_id=document.id,
            version=1,
            is_current=True,
            source="llm",
            result={},
        )
    )
    db_session.commit()

    db_session.add(
        Extraction(
            document_id=document.id,
            version=2,
            is_current=True,
            source="manual",
            result={},
        )
    )
    with pytest.raises(IntegrityError):
        db_session.flush()
    db_session.rollback()

    db_session.add_all(
        [
            Extraction(
                document_id=document.id,
                version=2,
                is_current=False,
                source="llm",
                result={},
            ),
            Extraction(
                document_id=document.id,
                version=3,
                is_current=False,
                source="manual",
                result={},
            ),
        ]
    )
    db_session.commit()
    assert db_session.scalar(
        select(func.count()).select_from(Extraction)
    ) == 3


def test_jsonb_and_numeric_round_trip(db_session: Session) -> None:
    extraction_model = InvoiceExtraction(
        invoice_number="INV-100",
        invoice_date=date(2026, 12, 14),
        supplier_name="Northstar Lantern Group",
        subtotal=Decimal("1250.00"),
        total=Decimal("1250.00"),
        line_items=[
            LineItem(
                description="Service",
                quantity=Decimal("2"),
                unit_price=Decimal("625.00"),
                amount=Decimal("1250.00"),
            )
        ],
    )
    document = new_document()
    db_session.add(document)
    db_session.flush()
    row = Extraction(
        document_id=document.id,
        version=1,
        is_current=True,
        source="llm",
        result=extraction_model.model_dump(mode="json"),
        invoice_number=extraction_model.invoice_number,
        invoice_date=extraction_model.invoice_date,
        supplier_name=extraction_model.supplier_name,
        subtotal=extraction_model.subtotal,
        total=extraction_model.total,
    )
    db_session.add(row)
    db_session.commit()
    db_session.expire_all()

    stored = db_session.get(Extraction, row.id)
    assert stored is not None
    assert stored.result["subtotal"] == "1250.00"
    assert stored.result["line_items"][0]["unit_price"] == "625.00"
    assert stored.subtotal == Decimal("1250.00")
    assert type(stored.subtotal) is Decimal


def test_vector_extension_exists(db_session: Session) -> None:
    extension = db_session.execute(
        text("SELECT extname FROM pg_extension WHERE extname = 'vector'")
    ).scalar_one_or_none()
    assert extension == "vector"


def test_init_db_is_idempotent(db_engine) -> None:
    init_db(db_engine)
    init_db(db_engine)


def test_only_one_active_job_per_document(db_session: Session) -> None:
    document = new_document()
    db_session.add(document)
    db_session.flush()
    first = Job(document_id=document.id, status="queued")
    db_session.add(first)
    db_session.commit()

    db_session.add(Job(document_id=document.id, status="running"))
    with pytest.raises(IntegrityError):
        db_session.flush()
    db_session.rollback()

    document = db_session.query(Document).one()
    first = db_session.query(Job).one()
    first.status = "succeeded"
    db_session.flush()
    db_session.add(Job(document_id=document.id, status="queued"))
    db_session.commit()
    assert db_session.query(Job).count() == 2
