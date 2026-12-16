"""Document upload, search, review, and read endpoints."""

from collections.abc import Sequence
from datetime import date
from decimal import Decimal
import logging
from pathlib import Path
from typing import Literal
from uuid import UUID

from fastapi import APIRouter, Depends, File, Query, UploadFile
from fastapi.responses import FileResponse
from sqlalchemy import and_, case, func, select
from sqlalchemy.orm import Session

from app.api.deps import (
    embedder_dependency,
    require_api_key,
    session_dependency,
    settings_dependency,
)
from app.api.schemas import (
    CorrectionRequest,
    DocumentDetail,
    DocumentList,
    DocumentSummary,
    EventOut,
    ExtractionOut,
    ExtractionVersionOut,
    InvoiceBrief,
    IssueCounts,
    IssueOut,
    PageOut,
    ReprocessRequest,
    ReprocessResponse,
    StatusResponse,
    UploadItemResult,
    UploadResponse,
)
from app.config import Settings
from app.db import repository
from app.db.models import (
    Document,
    DocumentPage,
    Extraction,
    Job,
    ProcessingEvent,
    ValidationIssueRow,
)
from app.db.repository import ActiveJobExistsError
from app.errors import ProcessingError
from app.extraction.schema import InvoiceExtraction
from app.processing.models import FileType, NormalizedDocument, Page, PageSource
from app.processing.upload import save_upload
from app.search.cards import build_document_card
from app.search.embedder import Embedder
from app.search.service import (
    SearchFilters,
    build_filter_conditions,
    field_query_matches,
)
from app.services.corrections import apply_corrections
from app.validation.validator import validate_invoice

router = APIRouter(
    prefix="/documents",
    tags=["documents"],
    dependencies=[Depends(require_api_key)],
)

logger = logging.getLogger(__name__)


def _not_found() -> ProcessingError:
    return ProcessingError("NOT_FOUND", "The requested document was not found.")


def _load_document(session: Session, document_id: UUID) -> Document:
    document = session.get(Document, document_id)
    if document is None:
        raise _not_found()
    return document


def _current_extraction(session: Session, document_id: UUID) -> Extraction | None:
    return session.scalar(
        select(Extraction).where(
            Extraction.document_id == document_id,
            Extraction.is_current.is_(True),
        )
    )


def _issue_counts(session: Session, extraction_id: UUID | None) -> IssueCounts:
    if extraction_id is None:
        return IssueCounts()
    rows = session.execute(
        select(ValidationIssueRow.severity, func.count())
        .where(ValidationIssueRow.extraction_id == extraction_id)
        .group_by(ValidationIssueRow.severity)
    ).all()
    counts = {severity: count for severity, count in rows}
    return IssueCounts(
        error=counts.get("error", 0),
        warning=counts.get("warning", 0),
        info=counts.get("info", 0),
    )


def _invoice_brief(extraction: Extraction | None) -> InvoiceBrief | None:
    if extraction is None:
        return None
    return InvoiceBrief(
        invoice_number=extraction.invoice_number,
        invoice_date=extraction.invoice_date,
        supplier_name=extraction.supplier_name,
        customer_name=extraction.customer_name,
        total=extraction.total,
        currency=extraction.currency,
    )


def _summary(
    document: Document,
    extraction: Extraction | None,
    counts: IssueCounts,
) -> DocumentSummary:
    return DocumentSummary(
        id=document.id,
        original_filename=document.original_filename,
        file_type=document.file_type,
        size_bytes=document.size_bytes,
        status=document.status,
        review_state=document.review_state,
        error_code=document.error_code,
        error_message=document.error_message,
        page_count=document.page_count,
        attempts=document.attempts,
        created_at=document.created_at,
        processed_at=document.processed_at,
        invoice=_invoice_brief(extraction),
        issue_counts=counts,
    )


