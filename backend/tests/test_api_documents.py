from collections.abc import Iterator

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select
from sqlalchemy.orm import Session

from tests.api_helpers import client, headers

pytestmark = pytest.mark.db


@pytest.fixture
def rollback_client(client: TestClient, db_engine) -> Iterator[TestClient]:
    from app.api.deps import session_dependency

    original_dependency = client.app.dependency_overrides[session_dependency]

    def rollback_session_dependency():
        session = Session(db_engine, expire_on_commit=False)
        try:
            yield session
        finally:
            session.rollback()
            session.close()

    client.app.dependency_overrides[session_dependency] = rollback_session_dependency
    try:
        yield client
    finally:
        client.app.dependency_overrides[session_dependency] = original_dependency


def _upload(filename: str, data: bytes):
    return ("files", (filename, data, "application/octet-stream"))


def test_auth_health_and_error_envelopes(
    client: TestClient,
    headers: dict[str, str],
) -> None:
    no_key = client.get("/api/documents")
    assert no_key.status_code == 401
    assert no_key.json()["error"]["code"] == "UNAUTHORIZED"

    assert client.get("/api/documents", headers={"X-API-Key": "wrong"}).status_code == 401
    assert client.get("/api/documents", headers=headers).status_code == 200
    assert client.get("/api/health").json() == {"status": "ok", "database": "ok"}

    from app.api.deps import settings_dependency

    settings = client.app.dependency_overrides[settings_dependency]()
    client.app.dependency_overrides[settings_dependency] = lambda: settings.model_copy(
        update={"api_key": ""}
    )
    unconfigured = client.get("/api/documents", headers=headers)
    assert unconfigured.status_code == 503
    assert unconfigured.json()["error"]["code"] == "API_KEY_NOT_CONFIGURED"
    client.app.dependency_overrides[settings_dependency] = lambda: settings

    missing = client.get("/api/documents/00000000-0000-0000-0000-000000000001", headers=headers)
    assert missing.status_code == 404
    assert set(missing.json()) == {"error"}
    assert missing.json()["error"]["code"] == "NOT_FOUND"
    invalid = client.post("/api/documents", headers=headers)
    assert invalid.status_code == 422
    assert invalid.json()["error"]["code"] == "VALIDATION_ERROR"


