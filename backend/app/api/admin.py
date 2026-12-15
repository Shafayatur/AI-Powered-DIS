"""Health, retry administration, and aggregate statistics endpoints."""

from decimal import Decimal

from fastapi import APIRouter, Depends
from fastapi.responses import JSONResponse
from sqlalchemy import func, select, text
from sqlalchemy.orm import Session

from app.api.deps import require_api_key, session_dependency
from app.api.schemas import (
    HealthResponse,
    ReprocessFailedRequest,
    ReprocessFailedResponse,
    StatsResponse,
)
from app.db import repository
from app.db.models import Document, Extraction
from app.db.repository import ActiveJobExistsError

router = APIRouter(tags=["admin"])

DEFAULT_RETRYABLE_ERRORS = (
    "LLM_RATE_LIMITED",
    "LLM_ERROR",
    "WORKER_TIMEOUT",
    "PROCESSING_FAILED",
    "EXTRACTION_FAILED",
)


@router.get(
    "/health",
    response_model=HealthResponse,
    summary="Check API and database health",
)
def health(
    session: Session = Depends(session_dependency),
) -> HealthResponse | JSONResponse:
    try:
        session.execute(text("SELECT 1"))
    except Exception:
        session.rollback()
        return JSONResponse(
            status_code=503,
            content={"status": "degraded", "database": "unavailable"},
        )
    return JSONResponse(content={"status": "ok", "database": "ok"})


@router.post(
    "/documents/reprocess-failed",
    response_model=ReprocessFailedResponse,
    status_code=202,
    summary="Requeue retryable failed documents",
    dependencies=[Depends(require_api_key)],
)
def reprocess_failed(
    request: ReprocessFailedRequest | None = None,
    session: Session = Depends(session_dependency),
) -> ReprocessFailedResponse:
    request = request or ReprocessFailedRequest()
    error_codes = (
        list(DEFAULT_RETRYABLE_ERRORS)
        if request.error_codes is None
        else request.error_codes
    )
    candidates = session.scalars(
        select(Document)
        .where(
            Document.status == "failed",
            Document.error_code.in_(error_codes),
        )
        .order_by(Document.created_at)
        .limit(request.limit)
    ).all()
    document_ids = []
    skipped = 0
    for document in candidates:
        try:
            repository.requeue_document(session, document.id)
        except ActiveJobExistsError:
            skipped += 1
            continue
        document_ids.append(document.id)
    session.commit()
    return ReprocessFailedResponse(
        requeued=len(document_ids),
        skipped=skipped,
        document_ids=document_ids,
    )


@router.get(
    "/stats",
    response_model=StatsResponse,
    summary="Get document processing statistics",
    dependencies=[Depends(require_api_key)],
)
def stats(session: Session = Depends(session_dependency)) -> StatsResponse:
    by_status = {
        "queued": 0,
        "processing": 0,
        "processed": 0,
        "failed": 0,
    }
    by_status.update(dict(
        session.execute(
            select(Document.status, func.count()).group_by(Document.status)
        ).all()
    ))
    by_review_state = {
        "not_required": 0,
        "pending": 0,
        "reviewed": 0,
    }
    by_review_state.update(dict(
        session.execute(
            select(Document.review_state, func.count()).group_by(Document.review_state)
        ).all()
    ))
    failed_rows = session.execute(
        select(Document.error_code, func.count())
        .where(Document.status == "failed")
        .group_by(Document.error_code)
    ).all()
    failed_by_error_code = {
        code or "unknown": count for code, count in failed_rows
    }

    total_documents = session.scalar(select(func.count()).select_from(Document)) or 0
    elapsed_seconds = func.extract(
        "epoch", Document.processed_at - Document.created_at
    )
    average_seconds, maximum_seconds = session.execute(
        select(func.avg(elapsed_seconds), func.max(elapsed_seconds)).where(
            Document.status == "processed",
            Document.processed_at.is_not(None),
        )
    ).one()
    llm_calls, input_tokens, output_tokens = session.execute(
        select(
            func.coalesce(func.sum(Extraction.llm_calls), 0),
            func.coalesce(func.sum(Extraction.input_tokens), 0),
            func.coalesce(func.sum(Extraction.output_tokens), 0),
        ).where(Extraction.is_current.is_(True))
    ).one()
    return StatsResponse(
        total_documents=total_documents,
        by_status=by_status,
        by_review_state=by_review_state,
        failed_by_error_code=failed_by_error_code,
        average_processing_seconds=(
            float(average_seconds) if isinstance(average_seconds, (int, float, Decimal)) else None
        ),
        maximum_processing_seconds=(
            float(maximum_seconds) if isinstance(maximum_seconds, (int, float, Decimal)) else None
        ),
        total_llm_calls=int(llm_calls),
        total_input_tokens=int(input_tokens),
        total_output_tokens=int(output_tokens),
    )