def _extraction_out(extraction: Extraction) -> ExtractionOut:
    return ExtractionOut(
        id=extraction.id,
        version=extraction.version,
        source=extraction.source,
        is_current=extraction.is_current,
        created_at=extraction.created_at,
        model_name=extraction.model_name,
        prompt_version=extraction.prompt_version,
        llm_calls=extraction.llm_calls,
        input_tokens=extraction.input_tokens,
        output_tokens=extraction.output_tokens,
        result=extraction.result,
    )


def _document_detail(session: Session, document: Document) -> DocumentDetail:
    extraction = _current_extraction(session, document.id)
    issues: Sequence[ValidationIssueRow] = ()
    if extraction is not None:
        issues = session.scalars(
            select(ValidationIssueRow)
            .where(ValidationIssueRow.extraction_id == extraction.id)
            .order_by(ValidationIssueRow.created_at, ValidationIssueRow.id)
        ).all()
    summary = _summary(document, extraction, _issue_counts(
        session, extraction.id if extraction else None
    ))
    return DocumentDetail(
        **summary.model_dump(),
        progress_stage=document.progress_stage,
        progress_current=document.progress_current,
        progress_total=document.progress_total,
        extraction=_extraction_out(extraction) if extraction is not None else None,
        issues=[
            IssueOut(
                id=issue.id,
                code=issue.code,
                severity=issue.severity,
                field=issue.field,
                message=issue.message,
                details=issue.details,
                created_at=issue.created_at,
            )
            for issue in issues
        ],
    )


@router.post(
    "",
    response_model=UploadResponse,
    status_code=202,
    summary="Upload documents",
)
def upload_documents(
    files: list[UploadFile] = File(...),
    settings: Settings = Depends(settings_dependency),
    session: Session = Depends(session_dependency),
) -> UploadResponse:
    if len(files) > settings.max_files_per_request:
        raise ProcessingError(
            "TOO_MANY_FILES",
            f"A maximum of {settings.max_files_per_request} files may be uploaded at once.",
        )

    results: list[UploadItemResult] = []
    stored_paths: list[Path] = []
    try:
        for uploaded in files:
            filename = uploaded.filename or "upload"
            try:
                stored = save_upload(
                    uploaded.file,
                    filename,
                    upload_dir=settings.upload_dir,
                    max_bytes=settings.max_upload_bytes,
                )
            except ProcessingError as error:
                results.append(
                    UploadItemResult(
                        filename=filename,
                        id=None,
                        status=None,
                        error=error.to_dict(),
                    )
                )
                continue

            stored_paths.append(stored.stored_path)
            same_content = session.scalars(
                select(Document.id)
                .where(Document.sha256 == stored.sha256)
                .order_by(Document.created_at)
                .limit(5)
            ).all()
            with session.begin_nested():
                document = repository.create_document(session, stored)
                session.flush()
            results.append(
                UploadItemResult(
                    filename=stored.original_filename,
                    id=document.id,
                    status=document.status,
                    error=None,
                    same_content_as=list(same_content),
                )
            )
        session.commit()
    except Exception:
        for stored_path in stored_paths:
            stored_path.unlink(missing_ok=True)
        raise

    response = UploadResponse(items=results)
    if not any(item.id is not None for item in results):
        from fastapi.responses import JSONResponse

        return JSONResponse(  # type: ignore[return-value]
            status_code=400,
            content=response.model_dump(mode="json"),
        )
    return response


