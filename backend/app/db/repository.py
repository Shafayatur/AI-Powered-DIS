"""Persistence operations for uploaded documents and processing jobs."""

import uuid
from datetime import datetime, timedelta, timezone
from typing import Any

from sqlalchemy import delete, func, select, update
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.errors import ProcessingError
from app.extraction.extractor import ExtractionRun
from app.extraction.schema import InvoiceExtraction
from app.processing.models import NormalizedDocument
from app.processing.upload import StoredFile
from app.validation.duplicates import normalize_invoice_number
from app.validation.models import KnownInvoice, ValidationResult
from app.db.models import (
    Document,
    DocumentEmbedding,
    DocumentPage,
    Extraction,
    Job,
    ProcessingEvent,
    ValidationIssueRow,
)


class DocumentNotFoundError(ProcessingError):
    def __init__(self, message: str = "The requested document was not found.") -> None:
        super().__init__("NOT_FOUND", message)


class ActiveJobExistsError(ProcessingError):
    def __init__(self, message: str = "An active job already exists for this document.") -> None:
        super().__init__("JOB_ALREADY_ACTIVE", message)


def _document_uuid(document_id: str | uuid.UUID) -> uuid.UUID:
    return document_id if isinstance(document_id, uuid.UUID) else uuid.UUID(document_id)


def _get_document(session: Session, document_id: str | uuid.UUID) -> Document:
    document = session.get(Document, _document_uuid(document_id))
    if document is None:
        raise DocumentNotFoundError()
    return document


def create_document(session: Session, stored: StoredFile) -> Document:
    document = Document(
        original_filename=stored.original_filename,
        stored_path=str(stored.stored_path),
        file_type=stored.file_type.value,
        extension=stored.extension,
        size_bytes=stored.size_bytes,
        sha256=stored.sha256,
        status="queued",
    )
    document.jobs.append(Job(status="queued"))
    document.events.append(
        ProcessingEvent(event_type="uploaded", message="File uploaded.")
    )
    session.add(document)
    session.flush()
    return document


def upsert_embedding(
    session: Session,
    document_id: str | uuid.UUID,
    extraction_id: str | uuid.UUID,
    model: str,
    card_text: str,
    vector: list[float],
) -> DocumentEmbedding:
    statement = insert(DocumentEmbedding).values(
        document_id=_document_uuid(document_id),
        extraction_id=_document_uuid(extraction_id),
        model=model,
        card_text=card_text,
        embedding=vector,
    )
    statement = statement.on_conflict_do_update(
        index_elements=[DocumentEmbedding.document_id],
        set_={
            "extraction_id": statement.excluded.extraction_id,
            "model": statement.excluded.model,
            "card_text": statement.excluded.card_text,
            "embedding": statement.excluded.embedding,
            "created_at": func.now(),
        },
    ).returning(DocumentEmbedding)
    return session.execute(statement).scalar_one()


def documents_needing_embeddings(
    session: Session,
    model: str,
    limit: int,
) -> list[uuid.UUID]:
    statement = (
        select(Document.id)
        .join(
            Extraction,
            (Extraction.document_id == Document.id)
            & Extraction.is_current.is_(True),
        )
        .outerjoin(
            DocumentEmbedding,
            (DocumentEmbedding.document_id == Document.id)
            & (DocumentEmbedding.extraction_id == Extraction.id)
            & (DocumentEmbedding.model == model),
        )
        .where(
            Document.status == "processed",
            DocumentEmbedding.document_id.is_(None),
        )
        .order_by(Document.created_at, Document.id)
        .limit(limit)
    )
    return list(session.scalars(statement).all())


def get_document(session: Session, document_id: str | uuid.UUID) -> Document:
    return _get_document(session, document_id)


def touch_job(
    session: Session,
    job_id: str | uuid.UUID,
    now: datetime | None = None,
) -> None:
    job = session.get(Job, _document_uuid(job_id))
    if job is not None and job.status == "running":
        job.locked_at = now or datetime.now(timezone.utc)


