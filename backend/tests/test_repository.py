import hashlib
import uuid
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal
from pathlib import Path

import pytest
from sqlalchemy import func, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.db.models import (
    Document,
    DocumentPage,
    Extraction,
    Job,
    ProcessingEvent,
    ValidationIssueRow,
)
from app.db.repository import (
    ActiveJobExistsError,
    DocumentNotFoundError,
    add_event,
    claim_next_job,
    create_document,
    get_document,
    known_invoices_for,
    mark_document_failed,
    requeue_document,
    save_extraction,
    save_pages,
    touch_job,
)
from app.errors import ProcessingError
from app.extraction.extractor import ExtractionRun
from app.extraction.schema import InvoiceExtraction, LlmInvoiceExtraction, LineItem
from app.processing.models import FileType, NormalizedDocument, Page, PageSource
from app.processing.upload import StoredFile
from app.validation.models import ValidationIssue, ValidationResult

pytestmark = pytest.mark.db


def stored_file(path: Path, filename: str = "invoice.pdf") -> StoredFile:
    content = b"synthetic upload"
    path.write_bytes(content)
    return StoredFile(
        file_id=uuid.uuid4().hex,
        stored_path=path,
        original_filename=filename,
        file_type=FileType.pdf,
        extension="pdf",
        size_bytes=len(content),
        sha256=hashlib.sha256(content).hexdigest(),
    )


def add_document(session: Session, path: Path, *, status: str = "queued") -> Document:
    document = create_document(session, stored_file(path))
    document.status = status
    session.flush()
    return document


def make_invoice(total: str = "1250.00") -> InvoiceExtraction:
    return InvoiceExtraction(
        invoice_number="INV-001",
        invoice_date=date(2026, 12, 1),
        supplier_name="Acme Ltd",
        customer_name="Beta Corp",
        subtotal=Decimal("1100.00"),
        tax=Decimal("150.00"),
        total=Decimal(total),
        currency="USD",
        line_items=[
            LineItem(
                description="Widget",
                quantity=Decimal("11"),
                unit_price=Decimal("100.00"),
                amount=Decimal("1100.00"),
            )
        ],
    )


def valid_result() -> ValidationResult:
    return ValidationResult()


def test_create_document_adds_job_and_uploaded_event(db_session: Session, tmp_path: Path) -> None:
    document = create_document(db_session, stored_file(tmp_path / "input.pdf"))
    db_session.flush()

    assert document.status == "queued"
    assert document.jobs[0].status == "queued"
    assert [event.event_type for event in document.events] == ["uploaded"]
    assert document.file_type == "pdf"
    assert document.sha256 == hashlib.sha256(b"synthetic upload").hexdigest()


def test_claims_oldest_available_job_and_skips_future(
    db_session: Session,
    tmp_path: Path,
) -> None:
    now = datetime(2026, 12, 15, 12, tzinfo=timezone.utc)
    earlier = add_document(db_session, tmp_path / "first.pdf")
    later = add_document(db_session, tmp_path / "second.pdf")
    earlier_job = earlier.jobs[0]
    later_job = later.jobs[0]
    earlier_job.run_after = now - timedelta(minutes=2)
    earlier_job.created_at = now - timedelta(minutes=2)
    later_job.run_after = now - timedelta(minutes=1)
    later_job.created_at = now - timedelta(minutes=1)
    future = add_document(db_session, tmp_path / "future.pdf")
    future.jobs[0].run_after = now + timedelta(minutes=1)
    db_session.flush()

    claimed = claim_next_job(db_session, "worker-a", now=now)
    assert claimed is not None
    assert claimed.id == earlier_job.id
    assert claimed.status == "running"
    assert claimed.attempts == 1
    assert claimed.locked_by == "worker-a"
    assert earlier.status == "processing"
    assert claim_next_job(db_session, "worker-b", now=now).id == later_job.id


def test_future_job_is_not_claimed(db_session: Session, tmp_path: Path) -> None:
    now = datetime(2026, 12, 15, tzinfo=timezone.utc)
    document = add_document(db_session, tmp_path / "future.pdf")
    document.jobs[0].run_after = now + timedelta(seconds=1)
    assert claim_next_job(db_session, "worker", now=now) is None