@router.get(
    "",
    response_model=DocumentList,
    summary="List and filter documents",
)
def list_documents(
    status: str | None = None,
    review_state: str | None = None,
    q: str | None = None,
    supplier: str | None = None,
    invoice_number: str | None = None,
    currency: str | None = None,
    date_from: date | None = None,
    date_to: date | None = None,
    min_total: Decimal | None = Query(default=None),
    max_total: Decimal | None = Query(default=None),
    issue_code: str | None = None,
    sort: Literal[
        "created_at", "invoice_date", "total", "supplier_name", "original_filename"
    ] = "created_at",
    order: Literal["asc", "desc"] = "desc",
    limit: int = Query(default=25, ge=1, le=100),
    offset: int = Query(default=0, ge=0),
    _settings: Settings = Depends(settings_dependency),
    session: Session = Depends(session_dependency),
) -> DocumentList:
    issue_counts = (
        select(
            ValidationIssueRow.extraction_id.label("extraction_id"),
            func.count(case((ValidationIssueRow.severity == "error", 1))).label("errors"),
            func.count(case((ValidationIssueRow.severity == "warning", 1))).label("warnings"),
            func.count(case((ValidationIssueRow.severity == "info", 1))).label("infos"),
        )
        .group_by(ValidationIssueRow.extraction_id)
        .subquery()
    )
    conditions = build_filter_conditions(
        SearchFilters(
            status=status,
            review_state=review_state,
            supplier=supplier,
            invoice_number=invoice_number,
            currency=currency,
            date_from=date_from,
            date_to=date_to,
            min_total=min_total,
            max_total=max_total,
            issue_code=issue_code,
        )
    )
    if q:
        conditions.append(field_query_matches(q))

    join_current = and_(
        Extraction.document_id == Document.id,
        Extraction.is_current.is_(True),
    )
    order_columns = {
        "created_at": Document.created_at,
        "invoice_date": Extraction.invoice_date,
        "total": Extraction.total,
        "supplier_name": Extraction.supplier_name,
        "original_filename": Document.original_filename,
    }
    ordering = order_columns[sort].asc() if order == "asc" else order_columns[sort].desc()
    page_statement = (
        select(
            Document,
            Extraction,
            func.coalesce(issue_counts.c.errors, 0),
            func.coalesce(issue_counts.c.warnings, 0),
            func.coalesce(issue_counts.c.infos, 0),
        )
        .outerjoin(Extraction, join_current)
        .outerjoin(issue_counts, issue_counts.c.extraction_id == Extraction.id)
        .where(*conditions)
        .order_by(ordering.nulls_last(), Document.id)
        .limit(limit)
        .offset(offset)
    )
    page_rows = session.execute(page_statement).all()

    count_statement = (
        select(func.count(func.distinct(Document.id)))
        .select_from(Document)
        .outerjoin(Extraction, join_current)
        .where(*conditions)
    )
    total = session.scalar(count_statement) or 0
    items = [
        _summary(
            document,
            extraction,
            IssueCounts(error=errors, warning=warnings, info=infos),
        )
        for document, extraction, errors, warnings, infos in page_rows
    ]
    return DocumentList(items=items, total=total, limit=limit, offset=offset)


@router.get(
    "/{document_id}",
    response_model=DocumentDetail,
    summary="Get document details",
)
def get_document_detail(
    document_id: UUID,
    session: Session = Depends(session_dependency),
) -> DocumentDetail:
    return _document_detail(session, _load_document(session, document_id))


@router.get(
    "/{document_id}/status",
    response_model=StatusResponse,
    summary="Get document processing status",
)
def get_document_status(
    document_id: UUID,
    session: Session = Depends(session_dependency),
) -> StatusResponse:
    document = _load_document(session, document_id)
    return StatusResponse(
        status=document.status,
        review_state=document.review_state,
        progress_stage=document.progress_stage,
        progress_current=document.progress_current,
        progress_total=document.progress_total,
        error_code=document.error_code,
        error_message=document.error_message,
        attempts=document.attempts,
        updated_at=document.updated_at,
    )


@router.get(
    "/{document_id}/text",
    response_model=list[PageOut],
    summary="Get extracted document text",
)
def get_document_text(
    document_id: UUID,
    session: Session = Depends(session_dependency),
) -> list[PageOut]:
    _load_document(session, document_id)
    pages = session.scalars(
        select(DocumentPage)
        .where(DocumentPage.document_id == document_id)
        .order_by(DocumentPage.page_number)
    ).all()
    return [
        PageOut(
            page_number=page.page_number,
            source=page.source,
            ocr_confidence=page.ocr_confidence,
            warnings=page.warnings,
            text=page.text,
        )
        for page in pages
    ]


