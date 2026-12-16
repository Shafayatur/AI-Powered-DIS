"""Background processing orchestration with short database transactions."""

import logging
import time
import uuid
from collections import Counter
from contextlib import AbstractContextManager
from datetime import datetime, timezone
from pathlib import Path
from typing import Callable

from sqlalchemy.orm import Session

from app.db import repository
from app.db.models import Job
from app.db.repository import DocumentNotFoundError
from app.db.session import get_session
from app.errors import ProcessingError
from app.extraction.llm import (
    LLMError,
    LLMNotConfiguredError,
    LLMProvider,
    LLMRateLimitedError,
)
from app.extraction.service import extract_invoice
from app.processing.models import FileType
from app.processing.pipeline import process_file
from app.search.cards import build_document_card
from app.search.embedder import Embedder
from app.validation.validator import validate_invoice

RATE_LIMIT_RETRY_SECONDS = 600
LLM_ERROR_RETRY_BASE_SECONDS = 60
SessionFactory = Callable[[], AbstractContextManager[Session]]
logger = logging.getLogger(__name__)


def _session_factory(
    session_factory: SessionFactory | None,
) -> SessionFactory:
    return session_factory if session_factory is not None else get_session


def _job_uuid(job_id: str | uuid.UUID) -> uuid.UUID:
    return job_id if isinstance(job_id, uuid.UUID) else uuid.UUID(job_id)


def run_next_job(
    *,
    provider: LLMProvider | None = None,
    embedder: Embedder | None = None,
    session_factory: SessionFactory | None = None,
    worker_id: str = "worker",
    now: datetime | None = None,
) -> str | None:
    """Claim the next available job, then process it outside the claim transaction."""
    factory = _session_factory(session_factory)
    with factory() as session:
        job = repository.claim_next_job(session, worker_id, now=now)
        job_id = str(job.id) if job is not None else None
    if job_id is None:
        return None
    return process_claimed_job(
        job_id,
        provider=provider,
        embedder=embedder,
        session_factory=factory,
        now=now,
    )


def _record_failure(
    job_id: str,
    *,
    code: str,
    message: str,
    session_factory: SessionFactory,
) -> None:
    with session_factory() as session:
        job = session.get(Job, _job_uuid(job_id))
        if job is None:
            raise DocumentNotFoundError("The processing job was not found.")
        document = repository.get_document(session, job.document_id)
        repository.mark_document_failed(session, document, code, message)
        repository.finish_job(job, "failed", code)


def _handle_retryable_error(
    job_id: str,
    *,
    error: LLMRateLimitedError | LLMError,
    session_factory: SessionFactory,
    now: datetime | None,
    rate_limited: bool,
) -> str:
    with session_factory() as session:
        job = session.get(Job, _job_uuid(job_id))
        if job is None:
            raise DocumentNotFoundError("The processing job was not found.")
        document = repository.get_document(session, job.document_id)
        if job.attempts < job.max_attempts:
            delay = (
                RATE_LIMIT_RETRY_SECONDS
                if rate_limited
                else LLM_ERROR_RETRY_BASE_SECONDS * 2 ** (job.attempts - 1)
            )
            repository.schedule_retry(
                session,
                job,
                delay,
                error.message,
                now=now,
            )
            outcome = "requeued"
        else:
            repository.mark_document_failed(
                session,
                document,
                error.code,
                error.message,
            )
            repository.finish_job(job, "failed", error.code)
            outcome = "failed"
    logger.info(
        "job_id=%s document_id=%s outcome=%s",
        job_id,
        document.id,
        outcome,
    )
    return outcome