def test_unexpected_error_is_generic_and_does_not_log_error_text(
    client: TestClient,
    headers: dict[str, str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from app.api import documents

    def explode(*_args, **_kwargs):
        raise RuntimeError("private document text")

    monkeypatch.setattr(documents, "_load_document", explode)
    response = client.get(
        "/api/documents/00000000-0000-0000-0000-000000000001",
        headers=headers,
    )
    assert response.status_code == 500
    assert response.json() == {
        "error": {"code": "INTERNAL_ERROR", "message": "Something went wrong."}
    }
    assert "private document text" not in response.text


def test_upload_accepts_valid_files_and_returns_per_file_errors(
    client: TestClient,
    headers: dict[str, str],
    db_engine,
    tmp_path,
) -> None:
    from tests.helpers import build_invoice_pdf
    from app.db.models import Job

    valid = build_invoice_pdf(tmp_path / "valid.pdf")
    response = client.post(
        "/api/documents",
        headers=headers,
        files=[
            _upload("valid.pdf", valid),
            _upload("bad.exe", b"no"),
            _upload("empty.pdf", b""),
        ],
    )
    assert response.status_code == 202
    items = response.json()["items"]
    assert items[0]["id"] is not None and items[0]["status"] == "queued"
    assert items[1]["error"]["code"] == "UNSUPPORTED_FILE_TYPE"
    assert items[2]["error"]["code"] == "EMPTY_FILE"
    with Session(db_engine) as session:
        job = session.scalar(select(Job).where(Job.document_id == items[0]["id"]))
        assert job is not None and job.status == "queued"
    from app.api.deps import settings_dependency

    settings = client.app.dependency_overrides[settings_dependency]()
    assert str(settings.upload_dir) not in response.text
    assert "stored_path" not in response.text
    assert "uploads" not in response.text
    assert all("uploads" not in value for value in response.headers.values())


def test_upload_validation_limits_duplicates_and_path_privacy(
    client: TestClient,
    headers: dict[str, str],
    db_engine,
    tmp_path,
) -> None:
    from app.db.models import Job
    from tests.helpers import build_invoice_pdf

    data = build_invoice_pdf(tmp_path / "duplicate.pdf")
    response = client.post(
        "/api/documents",
        headers=headers,
        files=[_upload("first.pdf", data), _upload("second.pdf", data)],
    )
    assert response.status_code == 202
    first, second = response.json()["items"]
    assert second["same_content_as"] == [first["id"]]
    assert "stored_path" not in response.text
    with Session(db_engine) as session:
        jobs = session.scalars(
            select(Job).where(
                Job.document_id.in_([first["id"], second["id"]])
            )
        ).all()
        assert len(jobs) == 2
        assert {job.status for job in jobs} == {"queued"}

    all_invalid = client.post(
        "/api/documents",
        headers=headers,
        files=[_upload("bad.exe", b"x")],
    )
    assert all_invalid.status_code == 400
    too_many = client.post(
        "/api/documents",
        headers=headers,
        files=[_upload(f"{i}.csv", b"a,b\n1,2") for i in range(4)],
    )
    assert too_many.status_code == 422
    assert too_many.json()["error"]["code"] == "TOO_MANY_FILES"
    oversized = client.post(
        "/api/documents",
        headers=headers,
        files=[_upload("large.pdf", b"x" * (1024 * 1024 + 1))],
    )
    assert oversized.status_code == 400
    assert oversized.json()["items"][0]["error"]["code"] == "FILE_TOO_LARGE"


def test_upload_full_processing_detail_text_and_file(
    client: TestClient,
    headers: dict[str, str],
    db_engine,
    tmp_path,
) -> None:
    from app.db.models import Document
    from app.extraction.fakes import FakeProvider
    from app.services.processing import run_next_job
    from tests.helpers import build_invoice_pdf, fake_reply, session_factory_for

    pdf = build_invoice_pdf(tmp_path / "invoice.pdf")
    uploaded = client.post(
        "/api/documents",
        headers=headers,
        files=[_upload("invoice.pdf", pdf)],
    )
    assert uploaded.status_code == 202
    document_id = uploaded.json()["items"][0]["id"]
    assert run_next_job(
        provider=FakeProvider([fake_reply()]),
        session_factory=session_factory_for(db_engine),
    ) == "succeeded"

    status = client.get(f"/api/documents/{document_id}/status", headers=headers)
    assert status.status_code == 200
    assert status.json()["status"] == "processed"
    assert status.json()["progress_stage"] is None
    detail = client.get(f"/api/documents/{document_id}", headers=headers)
    assert detail.status_code == 200
    assert detail.json()["extraction"]["version"] == 1
    assert detail.json()["extraction"]["result"]["total"] == "1250.00"
    assert detail.json()["issue_counts"]["error"] == 0
    pages = client.get(f"/api/documents/{document_id}/text", headers=headers).json()
    assert len(pages) == 1 and "INVOICE #A-1001" in pages[0]["text"]
    file_response = client.get(f"/api/documents/{document_id}/file", headers=headers)
    assert file_response.content == pdf
    assert file_response.headers["content-type"] == "application/pdf"
    assert file_response.headers["content-disposition"].startswith("inline;")
    assert file_response.headers["x-content-type-options"] == "nosniff"

    with Session(db_engine, expire_on_commit=False) as session:
        document = session.get(Document, document_id)
        document.stored_path = str(tmp_path / "outside.pdf")
        session.commit()
    refused = client.get(f"/api/documents/{document_id}/file", headers=headers)
    assert refused.status_code == 404


def test_mutating_endpoints_commit_before_rollback_dependency_exit(
    rollback_client: TestClient,
    headers: dict[str, str],
    db_engine,
    tmp_path,
) -> None:
    from app.db.models import Document, Extraction, Job, ProcessingEvent
    from app.extraction.fakes import FakeProvider
    from app.services.processing import run_next_job
    from tests.helpers import build_invoice_pdf, fake_reply, session_factory_for

    pdf = build_invoice_pdf(tmp_path / "commit-test.pdf")
    uploaded = rollback_client.post(
        "/api/documents",
        headers=headers,
        files=[_upload("commit-test.pdf", pdf)],
    )
    assert uploaded.status_code == 202
    document_id = uploaded.json()["items"][0]["id"]
    with Session(db_engine) as read_session:
        assert read_session.get(Document, document_id) is not None
        assert read_session.scalar(
            select(Job).where(Job.document_id == document_id)
        ) is not None

    assert run_next_job(
        provider=FakeProvider([fake_reply()]),
        session_factory=session_factory_for(db_engine),
    ) == "succeeded"
    corrected = rollback_client.patch(
        f"/api/documents/{document_id}/fields",
        headers=headers,
        json={"expected_version": 1, "fields": {"total": "1300.00"}},
    )
    assert corrected.status_code == 200
    with Session(db_engine) as read_session:
        extraction = read_session.scalar(
            select(Extraction).where(
                Extraction.document_id == document_id,
                Extraction.is_current.is_(True),
            )
        )
        assert extraction is not None
        assert extraction.version == 2
        assert extraction.total == 1300

    reviewed = rollback_client.post(
        f"/api/documents/{document_id}/review",
        headers=headers,
    )
    assert reviewed.status_code == 200
    with Session(db_engine) as read_session:
        document = read_session.get(Document, document_id)
        assert document is not None and document.review_state == "reviewed"
        assert read_session.scalar(
            select(ProcessingEvent).where(
                ProcessingEvent.document_id == document_id,
                ProcessingEvent.event_type == "marked_reviewed",
            )
        ) is not None

    reprocessed = rollback_client.post(
        f"/api/documents/{document_id}/reprocess",
        headers=headers,
        json={"force": True},
    )
    assert reprocessed.status_code == 202
    with Session(db_engine) as read_session:
        document = read_session.get(Document, document_id)
        job = read_session.get(Job, reprocessed.json()["job_id"])
        assert document is not None and document.status == "queued"
        assert job is not None and job.status == "queued"

    with Session(db_engine, expire_on_commit=False) as setup_session:
        failed = Document(
            original_filename="failed.pdf",
            stored_path=str(tmp_path / "failed.pdf"),
            file_type="pdf",
            extension="pdf",
            size_bytes=1,
            sha256="f" * 64,
            status="failed",
            error_code="LLM_ERROR",
        )
        setup_session.add(failed)
        setup_session.commit()
        failed_id = failed.id
    retried = rollback_client.post(
        "/api/documents/reprocess-failed",
        headers=headers,
    )
    assert retried.status_code == 202
    assert retried.json()["document_ids"] == [str(failed_id)]
    with Session(db_engine) as read_session:
        failed = read_session.get(Document, failed_id)
        job = read_session.scalar(select(Job).where(Job.document_id == failed_id))
        assert failed is not None and failed.status == "queued"
        assert job is not None and job.status == "queued"


def test_unexpected_upload_failure_removes_all_stored_files(
    client: TestClient,
    headers: dict[str, str],
    db_engine,
    tmp_path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from app.api.deps import settings_dependency
    from app.db import repository
    from app.db.models import Document
    from tests.helpers import build_invoice_pdf

    settings = client.app.dependency_overrides[settings_dependency]()
    first_pdf = build_invoice_pdf(tmp_path / "first.pdf")
    second_pdf = build_invoice_pdf(tmp_path / "second.pdf")
    create_document = repository.create_document
    calls = 0

    def fail_on_second(session, stored):
        nonlocal calls
        calls += 1
        if calls == 2:
            raise RuntimeError("simulated insert failure")
        return create_document(session, stored)

    monkeypatch.setattr(repository, "create_document", fail_on_second)
    response = client.post(
        "/api/documents",
        headers=headers,
        files=[
            _upload("first.pdf", first_pdf),
            _upload("second.pdf", second_pdf),
        ],
    )
    assert response.status_code == 500
    assert response.json() == {
        "error": {"code": "INTERNAL_ERROR", "message": "Something went wrong."}
    }
    assert list(settings.upload_dir.iterdir()) == []
    with Session(db_engine) as read_session:
        assert read_session.scalar(select(Document.id)) is None


def test_list_filters_sorting_and_pagination(
    client: TestClient,
    headers: dict[str, str],
    db_engine,
    tmp_path,
) -> None:
    from app.extraction.fakes import FakeProvider
    from app.services.processing import run_next_job
    from tests.helpers import build_invoice_pdf, fake_reply, session_factory_for

    data = build_invoice_pdf(tmp_path / "listing.pdf")
    for filename in ("alpha.pdf", "beta.pdf"):
        assert client.post(
            "/api/documents",
            headers=headers,
            files=[_upload(filename, data)],
        ).status_code == 202
    factory = session_factory_for(db_engine)
    for _ in range(2):
        assert run_next_job(
            provider=FakeProvider([fake_reply()]),
            session_factory=factory,
        ) == "succeeded"

    listing = client.get(
        "/api/documents?status=processed&sort=original_filename&order=asc&limit=1&offset=1",
        headers=headers,
    )
    assert listing.status_code == 200
    assert listing.json()["total"] == 2
    assert listing.json()["items"][0]["original_filename"] == "beta.pdf"
    assert client.get("/api/documents?q=%25", headers=headers).json()["total"] == 0
    assert client.get("/api/documents?q=alpha", headers=headers).json()["total"] == 1
    assert client.get(
        "/api/documents?supplier=Acme%20Ltd",
        headers=headers,
    ).json()["total"] == 2
    assert client.get(
        "/api/documents?review_state=not_required",
        headers=headers,
    ).json()["total"] == 1
    assert client.get(
        "/api/documents?invoice_number=A-1001&currency=USD",
        headers=headers,
    ).json()["total"] == 2
    assert client.get(
        "/api/documents?min_total=1250&max_total=1250&date_from=2026-12-01&date_to=2026-12-01",
        headers=headers,
    ).json()["total"] == 2
    assert client.get(
        "/api/documents?issue_code=duplicate_invoice",
        headers=headers,
    ).json()["total"] == 1