@router.get(
    "/{document_id}/events",
    response_model=list[EventOut],
    summary="Get document processing events",
)
def get_document_events(
    document_id: UUID,
    session: Session = Depends(session_dependency),
) -> list[EventOut]:
    _load_document(session, document_id)
    events = session.scalars(
        select(ProcessingEvent)
        .where(ProcessingEvent.document_id == document_id)
        .order_by(ProcessingEvent.created_at, ProcessingEvent.id)
    ).all()
    return [
        EventOut(
            id=event.id,
            event_type=event.event_type,
            message=event.message,
            details=event.details,
            created_at=event.created_at,
        )
        for event in events
    ]


@router.get(
    "/{document_id}/extractions",
    response_model=list[ExtractionVersionOut],
    summary="List extraction versions",
)
def get_extraction_history(
    document_id: UUID,
    session: Session = Depends(session_dependency),
) -> list[ExtractionVersionOut]:
    _load_document(session, document_id)
    extractions = session.scalars(
        select(Extraction)
        .where(Extraction.document_id == document_id)
        .order_by(Extraction.version.desc())
    ).all()
    return [
        ExtractionVersionOut(
            id=extraction.id,
            version=extraction.version,
            source=extraction.source,
            is_current=extraction.is_current,
            created_at=extraction.created_at,
            model_name=extraction.model_name,
            prompt_version=extraction.prompt_version,
            llm_calls=extraction.llm_calls,
            input_tokens=extraction.input_tokens,
            output_tokens=extraction.output_tokens,
        )
        for extraction in extractions
    ]


@router.get(
    "/{document_id}/file",
    response_class=FileResponse,
    response_model=None,
    summary="Download the original document",
)
def get_original_file(
    document_id: UUID,
    settings: Settings = Depends(settings_dependency),
    session: Session = Depends(session_dependency),
) -> FileResponse:
    document = _load_document(session, document_id)
    root = settings.upload_dir.resolve()
    try:
        path = Path(document.stored_path).resolve(strict=True)
        path.relative_to(root)
    except (OSError, ValueError):
        raise _not_found() from None
    if not path.is_file():
        raise _not_found()
    media_types = {
        "pdf": "application/pdf",
        "jpg": "image/jpeg",
        "png": "image/png",
        "tiff": "image/tiff",
        "xlsx": "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        "xls": "application/vnd.ms-excel",
        "csv": "text/csv",
    }
    media_type = media_types.get(document.extension.lower())
    if media_type is None:
        raise _not_found()
    inline = document.extension.lower() in {"pdf", "jpg", "png", "tiff"}
    return FileResponse(
        path,
        media_type=media_type,
        filename=document.original_filename,
        content_disposition_type="inline" if inline else "attachment",
        headers={"X-Content-Type-Options": "nosniff"},
    )


