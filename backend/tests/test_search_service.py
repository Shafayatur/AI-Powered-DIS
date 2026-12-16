from datetime import date
from decimal import Decimal
import pytest
from sqlalchemy.orm import Session

from app.db.models import DocumentEmbedding
from app.errors import ProcessingError
from app.search.embedder import EmbeddingError
from app.search.fakes import FakeEmbedder
from app.search.service import SearchFilters, search_documents
from tests.search_helpers import add_search_document

pytestmark = pytest.mark.db


def test_keyword_matches_page_text_and_returns_highlighted_snippet(
    db_session: Session,
) -> None:
    embedder = FakeEmbedder(dim=384)
    document, _ = add_search_document(
        db_session,
        embedder,
        text="The unusual word zinnia appears on this invoice page.",
    )

    hits, warnings = search_documents(
        db_session, "zinnia", mode="keyword", embedder=embedder
    )

    assert warnings == []
    assert hits[0].document_id == document.id
    assert hits[0].matched_by == ["keyword"]
    assert "[[zinnia]]" in (hits[0].snippet or "")


def test_padded_query_is_stripped_for_keyword_and_semantic_search(
    db_session: Session,
) -> None:
    embedder = FakeEmbedder(dim=384)
    document, _ = add_search_document(
        db_session,
        embedder,
        filename="padded-query.pdf",
        supplier="Office Furniture",
        text="unmatched page content",
        embedding_text="office furniture",
    )

    keyword_hits, _ = search_documents(
        db_session,
        "  Office Furniture  ",
        mode="keyword",
        embedder=embedder,
    )
    semantic_hits, _ = search_documents(
        db_session,
        "  office furniture  ",
        mode="semantic",
        embedder=embedder,
    )

    assert [hit.document_id for hit in keyword_hits] == [document.id]
    assert [hit.document_id for hit in semantic_hits] == [document.id]


@pytest.mark.parametrize("matched_field", ["supplier", "invoice_number"])
def test_keyword_field_matches_rank_above_text_only_matches(
    db_session: Session,
    matched_field: str,
) -> None:
    embedder = FakeEmbedder(dim=384)
    match_options = (
        {"supplier": "Acme", "invoice_number": "INV-001"}
        if matched_field == "supplier"
        else {"supplier": "Elsewhere", "invoice_number": "Acme-001"}
    )
    field_match, _ = add_search_document(
        db_session,
        embedder,
        filename="invoice.pdf",
        customer=None,
        text="Nothing relevant on this page.",
        **match_options,
    )
    text_match, _ = add_search_document(
        db_session,
        embedder,
        filename="other.pdf",
        supplier="Elsewhere",
        invoice_number="INV-OTHER",
        customer=None,
        text="Acme is mentioned in this document body.",
    )

    hits, _ = search_documents(
        db_session, "Acme", mode="keyword", embedder=embedder
    )

    assert [hit.document_id for hit in hits[:2]] == [field_match.id, text_match.id]
    assert hits[0].keyword_score > hits[1].keyword_score


@pytest.mark.parametrize("query", ["%", "_"])
def test_keyword_field_search_treats_like_wildcards_as_literals(
    db_session: Session,
    query: str,
) -> None:
    embedder = FakeEmbedder(dim=384)
    matching, _ = add_search_document(
        db_session,
        embedder,
        filename="literal.pdf",
        invoice_number="INV%_42",
    )
    add_search_document(
        db_session,
        embedder,
        filename="not-literal.pdf",
        invoice_number="INVXX42",
    )

    hits, _ = search_documents(db_session, query, mode="keyword", embedder=embedder)

    assert [hit.document_id for hit in hits] == [matching.id]