def process_claimed_job(
    job_id: str,
    *,
    provider: LLMProvider | None = None,
    embedder: Embedder | None = None,
    session_factory: SessionFactory | None = None,
    now: datetime | None = None,
) -> str:
    """Process a previously claimed job without holding DB transactions over I/O."""
    factory = _session_factory(session_factory)
    document_id: str | None = None
    try:
        with factory() as session:
            job = session.get(Job, _job_uuid(job_id))
            if job is None:
                raise DocumentNotFoundError("The processing job was not found.")
            document = repository.get_document(session, job.document_id)
            document_id = str(document.id)
            path = Path(document.stored_path)
            file_type = FileType(document.file_type)
            filename = document.original_filename

        last_progress_at = 0.0

        def report_progress(stage: str, current: int, total: int) -> None:
            nonlocal last_progress_at
            current_time = time.monotonic()
            update_document_progress = (
                current == total or current_time - last_progress_at >= 0.5
            )
            if update_document_progress:
                last_progress_at = current_time
            try:
                with factory() as progress_session:
                    repository.touch_job(progress_session, job_id)
                    if update_document_progress:
                        repository.update_progress(
                            progress_session,
                            document_id,
                            stage,
                            current,
                            total,
                        )
            except Exception:
                return

        normalized = process_file(
            path,
            file_type,
            filename=filename,
            progress=report_progress,
        )

        with factory() as session:
            document = repository.get_document(session, document_id)
            repository.save_pages(session, document, normalized)
            repository.add_event(
                session,
                document.id,
                "text_extracted",
                "Document text extraction completed.",
                {"page_count": str(normalized.page_count)},
            )
            if normalized.is_empty:
                repository.mark_document_failed(
                    session,
                    document,
                    "NO_READABLE_CONTENT",
                    "No readable text was found in this file.",
                )
                job = session.get(Job, _job_uuid(job_id))
                if job is None:
                    raise DocumentNotFoundError("The processing job was not found.")
                repository.finish_job(job, "failed", "NO_READABLE_CONTENT")
        if normalized.is_empty:
            logger.info(
                "job_id=%s document_id=%s outcome=failed",
                job_id,
                document_id,
            )
            return "failed"

        report_progress("extracting", 0, 0)
        invoice, run = extract_invoice(
            normalized,
            provider,
            progress=lambda current, total: report_progress(
                "extracting",
                current,
                total,
            ),
        )

        with factory() as session:
            document = repository.get_document(session, document_id)
            known = repository.known_invoices_for(
                session,
                invoice.invoice_number,
                exclude_document_id=document.id,
            )
            validation = validate_invoice(
                invoice,
                document=normalized,
                known_invoices=known,
                document_id=str(document.id),
            )
            saved_extraction = repository.save_extraction(
                session,
                document,
                invoice,
                validation,
                source="llm",
                run=run,
            )
            repository.add_event(
                session,
                document.id,
                "extraction_completed",
                "Invoice extraction completed.",
                {
                    "llm_calls": str(run.llm_calls),
                    "model": run.model or "",
                },
            )
            severity_counts = Counter(issue.severity for issue in validation.issues)
            repository.add_event(
                session,
                document.id,
                "validation_completed",
                "Invoice validation completed.",
                {
                    "status": validation.status,
                    "error_count": str(severity_counts["error"]),
                    "warning_count": str(severity_counts["warning"]),
                    "info_count": str(severity_counts["info"]),
                },
            )
            document.status = "processed"
            document.processed_at = now or datetime.now(timezone.utc)
            document.progress_stage = None
            document.progress_current = 0
            document.progress_total = 0
            job = session.get(Job, _job_uuid(job_id))
            if job is None:
                raise DocumentNotFoundError("The processing job was not found.")
            repository.finish_job(job, "succeeded")
            repository.add_event(
                session,
                document.id,
                "completed",
                "Document processing completed.",
            )

        if embedder is not None:
            try:
                card_text = build_document_card(invoice, normalized.full_text)
                vector = embedder.embed_documents([card_text])[0]
                with factory() as session:
                    repository.upsert_embedding(
                        session,
                        document_id,
                        saved_extraction.id,
                        embedder.name,
                        card_text,
                        vector,
                    )
                    repository.add_event(
                        session,
                        document_id,
                        "embedding_created",
                        "Document search embedding created.",
                    )
            except Exception as error:
                logger.warning(
                    "Embedding failed exception_type=%s document_id=%s",
                    type(error).__name__,
                    document_id,
                )
                try:
                    with factory() as session:
                        repository.add_event(
                            session,
                            document_id,
                            "embedding_failed",
                            "Document search embedding could not be created.",
                            {"error": type(error).__name__},
                        )
                except Exception:
                    logger.warning(
                        "Embedding failure event could not be stored exception_type=%s",
                        type(error).__name__,
                    )

        logger.info(
            "job_id=%s document_id=%s outcome=succeeded",
            job_id,
            document_id,
        )
        return "succeeded"
    except LLMRateLimitedError as error:
        return _handle_retryable_error(
            job_id,
            error=error,
            session_factory=factory,
            now=now,
            rate_limited=True,
        )
    except LLMError as error:
        if not error.retryable:
            _record_failure(
                job_id,
                code=error.code,
                message=error.message,
                session_factory=factory,
            )
            logger.info(
                "job_id=%s document_id=%s outcome=failed",
                job_id,
                document_id or "",
            )
            return "failed"
        return _handle_retryable_error(
            job_id,
            error=error,
            session_factory=factory,
            now=now,
            rate_limited=False,
        )
    except LLMNotConfiguredError as error:
        _record_failure(
            job_id,
            code=error.code,
            message=error.message,
            session_factory=factory,
        )
        logger.info(
            "job_id=%s document_id=%s outcome=failed",
            job_id,
            document_id or "",
        )
        return "failed"
    except ProcessingError as error:
        _record_failure(
            job_id,
            code=error.code,
            message=error.message,
            session_factory=factory,
        )
        logger.info(
            "job_id=%s document_id=%s outcome=failed",
            job_id,
            document_id or "",
        )
        return "failed"
    except Exception as error:
        logger.error(
            "Processing exception type=%s document_id=%s",
            type(error).__name__,
            document_id or "",
        )
        _record_failure(
            job_id,
            code="PROCESSING_FAILED",
            message="Unexpected error while processing the file.",
            session_factory=factory,
        )
        logger.info(
            "job_id=%s document_id=%s outcome=failed",
            job_id,
            document_id or "",
        )
        return "failed"
