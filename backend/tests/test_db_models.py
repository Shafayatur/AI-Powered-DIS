from datetime import date
from decimal import Decimal

import pytest
from sqlalchemy import func, select, text
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.db.init_db import init_db
from app.db.models import (
    Document,
    DocumentEmbedding,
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
    document.embedding = DocumentEmbedding(
        extraction_id=extraction.id,
        model="fake-model",
        card_text="Invoice INV-1.",
        embedding=[0.0] * 383 + [1.0],
    )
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
        DocumentEmbedding,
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


def test_search_indexes_exist_in_pg_indexes(db_session: Session) -> None:
    indexes = dict(
        db_session.execute(
            text(
                """
                SELECT indexname, indexdef
                FROM pg_indexes
                WHERE schemaname = current_schema()
                  AND tablename IN ('document_pages', 'document_embeddings')
                """
            )
        ).all()
    )

    assert "ix_document_pages_text_search" in indexes
    assert "to_tsvector" in indexes["ix_document_pages_text_search"]
    assert "ix_document_embeddings_embedding_hnsw" in indexes
    assert "USING hnsw" in indexes["ix_document_embeddings_embedding_hnsw"]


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


def test_document_embedding_vector_round_trip_and_upsert(db_session: Session) -> None:
    from app.db.repository import upsert_embedding
    from app.search.fakes import FakeEmbedder

    document = new_document()
    db_session.add(document)
    db_session.flush()
    first_extraction = Extraction(
        document_id=document.id,
        version=1,
        is_current=True,
        source="llm",
        result={},
    )
    db_session.add(first_extraction)
    db_session.flush()
    vector = FakeEmbedder(dim=384).embed_query("invoice office chairs")
    first = upsert_embedding(
        db_session,
        document.id,
        first_extraction.id,
        "fake-model",
        "Invoice old card.",
        vector,
    )
    db_session.commit()
    first_document_embedding_id = first.document_id

    second_extraction = Extraction(
        document_id=document.id,
        version=2,
        is_current=True,
        source="manual",
        result={},
    )
    first_extraction.is_current = False
    db_session.add(second_extraction)
    db_session.flush()
    updated_vector = FakeEmbedder(dim=384).embed_query("invoice new total")
    second = upsert_embedding(
        db_session,
        document.id,
        second_extraction.id,
        "fake-model",
        "Invoice corrected card.",
        updated_vector,
    )
    db_session.commit()
    db_session.expire_all()

    stored = db_session.get(DocumentEmbedding, document.id)
    assert second.document_id == first_document_embedding_id
    assert stored is not None
    assert stored.extraction_id == second_extraction.id
    assert stored.card_text == "Invoice corrected card."
    assert len(stored.embedding) == 384
    assert all(
        actual == pytest.approx(expected)
        for actual, expected in zip(stored.embedding, updated_vector, strict=True)
    )


def test_documents_needing_embeddings_tracks_current_extraction(
    db_session: Session,
) -> None:
    from app.db.repository import documents_needing_embeddings, upsert_embedding
    from app.search.fakes import FakeEmbedder

    document = new_document()
    document.status = "processed"
    db_session.add(document)
    db_session.flush()
    extraction = Extraction(
        document_id=document.id,
        version=1,
        is_current=True,
        source="llm",
        result={},
    )
    db_session.add(extraction)
    db_session.flush()
    assert documents_needing_embeddings(db_session, "fake-model", 16) == [document.id]

    vector = FakeEmbedder(dim=384).embed_query("invoice")
    upsert_embedding(
        db_session,
        document.id,
        extraction.id,
        "fake-model",
        "Invoice card.",
        vector,
    )
    db_session.flush()
    assert documents_needing_embeddings(db_session, "fake-model", 16) == []
