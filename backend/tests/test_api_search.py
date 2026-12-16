from datetime import date
from decimal import Decimal

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import event
from sqlalchemy.orm import Session

from app.api.deps import embedder_dependency
from app.search.embedder import EmbeddingError
from app.search.fakes import FakeEmbedder
from tests.api_helpers import client, headers
from tests.search_helpers import add_search_document

pytestmark = pytest.mark.db


class BrokenEmbedder:
    name = "broken"
    dim = 384

    def embed_documents(self, _texts: list[str]) -> list[list[float]]:
        raise EmbeddingError()

    def embed_query(self, _text: str) -> list[float]:
        raise EmbeddingError()


def test_search_endpoint_auth_validation_and_unavailable_semantic(
    client: TestClient,
    headers: dict[str, str],
) -> None:
    unauthorized = client.get("/api/search", params={"q": "invoice"})
    assert unauthorized.status_code == 401
    assert unauthorized.json()["error"]["code"] == "UNAUTHORIZED"

    whitespace = client.get(
        "/api/search",
        params={"q": "   "},
        headers=headers,
    )
    assert whitespace.status_code == 422
    assert whitespace.json()["error"]["code"] == "VALIDATION_ERROR"

    client.app.dependency_overrides[embedder_dependency] = BrokenEmbedder
    fallback = client.get(
        "/api/search",
        params={"q": "invoice", "mode": "hybrid"},
        headers=headers,
    )
    assert fallback.status_code == 200
    assert fallback.json()["warnings"] == [
        "Semantic search is unavailable; showing keyword results only."
    ]

    unavailable = client.get(
        "/api/search",
        params={"q": "invoice", "mode": "semantic"},
        headers=headers,
    )
    assert unavailable.status_code == 503
    assert unavailable.json()["error"] == {
        "code": "SEARCH_UNAVAILABLE",
        "message": "Semantic search is not available.",
    }
    client.app.dependency_overrides[embedder_dependency] = lambda: None
    no_embedder = client.get(
        "/api/search",
        params={"q": "invoice", "mode": "semantic"},
        headers=headers,
    )
    assert no_embedder.status_code == 503
    assert no_embedder.json()["error"]["code"] == "SEARCH_UNAVAILABLE"


def test_search_filters_match_document_list_filters(
    client: TestClient,
    headers: dict[str, str],
    db_session: Session,
) -> None:
    embedder = FakeEmbedder(dim=384)
    selected, _ = add_search_document(
        db_session,
        embedder,
        filename="first.pdf",
        text="invoice page",
        supplier="Acme",
        invoice_number="INV-001",
        status="processed",
        review_state="pending",
        invoice_date=date(2026, 12, 1),
        total=Decimal("1250.00"),
        currency="USD",
        issue_code="matched_issue",
    )
    add_search_document(
        db_session,
        embedder,
        filename="second.pdf",
        text="invoice page",
        supplier="Acme",
        invoice_number="INV-001-OTHER",
        status="processed",
        review_state="pending",
        invoice_date=date(2026, 12, 1),
        total=Decimal("1250.00"),
        currency="USD",
        issue_code="matched_issue",
    )
    db_session.commit()
    common_params = {
        "q": "ACM",
        "status": "processed",
        "review_state": "pending",
        "supplier": "Acme",
        "invoice_number": "INV-001",
        "currency": "USD",
        "date_from": "2026-12-01",
        "date_to": "2026-12-01",
        "min_total": "1250",
        "max_total": "1250",
        "issue_code": "matched_issue",
    }

    listed = client.get(
        "/api/documents",
        params=common_params,
        headers=headers,
    )
    searched = client.get(
        "/api/search",
        params={**common_params, "mode": "keyword"},
        headers=headers,
    )

    assert listed.status_code == searched.status_code == 200
    listed_ids = [item["id"] for item in listed.json()["items"]]
    searched_ids = [item["document"]["id"] for item in searched.json()["items"]]
    assert listed_ids == searched_ids == [str(selected.id)]

    mismatching_filters = (
        {"status": "failed"},
        {"review_state": "reviewed"},
        {"supplier": "Acm"},
        {"invoice_number": "INV-002"},
        {"currency": "usd"},
        {"date_from": "2026-12-02"},
        {"date_to": "2026-11-30"},
        {"min_total": "1250.01"},
        {"max_total": "1249.99"},
        {"issue_code": "other_issue"},
    )
    for filter_override in mismatching_filters:
        params = {**common_params, **filter_override}
        listed = client.get(
            "/api/documents",
            params=params,
            headers=headers,
        )
        searched = client.get(
            "/api/search",
            params={**params, "mode": "keyword"},
            headers=headers,
        )
        assert listed.status_code == searched.status_code == 200
        assert listed.json()["items"] == []
        assert searched.json()["items"] == []


def test_search_summary_uses_constant_statement_count_for_more_hits(
    client: TestClient,
    headers: dict[str, str],
    db_session: Session,
    db_engine,
) -> None:
    embedder = FakeEmbedder(dim=384)
    for index in range(3):
        add_search_document(
            db_session,
            embedder,
            filename=f"result-{index}.pdf",
            text="invoice query appears here",
        )
    db_session.commit()

    def count_statements() -> tuple[int, int]:
        count = 0

        def capture(*_args) -> None:
            nonlocal count
            count += 1

        event.listen(db_engine, "before_cursor_execute", capture)
        try:
            response = client.get(
                "/api/search",
                params={"q": "query", "mode": "keyword", "limit": 50},
                headers=headers,
            )
        finally:
            event.remove(db_engine, "before_cursor_execute", capture)
        assert response.status_code == 200
        return len(response.json()["items"]), count

    three_hits, three_statements = count_statements()
    assert three_hits == 3

    for index in range(3, 12):
        add_search_document(
            db_session,
            embedder,
            filename=f"result-{index}.pdf",
            text="invoice query appears here",
        )
    db_session.commit()
    twelve_hits, twelve_statements = count_statements()

    assert twelve_hits == 12
    assert three_statements == twelve_statements
