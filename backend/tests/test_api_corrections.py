import pytest
from fastapi.testclient import TestClient
from sqlalchemy.orm import Session

from tests.api_helpers import client, headers

pytestmark = pytest.mark.db


def _processed_document(client, headers, db_engine, tmp_path, *, total="1,250.00"):
    from app.extraction.fakes import FakeProvider
    from app.services.processing import run_next_job
    from tests.helpers import build_invoice_pdf, fake_reply, session_factory_for

    content = build_invoice_pdf(tmp_path / "correction.pdf")
    response = client.post(
        "/api/documents",
        headers=headers,
        files=[("files", ("invoice.pdf", content, "application/pdf"))],
    )
    assert response.status_code == 202
    document_id = response.json()["items"][0]["id"]
    assert run_next_job(
        provider=FakeProvider([fake_reply(total=total)]),
        session_factory=session_factory_for(db_engine),
    ) == "succeeded"
    return document_id


def test_correction_creates_version_revalidates_and_records_names_only(
    client: TestClient,
    headers: dict[str, str],
    db_engine,
    tmp_path,
) -> None:
    document_id = _processed_document(
        client, headers, db_engine, tmp_path, total="1,300.00"
    )
    before = client.get(f"/api/documents/{document_id}", headers=headers).json()
    assert "total_mismatch" in {
        issue["code"] for issue in before["issues"]
    }

    response = client.patch(
        f"/api/documents/{document_id}/fields",
        headers=headers,
        json={
            "expected_version": 1,
            "fields": {"total": "1250.00"},
            "note": "confirmed with supplier",
        },
    )
    assert response.status_code == 200
    detail = response.json()
    assert detail["extraction"]["version"] == 2
    assert detail["extraction"]["result"]["total"] == "1250.00"
    assert detail["review_state"] == "reviewed"
    assert "total_mismatch" not in {issue["code"] for issue in detail["issues"]}

    history = client.get(
        f"/api/documents/{document_id}/extractions",
        headers=headers,
    ).json()
    assert [row["version"] for row in history] == [2, 1]
    events = client.get(f"/api/documents/{document_id}/events", headers=headers).json()
    correction = next(event for event in events if event["event_type"] == "manual_correction")
    assert correction["details"] == {
        "fields": "total",
        "note": "confirmed with supplier",
    }
    assert "1250" not in str(correction["details"])


def test_correction_rejects_conflicts_no_changes_unknown_fields_and_bad_precision(
    client: TestClient,
    headers: dict[str, str],
    db_engine,
    tmp_path,
) -> None:
    document_id = _processed_document(client, headers, db_engine, tmp_path)
    conflict = client.patch(
        f"/api/documents/{document_id}/fields",
        headers=headers,
        json={"expected_version": 99, "fields": {"total": "1250.00"}},
    )
    assert conflict.status_code == 409
    assert conflict.json()["error"]["code"] == "VERSION_CONFLICT"
    assert "1" in conflict.json()["error"]["message"]

    no_change = client.patch(
        f"/api/documents/{document_id}/fields",
        headers=headers,
        json={"expected_version": 1, "fields": {"total": "1250.00"}},
    )
    assert no_change.status_code == 422
    assert no_change.json()["error"]["code"] == "NO_CHANGES"

    unknown = client.patch(
        f"/api/documents/{document_id}/fields",
        headers=headers,
        json={"expected_version": 1, "fields": {"unknown": "value"}},
    )
    assert unknown.status_code == 422
    assert unknown.json()["error"]["code"] == "VALIDATION_ERROR"
    precision = client.patch(
        f"/api/documents/{document_id}/fields",
        headers=headers,
        json={"expected_version": 1, "fields": {"total": "1.234"}},
    )
    assert precision.status_code == 422
    assert precision.json()["error"]["code"] == "VALIDATION_ERROR"


def test_correction_nulls_replaces_lines_and_marks_metadata(
    client: TestClient,
    headers: dict[str, str],
    db_engine,
    tmp_path,
) -> None:
    document_id = _processed_document(client, headers, db_engine, tmp_path)
    response = client.patch(
        f"/api/documents/{document_id}/fields",
        headers=headers,
        json={
            "expected_version": 1,
            "fields": {"supplier_name": None},
            "line_items": [
                {
                    "description": "Replacement",
                    "quantity": "2.5",
                    "unit_price": "10.000001",
                    "amount": "25.00",
                }
            ],
            "mark_reviewed": False,
        },
    )
    assert response.status_code == 200
    detail = response.json()
    result = detail["extraction"]["result"]
    assert result["supplier_name"] is None
    assert result["field_meta"]["supplier_name"]["raw"] is None
    assert result["field_meta"]["supplier_name"]["issues"] == ["manually_corrected"]
    assert result["line_items"] == [
        {
            "description": "Replacement",
            "quantity": "2.5",
            "unit_price": "10.000001",
            "amount": "25.00",
            "raw": {},
        }
    ]
    assert detail["review_state"] == "pending"