@router.patch(
    "/{document_id}/fields",
    response_model=DocumentDetail,
    summary="Correct extracted invoice fields",
)
def correct_document_fields(
    document_id: UUID,
    request: CorrectionRequest,
    session: Session = Depends(session_dependency),
    embedder: Embedder | None = Depends(embedder_dependency),
) -> DocumentDetail:
    document = _load_document(session, document_id)
    if document.status != "processed":
        raise ProcessingError(
            "INVALID_STATE",
            "Only processed documents can be corrected.",
        )
    extraction = _current_extraction(session, document.id)
    if extraction is None:
        raise ProcessingError(
            "INVALID_STATE",
            "The processed document has no current extraction.",
        )
    if request.expected_version != extraction.version:
        raise ProcessingError(
            "VERSION_CONFLICT",
            f"The current extraction version is {extraction.version}.",
        )

    current = InvoiceExtraction.model_validate(extraction.result)
    corrected, changed_fields = apply_corrections(current, request)
    if not changed_fields:
        raise ProcessingError("NO_CHANGES", "The correction contains no changes.")

    stored_pages = session.scalars(
        select(DocumentPage)
        .where(DocumentPage.document_id == document.id)
        .order_by(DocumentPage.page_number)
    ).all()
    normalized = NormalizedDocument(
        filename=document.original_filename,
        file_type=FileType(document.file_type),
        pages=[
            Page(
                page_number=page.page_number,
                text=page.text,
                source=PageSource(page.source),
                ocr_confidence=page.ocr_confidence,
                warnings=list(page.warnings),
            )
            for page in stored_pages
        ],
    )
    known = repository.known_invoices_for(
        session,
        corrected.invoice_number,
        exclude_document_id=document.id,
    )
    validation = validate_invoice(
        corrected,
        document=normalized,
        known_invoices=known,
        document_id=str(document.id),
    )
    saved_extraction = repository.save_extraction(
        session,
        document,
        corrected,
        validation,
        source="manual",
        update_review_state=False,
    )
    document.review_state = (
        "reviewed"
        if request.mark_reviewed
        else "pending"
        if validation.needs_review
        else "not_required"
    )
    repository.add_event(
        session,
        document.id,
        "manual_correction",
        "Invoice fields were corrected.",
        {
            "fields": ", ".join(changed_fields),
            "note": request.note or "",
        },
    )
    session.flush()
    session.commit()

    if embedder is not None:
        try:
            excerpt = "\n\n".join(page.text for page in stored_pages)[:600]
            card_text = build_document_card(corrected, excerpt)
            vector = embedder.embed_documents([card_text])[0]
            repository.upsert_embedding(
                session,
                document.id,
                saved_extraction.id,
                embedder.name,
                card_text,
                vector,
            )
            session.commit()
        except Exception as error:
            session.rollback()
            logger.warning(
                "Document embedding failed exception_type=%s",
                type(error).__name__,
            )
            try:
                repository.add_event(
                    session,
                    document.id,
                    "embedding_failed",
                    "Document search embedding could not be created.",
                    {"error": type(error).__name__},
                )
                session.commit()
            except Exception as event_error:
                session.rollback()
                logger.warning(
                    "Embedding failure event could not be stored exception_type=%s",
                    type(event_error).__name__,
                )

    return _document_detail(session, _load_document(session, document.id))


@router.post(
    "/{document_id}/review",
    response_model=DocumentDetail,
    summary="Mark a processed document as reviewed",
)
def mark_document_reviewed(
    document_id: UUID,
    session: Session = Depends(session_dependency),
) -> DocumentDetail:
    document = _load_document(session, document_id)
    if document.status != "processed":
        raise ProcessingError(
            "INVALID_STATE",
            "Only processed documents can be marked reviewed.",
        )
    document.review_state = "reviewed"
    repository.add_event(
        session,
        document.id,
        "marked_reviewed",
        "Document marked as reviewed.",
    )
    session.flush()
    session.commit()
    return _document_detail(session, document)


@router.post(
    "/{document_id}/reprocess",
    response_model=ReprocessResponse,
    status_code=202,
    summary="Requeue a document for processing",
)
def reprocess_document(
    document_id: UUID,
    request: ReprocessRequest | None = None,
    session: Session = Depends(session_dependency),
) -> ReprocessResponse:
    active_job = session.scalar(
        select(Job.id).where(
            Job.document_id == document_id,
            Job.status.in_(("queued", "running")),
        )
    )
    if active_job is not None:
        raise ActiveJobExistsError()
    job = repository.requeue_document(
        session,
        document_id,
        force=request.force if request is not None else False,
    )
    session.commit()
    return ReprocessResponse(
        document_id=job.document_id,
        job_id=job.id,
        status=job.status,
    )
