import hashlib

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import event, select
from sqlalchemy.orm import Session

from tests.api_helpers import client, headers

pytestmark = pytest.mark.db


def _insert_document(session, *, status="failed", error_code="LLM_ERROR", filename="x.pdf"):
    from app.db.models import Document, Job

    document = Document(
        original_filename=filename,
        stored_path="/not-used",
        file_type="pdf",
        extension="pdf",
        size_bytes=1,
        sha256=hashlib.sha256(filename.encode()).hexdigest(),
        status=status,
        error_code=error_code,
    )
    session.add(document)
    session.flush()
    return document


def test_reprocess_failed_requeues_retryable_and_skips_active(
    client: TestClient,
    headers: dict[str, str],
    db_engine,
) -> None:
    from app.db.models import Job

    with Session(db_engine, expire_on_commit=False) as session:
        retryable = _insert_document(session, filename="retry.pdf")
        active = _insert_document(session, filename="active.pdf")
        corrupted = _insert_document(
            session,
            error_code="CORRUPTED_FILE",
            filename="corrupted.pdf",
        )
        session.add(Job(document_id=active.id, status="queued"))
        session.commit()

    response = client.post(
        "/api/documents/reprocess-failed",
        headers=headers,
    )
    assert response.status_code == 202
    result = response.json()
    assert result["requeued"] == 1
    assert result["skipped"] == 1
    assert result["document_ids"] == [str(retryable.id)]
    with Session(db_engine) as session:
        assert session.get(type(retryable), retryable.id).status == "queued"
        assert session.scalar(
            select(Job).where(Job.document_id == retryable.id)
        ).status == "queued"
        assert session.get(type(retryable), corrupted.id).status == "failed"


def test_reprocess_failed_document_and_active_job_errors(
    client: TestClient,
    headers: dict[str, str],
    db_engine,
) -> None:
    from app.db.models import Job
    with Session(db_engine, expire_on_commit=False) as session:
        failed = _insert_document(session, filename="failed-reprocess.pdf")
        session.commit()
        failed_id = failed.id
    queued = client.post(
        f"/api/documents/{failed_id}/reprocess",
        headers=headers,
    )
    assert queued.status_code == 202
    assert queued.json()["document_id"] == str(failed_id)
    with Session(db_engine) as session:
        job = session.scalar(select(Job).where(Job.document_id == failed_id))
        assert job is not None and job.status == "queued"
    active = client.post(
        f"/api/documents/{failed_id}/reprocess",
        headers=headers,
    )
    assert active.status_code == 409
    assert active.json()["error"]["code"] == "JOB_ALREADY_ACTIVE"


def test_stats_and_openapi_paths(
    client: TestClient,
    headers: dict[str, str],
    db_engine,
    tmp_path,
) -> None:
    from app.extraction.fakes import FakeProvider
    from app.services.processing import run_next_job
    from tests.helpers import build_invoice_pdf, fake_reply, session_factory_for

    content = build_invoice_pdf(tmp_path / "stats.pdf")
    uploaded = client.post(
        "/api/documents",
        headers=headers,
        files=[("files", ("stats.pdf", content, "application/pdf"))],
    )
    document_id = uploaded.json()["items"][0]["id"]
    assert run_next_job(
        provider=FakeProvider([fake_reply()]),
        session_factory=session_factory_for(db_engine),
    ) == "succeeded"

    with Session(db_engine) as session:
        _insert_document(session, error_code="CORRUPTED_FILE", filename="failed.pdf")
        session.commit()
    stats = client.get("/api/stats", headers=headers)
    assert stats.status_code == 200
    payload = stats.json()
    assert payload["total_documents"] == 2
    assert payload["by_status"]["processed"] == 1
    assert payload["by_status"]["failed"] == 1
    assert payload["failed_by_error_code"]["CORRUPTED_FILE"] == 1
    assert payload["total_llm_calls"] == 1
    assert payload["average_processing_seconds"] is not None
    assert payload["maximum_processing_seconds"] is not None
    assert client.get(f"/api/documents/{document_id}", headers=headers).status_code == 200

    paths = client.get("/openapi.json").json()["paths"]
    required = {
        "/api/health",
        "/api/documents",
        "/api/documents/{document_id}",
        "/api/documents/{document_id}/status",
        "/api/documents/{document_id}/text",
        "/api/documents/{document_id}/events",
        "/api/documents/{document_id}/extractions",
        "/api/documents/{document_id}/file",
        "/api/documents/{document_id}/fields",
        "/api/documents/{document_id}/review",
        "/api/documents/{document_id}/reprocess",
        "/api/documents/reprocess-failed",
        "/api/stats",
    }
    assert required <= paths.keys()


def test_health_reports_database_failure_as_degraded(
    client: TestClient,
) -> None:
    from app.api.deps import session_dependency

    class BrokenSession:
        def execute(self, *_args, **_kwargs):
            raise RuntimeError("private database details")

        def rollback(self):
            return None

    def broken_dependency():
        yield BrokenSession()

    client.app.dependency_overrides[session_dependency] = broken_dependency
    response = client.get("/api/health")
    assert response.status_code == 503
    assert response.json() == {"status": "degraded", "database": "unavailable"}


def test_document_list_uses_two_queries_independent_of_page_size(
    client: TestClient,
    headers: dict[str, str],
    db_engine,
) -> None:
    from app.db.models import Document

    def add_documents(count: int, start: int) -> None:
        with Session(db_engine) as session:
            for index in range(start, start + count):
                session.add(
                    Document(
                        original_filename=f"doc-{index}.pdf",
                        stored_path="/not-used",
                        file_type="pdf",
                        extension="pdf",
                        size_bytes=1,
                        sha256=f"{index:064x}",
                    )
                )
            session.commit()

    def query_count() -> int:
        statements = []

        def capture(_conn, _cursor, statement, _parameters, _context, _executemany):
            if statement.lstrip().lower().startswith("select"):
                statements.append(statement)

        event.listen(db_engine, "before_cursor_execute", capture)
        try:
            response = client.get("/api/documents?limit=100", headers=headers)
            assert response.status_code == 200
        finally:
            event.remove(db_engine, "before_cursor_execute", capture)
        return len(statements)

    add_documents(3, 0)
    three_count = query_count()
    add_documents(9, 3)
    twelve_count = query_count()
    assert three_count == twelve_count == 2