def test_semantic_order_threshold_and_stale_embedding_exclusion(
    db_session: Session,
) -> None:
    embedder = FakeEmbedder(dim=384)
    query = "office furniture"
    closest, _ = add_search_document(
        db_session,
        embedder,
        filename="closest.pdf",
        text="unmatched content",
        embedding_text=query,
    )
    add_search_document(
        db_session,
        embedder,
        filename="unrelated.pdf",
        text="unmatched content",
        embedding_text="cloud hosting subscription",
    )
    other_model, other_model_extraction = add_search_document(
        db_session,
        embedder,
        filename="other-model.pdf",
        text="unmatched content",
        add_embedding=False,
    )
    db_session.add(
        DocumentEmbedding(
            document_id=other_model.id,
            extraction_id=other_model_extraction.id,
            model="different-model",
            card_text="same vector, other model",
            embedding=embedder.embed_query(query),
        )
    )
    stale, current = add_search_document(
        db_session,
        embedder,
        filename="stale.pdf",
        text="unmatched content",
        embedding_text=query,
        add_embedding=False,
    )
    historical = type(current)(
        document_id=stale.id,
        version=2,
        is_current=False,
        source="llm",
        result={},
    )
    db_session.add(historical)
    db_session.flush()
    db_session.add(
        DocumentEmbedding(
            document_id=stale.id,
            extraction_id=historical.id,
            model=embedder.name,
            card_text="old extraction",
            embedding=embedder.embed_query(query),
        )
    )
    db_session.flush()

    hits, _ = search_documents(
        db_session,
        query,
        mode="semantic",
        embedder=embedder,
        min_similarity=0.8,
    )

    assert [hit.document_id for hit in hits] == [closest.id]
    assert hits[0].similarity == pytest.approx(1.0)


def test_hybrid_reciprocal_rank_fusion_prefers_documents_found_by_both(
    db_session: Session,
) -> None:
    embedder = FakeEmbedder(dim=384)
    query = "office chairs"
    query_vector = embedder.embed_query(query)
    matched, _ = add_search_document(
        db_session,
        embedder,
        filename="matched.pdf",
        text=f"Page mentions {query}.",
        embedding_vector=query_vector,
    )
    keyword_only, _ = add_search_document(
        db_session,
        embedder,
        filename="keyword.pdf",
        text=f"Page mentions {query}.",
        embedding_vector=[-value for value in query_vector],
    )
    semantic_only, _ = add_search_document(
        db_session,
        embedder,
        filename="semantic.pdf",
        text="Different words entirely.",
        embedding_vector=query_vector,
    )

    hits, _ = search_documents(
        db_session,
        query,
        mode="hybrid",
        embedder=embedder,
        min_similarity=0.9,
    )

    assert hits[0].document_id == matched.id
    assert hits[0].matched_by == ["keyword", "semantic"]
    assert {hit.document_id for hit in hits} == {
        matched.id,
        keyword_only.id,
        semantic_only.id,
    }


