import hashlib
import json
import uuid
from contextlib import contextmanager
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

import pymupdf
import pytest
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.db.models import (
    Document,
    Extraction,
    Job,
    ProcessingEvent,
    ValidationIssueRow,
)
from app.db.repository import create_document
from app.errors import CorruptedFileError
from app.extraction.fakes import FakeProvider
from app.extraction.llm import (
    LLMError,
    LLMNotConfiguredError,
    LLMRateLimitedError,
)
from app.extraction.schema import LlmField, LlmInvoiceExtraction, LlmLineItem
from app.processing.models import FileType, NormalizedDocument
from app.processing.upload import StoredFile
from app.search.fakes import FakeEmbedder
from app.services import processing as processing_service
from app.services.processing import (
    LLM_ERROR_RETRY_BASE_SECONDS,
    RATE_LIMIT_RETRY_SECONDS,
    run_next_job,
)

pytestmark = pytest.mark.db

FIXED_NOW = datetime(2026, 12, 15, 12, 0, tzinfo=timezone.utc)
INVOICE_LINES = [
    "INVOICE #A-1001",
    "Date: 2026-12-01",
    "Supplier: Acme Ltd",
    "Customer: Beta Corp",
    "Widget 11 x 100.00 = 1,100.00",
    "Subtotal: 1,100.00",
    "Tax: 150.00",
    "Total: 1,250.00 USD",
]


def build_invoice_pdf(path: Path) -> Path:
    document = pymupdf.open()
    page = document.new_page(width=595, height=842)
    y = 55
    for line in INVOICE_LINES:
        page.insert_text((50, y), line, fontsize=12)
        y += 28
    document.save(path)
    document.close()
    return path


def build_blank_pdf(path: Path) -> Path:
    document = pymupdf.open()
    document.new_page(width=595, height=842)
    document.save(path)
    document.close()
    return path