def add_event(
    session: Session,
    document_id: str | uuid.UUID,
    event_type: str,
    message: str | None = None,
    details: dict[str, Any] | None = None,
) -> ProcessingEvent:
    event = ProcessingEvent(
        document_id=_document_uuid(document_id),
        event_type=event_type,
        message=message,
        details=details or {},
        created_at=datetime.now(timezone.utc),
    )
    session.add(event)
    return event


def claim_next_job(
    session: Session,
    worker_id: str,
    *,
    stale_after_seconds: int = 900,
    now: datetime | None = None,
) -> Job | None:
    current_time = now or datetime.now(timezone.utc)
    stale_before = current_time - timedelta(seconds=stale_after_seconds)
    stale_jobs = session.scalars(
        select(Job)
        .where(Job.status == "running", Job.locked_at < stale_before)
        .with_for_update(skip_locked=True)
    ).all()

    for stale_job in stale_jobs:
        document = _get_document(session, stale_job.document_id)
        if stale_job.attempts >= stale_job.max_attempts:
            stale_job.status = "failed"
            stale_job.last_error = "Worker stopped before finishing"
            stale_job.locked_at = None
            stale_job.locked_by = None
            document.status = "failed"
            document.error_code = "WORKER_TIMEOUT"
            document.error_message = "Worker stopped before finishing"
        else:
            stale_job.status = "queued"
            stale_job.locked_at = None
            stale_job.locked_by = None
            document.status = "queued"
        add_event(
            session,
            document.id,
            "job_recovered",
            "A stale processing job was recovered.",
            {"attempts": str(stale_job.attempts), "status": stale_job.status},
        )

    session.flush()
    statement = (
        select(Job)
        .where(Job.status == "queued", Job.run_after <= current_time)
        .order_by(Job.run_after, Job.created_at)
        .limit(1)
        .with_for_update(skip_locked=True)
    )
    job = session.scalar(statement)
    if job is None:
        return None

    job.status = "running"
    job.locked_at = current_time
    job.locked_by = worker_id
    job.attempts += 1
    document = _get_document(session, job.document_id)
    document.status = "processing"
    document.attempts = job.attempts
    document.error_code = None
    document.error_message = None
    document.progress_stage = None
    document.progress_current = 0
    document.progress_total = 0
    add_event(
        session,
        document.id,
        "processing_started",
        "Document processing started.",
        {"attempt": str(job.attempts), "worker_id": worker_id},
    )
    session.flush()
    return job


def update_progress(
    session: Session,
    document_id: str | uuid.UUID,
    stage: str,
    current: int,
    total: int,
) -> None:
    document = _get_document(session, document_id)
    document.progress_stage = stage
    document.progress_current = current
    document.progress_total = total


def save_pages(
    session: Session,
    document: Document,
    normalized: NormalizedDocument,
) -> None:
    session.execute(
        delete(DocumentPage).where(DocumentPage.document_id == document.id)
    )
    session.flush()
    session.expire(document, ["pages"])
    document.pages.extend(
        DocumentPage(
            page_number=page.page_number,
            text=page.text,
            source=page.source.value,
            ocr_confidence=page.ocr_confidence,
            warnings=list(page.warnings),
        )
        for page in normalized.pages
    )
    document.page_count = normalized.page_count
    session.flush()


def known_invoices_for(
    session: Session,
    invoice_number: str | None,
    exclude_document_id: str | uuid.UUID | None = None,
) -> list[KnownInvoice]:
    normalized_number = normalize_invoice_number(invoice_number)
    if not normalized_number:
        return []

    # This comparison scales with an expression index on the normalized invoice number.
    normalized_column = func.lower(
        func.regexp_replace(
            Extraction.invoice_number,
            "[^[:alnum:]]",
            "",
            "g",
        )
    )
    statement = (
        select(Extraction, Document.id)
        .join(Document, Document.id == Extraction.document_id)
        .where(
            Extraction.is_current.is_(True),
            Document.status == "processed",
            normalized_column == normalized_number,
        )
        .order_by(Extraction.created_at)
        .limit(50)
    )
    if exclude_document_id is not None:
        statement = statement.where(
            Document.id != _document_uuid(exclude_document_id)
        )

    return [
        KnownInvoice(
            document_id=str(document_id),
            supplier_name=extraction.supplier_name,
            invoice_number=extraction.invoice_number,
            total=extraction.total,
            invoice_date=extraction.invoice_date,
        )
        for extraction, document_id in session.execute(statement)
    ]