@pytest.mark.parametrize("mode", ["keyword", "semantic", "hybrid"])
def test_filters_apply_to_every_search_mode(
    db_session: Session,
    mode: str,
) -> None:
    embedder = FakeEmbedder(dim=384)
    query = "needle"
    selected, _ = add_search_document(
        db_session,
        embedder,
        filename="selected.pdf",
        text=f"Contains {query}.",
        supplier="Selected Supplier",
        status="processed",
        review_state="pending",
        invoice_number="TARGET-INVOICE",
        invoice_date=date(2026, 5, 15),
        total=Decimal("125.00"),
        currency="EUR",
        issue_code="target_issue",
        embedding_text=query,
    )
    add_search_document(
        db_session,
        embedder,
        filename="wrong-status.pdf",
        text=f"Contains {query}.",
        supplier="Selected Supplier",
        status="failed",
        review_state="pending",
        invoice_number="OTHER-INVOICE",
        invoice_date=date(2026, 5, 15),
        total=Decimal("125.00"),
        currency="EUR",
        issue_code="target_issue",
        embedding_text=query,
    )
    add_search_document(
        db_session,
        embedder,
        filename="wrong-date.pdf",
        text=f"Contains {query}.",
        supplier="Selected Supplier",
        review_state="pending",
        invoice_number="OTHER-INVOICE",
        invoice_date=date(2024, 5, 15),
        total=Decimal("125.00"),
        currency="EUR",
        issue_code="target_issue",
        embedding_text=query,
    )
    add_search_document(
        db_session,
        embedder,
        filename="wrong-total.pdf",
        text=f"Contains {query}.",
        supplier="Selected Supplier",
        review_state="pending",
        invoice_number="OTHER-INVOICE",
        invoice_date=date(2026, 5, 15),
        total=Decimal("900.00"),
        currency="EUR",
        issue_code="target_issue",
        embedding_text=query,
    )
    add_search_document(
        db_session,
        embedder,
        filename="wrong-issue.pdf",
        text=f"Contains {query}.",
        supplier="Selected Supplier",
        review_state="pending",
        invoice_number="OTHER-INVOICE",
        invoice_date=date(2026, 5, 15),
        total=Decimal("125.00"),
        currency="EUR",
        embedding_text=query,
    )
    add_search_document(
        db_session,
        embedder,
        filename="wrong-supplier.pdf",
        text=f"Contains {query}.",
        supplier="Other Supplier",
        review_state="pending",
        invoice_number="OTHER-INVOICE",
        invoice_date=date(2026, 5, 15),
        total=Decimal("125.00"),
        currency="EUR",
        issue_code="target_issue",
        embedding_text=query,
    )
    filters = SearchFilters(
        status="processed",
        review_state="pending",
        supplier="Selected Supplier",
        invoice_number="TARGET-INVOICE",
        currency="EUR",
        date_from=date(2026, 1, 1),
        date_to=date(2026, 12, 31),
        min_total=Decimal("100"),
        max_total=Decimal("200"),
        issue_code="target_issue",
    )

    hits, _ = search_documents(
        db_session,
        query,
        mode=mode,  # type: ignore[arg-type]
        embedder=embedder,
        filters=filters,
    )

    assert [hit.document_id for hit in hits] == [selected.id]


@pytest.mark.parametrize("mode", ["keyword", "semantic", "hybrid"])
def test_search_limit_and_documents_without_current_extraction(
    db_session: Session,
    mode: str,
) -> None:
    embedder = FakeEmbedder(dim=384)
    current_documents = [
        add_search_document(
            db_session,
            embedder,
            filename=f"result-{index}.pdf",
            text="all match limitterm",
        )[0]
        for index in range(3)
    ]
    no_current, _ = add_search_document(
        db_session,
        embedder,
        filename="no-current.pdf",
        text="all match limitterm",
        is_current=False,
    )

    hits, _ = search_documents(
        db_session,
        "limitterm",
        mode=mode,  # type: ignore[arg-type]
        embedder=embedder,
        limit=2,
    )

    assert len(hits) == 2
    assert no_current.id not in {hit.document_id for hit in hits}
    assert all(hit.document_id in {doc.id for doc in current_documents} for hit in hits)


class BrokenEmbedder:
    name = "broken"
    dim = 384

    def embed_documents(self, _texts: list[str]) -> list[list[float]]:
        raise EmbeddingError()

    def embed_query(self, _text: str) -> list[float]:
        raise EmbeddingError()


def test_unavailable_semantic_search_falls_back_only_in_hybrid(
    db_session: Session,
) -> None:
    hybrid_hits, warnings = search_documents(
        db_session,
        "something",
        mode="hybrid",
        embedder=BrokenEmbedder(),
    )
    assert hybrid_hits == []
    assert warnings == [
        "Semantic search is unavailable; showing keyword results only."
    ]

    with pytest.raises(ProcessingError) as error:
        search_documents(
            db_session,
            "something",
            mode="semantic",
            embedder=BrokenEmbedder(),
        )
    assert error.value.code == "SEARCH_UNAVAILABLE"
    assert error.value.message == "Semantic search is not available."


def test_empty_query_raises_validation_error(db_session: Session) -> None:
    with pytest.raises(ProcessingError) as error:
        search_documents(db_session, "  ")
    assert error.value.code == "VALIDATION_ERROR"
    assert error.value.message == "Enter something to search for."