def fake_reply(*, total: str = "1,250.00") -> str:
    fields = {
        "invoice_number": LlmField(
            value="A-1001",
            certainty="high",
            evidence="INVOICE #A-1001",
        ),
        "invoice_date": LlmField(
            value="2026-12-01",
            certainty="high",
            evidence="Date: 2026-12-01",
        ),
        "supplier_name": LlmField(
            value="Acme Ltd",
            certainty="high",
            evidence="Supplier: Acme Ltd",
        ),
        "customer_name": LlmField(
            value="Beta Corp",
            certainty="high",
            evidence="Customer: Beta Corp",
        ),
        "subtotal": LlmField(
            value="1,100.00",
            certainty="high",
            evidence="Subtotal: 1,100.00",
        ),
        "tax": LlmField(
            value="150.00",
            certainty="high",
            evidence="Tax: 150.00",
        ),
        "total": LlmField(
            value=total,
            certainty="high",
            evidence=f"Total: {total} USD",
        ),
        "currency": LlmField(value="USD", certainty="high", evidence="USD"),
    }
    extraction = LlmInvoiceExtraction(
        **fields,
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


def stored_for(path: Path) -> StoredFile:
    contents = path.read_bytes()
    return StoredFile(
        file_id=uuid.uuid4().hex,
        stored_path=path,
        original_filename=path.name,
        file_type=FileType.pdf,
        extension="pdf",
        size_bytes=len(contents),
        sha256=hashlib.sha256(contents).hexdigest(),
    )


def add_document(db_session: Session, path: Path) -> Document:
    document = create_document(db_session, stored_for(path))
    document.jobs[0].run_after = FIXED_NOW - timedelta(seconds=1)
    db_session.commit()
    return document


def make_session_factory(db_engine):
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


def refresh_document(db_session: Session, document_id) -> Document:
    db_session.expire_all()
    return db_session.get(Document, document_id)


def test_processing_success_path(db_session: Session, db_engine, tmp_path: Path) -> None:
    path = build_invoice_pdf(tmp_path / "invoice.pdf")
    document = add_document(db_session, path)
    provider = FakeProvider([fake_reply()])

    outcome = run_next_job(
        provider=provider,
        session_factory=make_session_factory(db_engine),
        worker_id="test-worker",
        now=FIXED_NOW,
    )
    db_session.expire_all()
    stored = db_session.get(Document, document.id)
    assert outcome == "succeeded"
    assert stored is not None
    assert stored.status == "processed"
    assert stored.page_count == 1
    assert stored.progress_stage is None
    assert stored.progress_current == 0
    assert stored.progress_total == 0
    assert stored.review_state == "not_required"

    extraction = db_session.scalar(
        select(Extraction).where(
            Extraction.document_id == document.id,
            Extraction.is_current.is_(True),
        )
    )
    assert extraction is not None
    assert extraction.version == 1
    assert extraction.total == 1250
    assert str(extraction.total) == "1250.00"
    assert extraction.invoice_date == date(2026, 12, 1)
    assert extraction.llm_calls == 1
    assert db_session.scalars(
        select(ValidationIssueRow).where(
            ValidationIssueRow.extraction_id == extraction.id
        )
    ).all() == []
    events = db_session.scalars(
        select(ProcessingEvent)
        .where(ProcessingEvent.document_id == document.id)
        .order_by(ProcessingEvent.created_at)
    ).all()
    assert [event.event_type for event in events] == [
        "uploaded",
        "processing_started",
        "text_extracted",
        "extraction_completed",
        "validation_completed",
        "completed",
    ]
    assert len(provider.calls) == 1
    from app.db.models import DocumentEmbedding

    assert db_session.get(DocumentEmbedding, document.id) is None
    assert not db_session.scalars(
        select(ProcessingEvent).where(
            ProcessingEvent.document_id == document.id,
            ProcessingEvent.event_type.in_(("embedding_created", "embedding_failed")),
        )
    ).all()


def test_successful_processing_indexes_document(
    db_session: Session,
    db_engine,
    tmp_path: Path,
) -> None:
    from app.db.models import DocumentEmbedding

    path = build_invoice_pdf(tmp_path / "embedded.pdf")
    document = add_document(db_session, path)
    embedder = FakeEmbedder(dim=384)
    outcome = run_next_job(
        provider=FakeProvider([fake_reply()]),
        embedder=embedder,
        session_factory=make_session_factory(db_engine),
        now=FIXED_NOW,
    )

    db_session.expire_all()
    stored = db_session.get(Document, document.id)
    embedding = db_session.get(DocumentEmbedding, document.id)
    events = db_session.scalars(
        select(ProcessingEvent).where(ProcessingEvent.document_id == document.id)
    ).all()
    assert outcome == "succeeded"
    assert stored is not None and stored.status == "processed"
    assert embedding is not None
    assert embedding.extraction_id == db_session.scalar(
        select(Extraction.id).where(
            Extraction.document_id == document.id,
            Extraction.is_current.is_(True),
        )
    )
    assert "Invoice A-1001" in embedding.card_text
    assert len(embedding.embedding) == 384
    assert any(event.event_type == "embedding_created" for event in events)


def test_embedding_failure_does_not_fail_document(
    db_session: Session,
    db_engine,
    tmp_path: Path,
) -> None:
    class BrokenEmbedder(FakeEmbedder):
        def embed_documents(self, _texts: list[str]) -> list[list[float]]:
            raise RuntimeError("private document text")

    path = build_invoice_pdf(tmp_path / "embedding-failure.pdf")
    document = add_document(db_session, path)
    outcome = run_next_job(
        provider=FakeProvider([fake_reply()]),
        embedder=BrokenEmbedder(dim=384),
        session_factory=make_session_factory(db_engine),
        now=FIXED_NOW,
    )

    db_session.expire_all()
    stored = db_session.get(Document, document.id)
    event = db_session.scalar(
        select(ProcessingEvent).where(
            ProcessingEvent.document_id == document.id,
            ProcessingEvent.event_type == "embedding_failed",
        )
    )
    assert outcome == "succeeded"
    assert stored is not None and stored.status == "processed"
    assert event is not None
    assert event.details == {"error": "RuntimeError"}


def test_extraction_progress_is_visible_during_each_chunk_and_cleared_on_success(
    db_session: Session,
    db_engine,
    tmp_path: Path,
    monkeypatch,
) -> None:
    from pydantic import BaseModel

    from app.config import Settings
    from app.extraction import extractor
    from app.extraction.llm import LLMResponse
    from app.processing.models import Page, PageSource

    path = build_invoice_pdf(tmp_path / "chunked.pdf")
    document = add_document(db_session, path)
    normalized = NormalizedDocument(
        filename="chunked.pdf",
        file_type=FileType.pdf,
        pages=[
            Page(
                page_number=1,
                text=f"{'a' * 200}\n{'b' * 200}",
                source=PageSource.text,
            )
        ],
    )
    monkeypatch.setattr(
        processing_service,
        "process_file",
        lambda *_args, **_kwargs: normalized,
    )
    monkeypatch.setattr(
        extractor,
        "get_settings",
        lambda: Settings(_env_file=None, llm_chunk_chars=300),
    )
    stages: list[str | None] = []

    class ProgressCheckingProvider(FakeProvider):
        def generate_json(
            self,
            *,
            system_prompt: str,
            user_prompt: str,
            response_model: type[BaseModel],
        ) -> LLMResponse:
            with Session(db_engine) as session:
                stored = session.get(Document, document.id)
                stages.append(stored.progress_stage if stored is not None else None)
            return super().generate_json(
                system_prompt=system_prompt,
                user_prompt=user_prompt,
                response_model=response_model,
            )

    provider = ProgressCheckingProvider([fake_reply(), fake_reply()])
    assert run_next_job(
        provider=provider,
        session_factory=make_session_factory(db_engine),
        now=FIXED_NOW,
    ) == "succeeded"

    db_session.expire_all()
    stored = db_session.get(Document, document.id)
    assert stored is not None
    assert len(provider.calls) == 2
    assert stages == ["extracting", "extracting"]
    assert stored.progress_stage is None
    assert stored.progress_current == 0
    assert stored.progress_total == 0


def test_inconsistent_reply_requires_review(db_session: Session, db_engine, tmp_path: Path) -> None:
    path = build_invoice_pdf(tmp_path / "inconsistent.pdf")
    document = add_document(db_session, path)
    provider = FakeProvider([fake_reply(total="1,300.00")])

    assert run_next_job(
        provider=provider,
        session_factory=make_session_factory(db_engine),
        now=FIXED_NOW,
    ) == "succeeded"
    db_session.expire_all()
    stored = db_session.get(Document, document.id)
    assert stored is not None and stored.review_state == "pending"
    issue = db_session.scalar(
        select(ValidationIssueRow).where(
            ValidationIssueRow.document_id == document.id,
            ValidationIssueRow.code == "total_mismatch",
        )
    )
    assert issue is not None


def test_duplicate_invoice_is_flagged(db_session: Session, db_engine, tmp_path: Path) -> None:
    first_path = build_invoice_pdf(tmp_path / "first.pdf")
    second_path = build_invoice_pdf(tmp_path / "second.pdf")
    first = add_document(db_session, first_path)
    second = add_document(db_session, second_path)
    factory = make_session_factory(db_engine)

    assert run_next_job(provider=FakeProvider([fake_reply()]), session_factory=factory, now=FIXED_NOW) == "succeeded"
    assert run_next_job(provider=FakeProvider([fake_reply()]), session_factory=factory, now=FIXED_NOW) == "succeeded"
    db_session.expire_all()
    stored = db_session.get(Document, second.id)
    assert stored is not None and stored.review_state == "pending"
    issue = db_session.scalar(
        select(ValidationIssueRow).where(
            ValidationIssueRow.document_id == second.id,
            ValidationIssueRow.code == "duplicate_invoice",
        )
    )
    assert issue is not None
    assert first.id != second.id


def test_corrupt_pdf_fails_without_calling_provider(
    db_session: Session,
    db_engine,
    tmp_path: Path,
) -> None:
    path = tmp_path / "corrupt.pdf"
    path.write_bytes(b"%PDF-1.4 garbage")
    document = add_document(db_session, path)
    provider = FakeProvider([])

    outcome = run_next_job(
        provider=provider,
        session_factory=make_session_factory(db_engine),
        now=FIXED_NOW,
    )
    db_session.expire_all()
    stored = db_session.get(Document, document.id)
    assert outcome == "failed"
    assert stored is not None
    assert stored.status == "failed"
    assert stored.error_code == CorruptedFileError().code
    assert provider.calls == []


def test_blank_document_fails_without_llm_call(
    db_session: Session,
    db_engine,
    tmp_path: Path,
    monkeypatch,
) -> None:
    path = build_blank_pdf(tmp_path / "blank.pdf")
    document = add_document(db_session, path)
    provider = FakeProvider([])
    monkeypatch.setattr(
        processing_service,
        "process_file",
        lambda *_args, **_kwargs: NormalizedDocument(
            filename="blank.pdf",
            file_type=FileType.pdf,
            pages=[],
        ),
    )

    outcome = run_next_job(
        provider=provider,
        session_factory=make_session_factory(db_engine),
        now=FIXED_NOW,
    )
    db_session.expire_all()
    stored = db_session.get(Document, document.id)
    assert outcome == "failed"
    assert stored is not None
    assert stored.error_code == "NO_READABLE_CONTENT"
    assert stored.error_message == "No readable text was found in this file."
    assert provider.calls == []


def test_rate_limit_retry_and_exhaustion(db_session: Session, db_engine, tmp_path: Path) -> None:
    path = build_invoice_pdf(tmp_path / "rate-limited.pdf")
    document = add_document(db_session, path)
    factory = make_session_factory(db_engine)
    provider = FakeProvider([LLMRateLimitedError(), LLMRateLimitedError()])

    assert run_next_job(provider=provider, session_factory=factory, now=FIXED_NOW) == "requeued"
    db_session.expire_all()
    job = db_session.scalar(select(Job).where(Job.document_id == document.id))
    stored = db_session.get(Document, document.id)
    assert job is not None and job.run_after == FIXED_NOW + timedelta(seconds=RATE_LIMIT_RETRY_SECONDS)
    assert job.attempts == 1
    assert stored is not None and stored.status == "queued"

    job.max_attempts = 2
    db_session.commit()
    second_now = FIXED_NOW + timedelta(seconds=RATE_LIMIT_RETRY_SECONDS)
    assert run_next_job(provider=provider, session_factory=factory, now=second_now) == "failed"
    db_session.expire_all()
    stored = db_session.get(Document, document.id)
    assert stored is not None
    assert stored.status == "failed"
    assert stored.error_code == "LLM_RATE_LIMITED"


def test_llm_error_backoff_and_terminal_failure(
    db_session: Session,
    db_engine,
    tmp_path: Path,
) -> None:
    path = build_invoice_pdf(tmp_path / "llm-error.pdf")
    document = add_document(db_session, path)
    factory = make_session_factory(db_engine)
    provider = FakeProvider([LLMError("temporary"), LLMError("still temporary")])
    assert LLMError("temporary").retryable is True

    assert run_next_job(provider=provider, session_factory=factory, now=FIXED_NOW) == "requeued"
    db_session.expire_all()
    job = db_session.scalar(select(Job).where(Job.document_id == document.id))
    assert job is not None
    assert job.run_after == FIXED_NOW + timedelta(seconds=LLM_ERROR_RETRY_BASE_SECONDS)
    job.max_attempts = 2
    db_session.commit()
    assert run_next_job(
        provider=provider,
        session_factory=factory,
        now=job.run_after,
    ) == "failed"
    db_session.expire_all()
    stored = db_session.get(Document, document.id)
    assert stored is not None and stored.error_code == "LLM_ERROR"


def test_non_retryable_llm_error_fails_on_first_attempt(
    db_session: Session,
    db_engine,
    tmp_path: Path,
) -> None:
    path = build_invoice_pdf(tmp_path / "permanent-error.pdf")
    document = add_document(db_session, path)
    provider = FakeProvider(
        [LLMError("permanent request error", retryable=False)]
    )

    assert run_next_job(
        provider=provider,
        session_factory=make_session_factory(db_engine),
        now=FIXED_NOW,
    ) == "failed"

    db_session.expire_all()
    stored = db_session.get(Document, document.id)
    job = db_session.scalar(select(Job).where(Job.document_id == document.id))
    events = db_session.scalars(
        select(ProcessingEvent).where(ProcessingEvent.document_id == document.id)
    ).all()
    assert stored is not None
    assert stored.status == "failed"
    assert stored.error_code == "LLM_ERROR"
    assert stored.attempts == 1
    assert job is not None and job.status == "failed" and job.attempts == 1
    assert not any(event.event_type == "retry_scheduled" for event in events)


def test_not_configured_and_malformed_replies_fail_immediately(
    db_session: Session,
    db_engine,
    tmp_path: Path,
) -> None:
    factory = make_session_factory(db_engine)
    first_path = build_invoice_pdf(tmp_path / "unconfigured.pdf")
    first = add_document(db_session, first_path)
    unconfigured = FakeProvider([LLMNotConfiguredError("Set GEMINI_API_KEY")])
    assert run_next_job(provider=unconfigured, session_factory=factory, now=FIXED_NOW) == "failed"
    db_session.expire_all()
    first_stored = db_session.get(Document, first.id)
    assert first_stored is not None and first_stored.error_code == "LLM_NOT_CONFIGURED"

    second_path = build_invoice_pdf(tmp_path / "malformed.pdf")
    second = add_document(db_session, second_path)
    malformed = FakeProvider(["not json", "still not json"])
    assert run_next_job(provider=malformed, session_factory=factory, now=FIXED_NOW) == "failed"
    db_session.expire_all()
    second_stored = db_session.get(Document, second.id)
    assert second_stored is not None and second_stored.error_code == "EXTRACTION_FAILED"
    assert len(malformed.calls) == 2


def test_unexpected_error_does_not_store_exception_text(
    db_session: Session,
    db_engine,
    tmp_path: Path,
) -> None:
    path = build_invoice_pdf(tmp_path / "unexpected.pdf")
    document = add_document(db_session, path)
    provider = FakeProvider([RuntimeError("secret text")])

    assert run_next_job(
        provider=provider,
        session_factory=make_session_factory(db_engine),
        now=FIXED_NOW,
    ) == "failed"
    db_session.expire_all()
    stored = db_session.get(Document, document.id)
    assert stored is not None
    assert stored.error_code == "PROCESSING_FAILED"
    assert stored.error_message == "Unexpected error while processing the file."
    events = db_session.scalars(
        select(ProcessingEvent).where(ProcessingEvent.document_id == document.id)
    ).all()
    assert all("secret text" not in (event.message or "") for event in events)
    assert all("secret text" not in json.dumps(event.details) for event in events)