def test_correction_rejects_failed_document(
    client: TestClient,
    headers: dict[str, str],
    db_engine,
    tmp_path,
) -> None:
    from app.db.models import Document

    document_id = _processed_document(client, headers, db_engine, tmp_path)
    with Session(db_engine, expire_on_commit=False) as session:
        document = session.get(Document, document_id)
        document.status = "failed"
        session.commit()
    response = client.patch(
        f"/api/documents/{document_id}/fields",
        headers=headers,
        json={"expected_version": 1, "fields": {"total": "1300.00"}},
    )
    assert response.status_code == 409
    assert response.json()["error"]["code"] == "INVALID_STATE"


def test_review_and_processed_reprocess_require_force_and_reject_active_job(
    client: TestClient,
    headers: dict[str, str],
    db_engine,
    tmp_path,
) -> None:
    document_id = _processed_document(client, headers, db_engine, tmp_path)
    reviewed = client.post(
        f"/api/documents/{document_id}/review",
        headers=headers,
    )
    assert reviewed.status_code == 200
    assert reviewed.json()["review_state"] == "reviewed"
    events = client.get(f"/api/documents/{document_id}/events", headers=headers).json()
    assert any(event["event_type"] == "marked_reviewed" for event in events)

    without_force = client.post(
        f"/api/documents/{document_id}/reprocess",
        headers=headers,
        json={},
    )
    assert without_force.status_code == 409
    assert without_force.json()["error"]["code"] == "INVALID_STATE"
    forced = client.post(
        f"/api/documents/{document_id}/reprocess",
        headers=headers,
        json={"force": True},
    )
    assert forced.status_code == 202
    active = client.post(
        f"/api/documents/{document_id}/reprocess",
        headers=headers,
        json={"force": True},
    )
    assert active.status_code == 409
    assert active.json()["error"]["code"] == "JOB_ALREADY_ACTIVE"


def test_correction_reembeds_updated_invoice_and_ignores_embedding_failure(
    client: TestClient,
    headers: dict[str, str],
    db_engine,
    tmp_path,
    caplog: pytest.LogCaptureFixture,
) -> None:
    from app.api.deps import embedder_dependency
    from app.db.models import DocumentEmbedding

    document_id = _processed_document(client, headers, db_engine, tmp_path)
    first = client.patch(
        f"/api/documents/{document_id}/fields",
        headers=headers,
        json={"expected_version": 1, "fields": {"total": "1300.00"}},
    )
    assert first.status_code == 200
    with Session(db_engine) as session:
        embedding = session.get(DocumentEmbedding, document_id)
        assert embedding is not None
        assert str(embedding.extraction_id) == first.json()["extraction"]["id"]
        assert "Total 1300.00 USD" in embedding.card_text
        prior_card = embedding.card_text

    class BrokenEmbedder:
        name = "fake-hash-embedder"
        dim = 384

        def embed_documents(self, _texts):
            raise RuntimeError("private text")

        def embed_query(self, _text):
            raise RuntimeError("private text")

    client.app.dependency_overrides[embedder_dependency] = lambda: BrokenEmbedder()
    caplog.set_level("WARNING", logger="app.api.documents")
    second = client.patch(
        f"/api/documents/{document_id}/fields",
        headers=headers,
        json={"expected_version": 2, "fields": {"total": "1400.00"}},
    )
    assert second.status_code == 200
    assert second.json()["status"] == "processed"
    assert second.json()["extraction"]["result"]["total"] == "1400.00"
    events = client.get(
        f"/api/documents/{document_id}/events",
        headers=headers,
    ).json()
    failed_event = next(
        event for event in events if event["event_type"] == "embedding_failed"
    )
    assert failed_event["details"] == {"error": "RuntimeError"}
    assert "RuntimeError" in caplog.text
    assert "private text" not in caplog.text
    with Session(db_engine) as session:
        embedding = session.get(DocumentEmbedding, document_id)
        assert embedding is not None
        assert embedding.card_text == prior_card