def test_concurrent_claims_use_skip_locked(db_engine, tmp_path: Path) -> None:
    with Session(db_engine, expire_on_commit=False) as setup:
        document = create_document(setup, stored_file(tmp_path / "locked.pdf"))
        setup.commit()
        job_id = document.jobs[0].id

    first = Session(db_engine, expire_on_commit=False)
    second = Session(db_engine, expire_on_commit=False)
    try:
        now = datetime.now(timezone.utc)
        first_job = claim_next_job(first, "first", now=now)
        second_job = claim_next_job(second, "second", now=now)
        assert first_job is not None and first_job.id == job_id
        assert second_job is None
        first.commit()
        second.rollback()
    finally:
        first.close()
        second.close()


def test_stale_job_recovery_requeues_or_fails(db_session: Session, tmp_path: Path) -> None:
    now = datetime(2026, 12, 15, tzinfo=timezone.utc)
    requeued_document = add_document(db_session, tmp_path / "recover.pdf")
    requeued_job = requeued_document.jobs[0]
    requeued_job.status = "running"
    requeued_job.locked_at = now - timedelta(hours=1)
    requeued_job.run_after = now + timedelta(minutes=1)
    requeued_job.attempts = 1
    requeued_document.status = "processing"

    failed_document = add_document(db_session, tmp_path / "exhausted.pdf")
    failed_job = failed_document.jobs[0]
    failed_job.status = "running"
    failed_job.locked_at = now - timedelta(hours=1)
    failed_job.run_after = now + timedelta(minutes=1)
    failed_job.attempts = failed_job.max_attempts
    failed_document.status = "processing"
    db_session.flush()

    assert claim_next_job(db_session, "worker", now=now) is None
    assert requeued_job.status == "queued"
    assert requeued_document.status == "queued"
    assert failed_job.status == "failed"
    assert failed_job.last_error == "Worker stopped before finishing"
    assert failed_document.error_code == "WORKER_TIMEOUT"
    assert {
        event.event_type
        for event in db_session.scalars(select(ProcessingEvent))
    } >= {"job_recovered"}


def test_touch_job_prevents_recovery_and_untouched_stale_job_is_recovered(
    db_session: Session,
    tmp_path: Path,
) -> None:
    now = datetime(2026, 12, 15, 12, tzinfo=timezone.utc)
    touched_document = add_document(db_session, tmp_path / "touched.pdf")
    touched_job = touched_document.jobs[0]
    touched_job.status = "running"
    touched_job.locked_at = now - timedelta(minutes=20)
    touched_job.run_after = now + timedelta(minutes=5)
    touched_job.attempts = 1
    touched_document.status = "processing"
    touch_job(db_session, touched_job.id, now=now)

    stale_document = add_document(db_session, tmp_path / "untouched.pdf")
    stale_job = stale_document.jobs[0]
    stale_job.status = "running"
    stale_job.locked_at = now - timedelta(minutes=20)
    stale_job.run_after = now + timedelta(minutes=5)
    stale_job.attempts = 1
    stale_document.status = "processing"
    db_session.flush()

    assert claim_next_job(
        db_session,
        "heartbeat-test",
        stale_after_seconds=900,
        now=now + timedelta(minutes=1),
    ) is None
    assert touched_job.status == "running"
    assert touched_job.locked_at == now
    assert stale_job.status == "queued"


def test_touch_job_leaves_non_running_jobs_unchanged(
    db_session: Session,
    tmp_path: Path,
) -> None:
    now = datetime(2026, 12, 15, 12, tzinfo=timezone.utc)
    old_lock = now - timedelta(minutes=20)
    queued = add_document(db_session, tmp_path / "queued-touch.pdf")
    queued_job = queued.jobs[0]
    queued_job.locked_at = old_lock

    finished = add_document(db_session, tmp_path / "finished-touch.pdf")
    finished_job = finished.jobs[0]
    finished_job.status = "succeeded"
    finished_job.locked_at = old_lock
    db_session.flush()

    touch_job(db_session, queued_job.id, now=now)
    touch_job(db_session, finished_job.id, now=now)

    assert queued_job.locked_at == old_lock
    assert finished_job.locked_at == old_lock


def test_save_pages_replaces_existing_pages(db_session: Session, tmp_path: Path) -> None:
    document = add_document(db_session, tmp_path / "pages.pdf")
    document.pages.append(DocumentPage(page_number=1, text="old", source="text"))
    normalized = NormalizedDocument(
        filename="pages.pdf",
        file_type=FileType.pdf,
        pages=[
            Page(page_number=1, text="new text", source=PageSource.text),
            Page(
                page_number=2,
                text="ocr text",
                source=PageSource.ocr,
                ocr_confidence=0.9,
                warnings=["review"],
            ),
        ],
    )
    db_session.flush()
    save_pages(db_session, document, normalized)
    assert document.page_count == 2
    assert [page.text for page in document.pages] == ["new text", "ocr text"]
    assert document.pages[1].warnings == ["review"]