def save_extraction(
    session: Session,
    document: Document,
    invoice: InvoiceExtraction,
    validation: ValidationResult,
    *,
    source: str,
    run: ExtractionRun | None = None,
    update_review_state: bool = True,
) -> Extraction:
    session.execute(
        update(Extraction)
        .where(
            Extraction.document_id == document.id,
            Extraction.is_current.is_(True),
        )
        .values(is_current=False)
    )
    session.flush()

    previous_version = session.scalar(
        select(func.max(Extraction.version)).where(
            Extraction.document_id == document.id
        )
    )
    extraction = Extraction(
        document_id=document.id,
        version=(previous_version or 0) + 1,
        is_current=True,
        source=source,
        result=invoice.model_dump(mode="json"),
        invoice_number=invoice.invoice_number,
        invoice_date=invoice.invoice_date,
        supplier_name=invoice.supplier_name,
        customer_name=invoice.customer_name,
        subtotal=invoice.subtotal,
        tax=invoice.tax,
        total=invoice.total,
        currency=invoice.currency,
        model_name=invoice.model_name,
        prompt_version=invoice.prompt_version,
        llm_calls=run.llm_calls if run is not None else 0,
        input_tokens=run.input_tokens if run is not None else None,
        output_tokens=run.output_tokens if run is not None else None,
    )
    session.add(extraction)
    session.flush()

    session.add_all(
        ValidationIssueRow(
            document_id=document.id,
            extraction_id=extraction.id,
            code=issue.code,
            severity=issue.severity,
            field=issue.field,
            message=issue.message,
            details=dict(issue.details),
        )
        for issue in validation.issues
    )
    if update_review_state:
        document.review_state = "pending" if validation.needs_review else "not_required"
    session.flush()
    return extraction


def finish_job(job: Job, status: str, error: str | None = None) -> None:
    job.status = status
    job.last_error = error
    job.locked_at = None
    job.locked_by = None


def schedule_retry(
    session: Session,
    job: Job,
    delay_seconds: int,
    error: str,
    *,
    now: datetime | None = None,
) -> None:
    current_time = now or datetime.now(timezone.utc)
    job.status = "queued"
    job.run_after = current_time + timedelta(seconds=delay_seconds)
    job.last_error = error
    job.locked_at = None
    job.locked_by = None
    document = _get_document(session, job.document_id)
    document.status = "queued"
    document.error_message = f"Waiting to retry: {error}"
    add_event(
        session,
        document.id,
        "retry_scheduled",
        "Processing retry scheduled.",
        {"delay_seconds": str(delay_seconds), "error": error},
    )


def mark_document_failed(
    session: Session,
    document: Document,
    code: str,
    message: str,
) -> None:
    document.status = "failed"
    document.error_code = code
    document.error_message = message[:500]
    document.processed_at = None
    add_event(
        session,
        document.id,
        "failed",
        "Document processing failed.",
        {"code": code},
    )


def requeue_document(
    session: Session,
    document_id: str | uuid.UUID,
    *,
    force: bool = False,
) -> Job:
    document = _get_document(session, document_id)
    allowed = document.status == "failed" or (
        force and document.status == "processed"
    )
    if not allowed:
        raise ProcessingError(
            "INVALID_STATE",
            "Only failed documents can be requeued unless force is enabled for processed documents.",
        )

    active_job = session.scalar(
        select(Job.id).where(
            Job.document_id == document.id,
            Job.status.in_(("queued", "running")),
        )
    )
    if active_job is not None:
        raise ActiveJobExistsError()

    job = Job(document_id=document.id, status="queued")
    try:
        with session.begin_nested():
            session.add(job)
            session.flush()
    except IntegrityError as error:
        raise ActiveJobExistsError() from error

    document.status = "queued"
    document.error_code = None
    document.error_message = None
    document.progress_stage = None
    document.progress_current = 0
    document.progress_total = 0
    add_event(session, document.id, "reprocess_requested", "Reprocessing requested.")
    session.flush()
    return job