def test_save_extraction_versions_review_state_and_issue_rows(
    db_session: Session,
    tmp_path: Path,
) -> None:
    document = add_document(db_session, tmp_path / "extract.pdf")
    issue = ValidationIssue(
        code="missing_field:tax",
        severity="warning",
        field="tax",
        message="Tax is missing.",
        details={"raw": ""},
    )
    validation = ValidationResult(issues=[issue])
    run = ExtractionRun(
        extraction=LlmInvoiceExtraction(),
        model="fake",
        prompt_version="extract-v1",
        chunks=1,
        llm_calls=1,
        input_tokens=12,
        output_tokens=6,
        warnings=[],
    )
    first = save_extraction(
        db_session,
        document,
        make_invoice(),
        validation,
        source="llm",
        run=run,
    )
    assert first.version == 1
    assert first.total == Decimal("1250.00")
    assert document.review_state == "pending"

    document.review_state = "reviewed"
    second = save_extraction(
        db_session,
        document,
        make_invoice("1250.00"),
        valid_result(),
        source="manual",
        update_review_state=False,
    )
    current = list(
        db_session.scalars(
            select(Extraction).where(
                Extraction.document_id == document.id,
                Extraction.is_current.is_(True),
            )
        )
    )
    issues = list(
        db_session.scalars(
            select(ValidationIssueRow).where(
                ValidationIssueRow.extraction_id == first.id
            )
        )
    )
    assert second.version == 2
    assert len(current) == 1 and current[0].id == second.id
    assert document.review_state == "reviewed"
    assert len(issues) == 1 and issues[0].code == "missing_field:tax"
    assert first.result["total"] == "1250.00"


def test_known_invoices_filters_current_processed_and_normalized(
    db_session: Session,
    tmp_path: Path,
) -> None:
    matched = add_document(db_session, tmp_path / "known.pdf", status="processed")
    old = save_extraction(
        db_session,
        matched,
        make_invoice(),
        valid_result(),
        source="llm",
    )
    save_extraction(
        db_session,
        matched,
        make_invoice(),
        valid_result(),
        source="manual",
    )
    old.is_current = False
    current = db_session.scalar(
        select(Extraction).where(
            Extraction.document_id == matched.id,
            Extraction.is_current.is_(True),
        )
    )
    assert current is not None
    current.invoice_number = "inv 001"

    unprocessed = add_document(db_session, tmp_path / "pending.pdf")
    save_extraction(
        db_session,
        unprocessed,
        make_invoice(),
        valid_result(),
        source="llm",
    )
    db_session.flush()

    found = known_invoices_for(db_session, "INV-001")
    assert [row.document_id for row in found] == [str(matched.id)]
    assert known_invoices_for(db_session, "INV-001", exclude_document_id=matched.id) == []
    assert known_invoices_for(db_session, None) == []
    assert known_invoices_for(db_session, "---") == []


def test_requeue_states_and_existing_extractions(
    db_session: Session,
    tmp_path: Path,
) -> None:
    document = add_document(db_session, tmp_path / "requeue.pdf", status="failed")
    document.jobs[0].status = "failed"
    save_extraction(
        db_session,
        document,
        make_invoice(),
        valid_result(),
        source="llm",
    )
    job = requeue_document(db_session, document.id)
    assert job.status == "queued"
    assert document.status == "queued"
    assert db_session.scalar(
        select(func.count()).select_from(Extraction)
    ) == 1


def test_requeue_active_invalid_state_force_and_missing(
    db_session: Session,
    tmp_path: Path,
) -> None:
    failed = add_document(db_session, tmp_path / "active.pdf", status="failed")
    with pytest.raises(ActiveJobExistsError):
        requeue_document(db_session, failed.id)

    processing = add_document(db_session, tmp_path / "processing.pdf", status="processing")
    with pytest.raises(ProcessingError) as invalid:
        requeue_document(db_session, processing.id)
    assert invalid.value.code == "INVALID_STATE"

    processed = add_document(db_session, tmp_path / "processed.pdf", status="processed")
    processed.jobs[0].status = "succeeded"
    with pytest.raises(ProcessingError):
        requeue_document(db_session, processed.id)
    forced = requeue_document(db_session, processed.id, force=True)
    assert forced.status == "queued"

    with pytest.raises(DocumentNotFoundError):
        get_document(db_session, uuid.uuid4())
