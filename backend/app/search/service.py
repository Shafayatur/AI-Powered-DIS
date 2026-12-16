"""Database-backed keyword, semantic, and hybrid document search."""

from dataclasses import dataclass
from datetime import date
from decimal import Decimal
from typing import Literal
from uuid import UUID

from sqlalchemy import and_, case, func, literal_column, or_, select
from sqlalchemy.orm import Session

from app.db.models import (
    Document,
    DocumentEmbedding,
    DocumentPage,
    Extraction,
    ValidationIssueRow,
)
from app.errors import ProcessingError
from app.search.embedder import Embedder, EmbeddingError


@dataclass
class SearchFilters:
    status: str | None = None
    review_state: str | None = None
    supplier: str | None = None
    invoice_number: str | None = None
    currency: str | None = None
    date_from: date | None = None
    date_to: date | None = None
    min_total: Decimal | None = None
    max_total: Decimal | None = None
    issue_code: str | None = None


@dataclass
class SearchHit:
    document_id: UUID
    score: float
    matched_by: list[str]
    keyword_score: float | None
    similarity: float | None
    snippet: str | None


def build_filter_conditions(filters: SearchFilters | None) -> list:
    if filters is None:
        return []
    conditions = []
    if filters.status is not None:
        conditions.append(Document.status == filters.status)
    if filters.review_state is not None:
        conditions.append(Document.review_state == filters.review_state)
    if filters.supplier:
        conditions.append(Extraction.supplier_name == filters.supplier)
    if filters.invoice_number:
        conditions.append(Extraction.invoice_number == filters.invoice_number)
    if filters.currency:
        conditions.append(Extraction.currency == filters.currency)
    if filters.date_from is not None:
        conditions.append(Extraction.invoice_date >= filters.date_from)
    if filters.date_to is not None:
        conditions.append(Extraction.invoice_date <= filters.date_to)
    if filters.min_total is not None:
        conditions.append(Extraction.total >= filters.min_total)
    if filters.max_total is not None:
        conditions.append(Extraction.total <= filters.max_total)
    if filters.issue_code:
        conditions.append(
            select(ValidationIssueRow.id)
            .where(
                ValidationIssueRow.extraction_id == Extraction.id,
                ValidationIssueRow.code == filters.issue_code,
            )
            .exists()
        )
    return conditions


def _current_extraction_join():
    return and_(
        Extraction.document_id == Document.id,
        Extraction.is_current.is_(True),
    )


def field_query_matches(query: str):
    """Match the same invoice-header fields used by the document-list query."""
    return or_(
        Document.original_filename.icontains(query, autoescape=True),
        Extraction.supplier_name.icontains(query, autoescape=True),
        Extraction.invoice_number.icontains(query, autoescape=True),
        Extraction.customer_name.icontains(query, autoescape=True),
    )


def _keyword_search(
    session: Session,
    query: str,
    filters: SearchFilters | None,
) -> list[tuple[UUID, float, str | None]]:
    text_config = literal_column("'simple'::regconfig")
    ts_query = func.websearch_to_tsquery(text_config, query)
    text_vector = func.to_tsvector(text_config, DocumentPage.text)
    page_rank = func.ts_rank_cd(text_vector, ts_query, 32)
    conditions = build_filter_conditions(filters)
    ranked_pages = (
        select(
            DocumentPage.document_id.label("document_id"),
            DocumentPage.id.label("page_id"),
            page_rank.label("page_score"),
            func.row_number()
            .over(
                partition_by=DocumentPage.document_id,
                order_by=(page_rank.desc(), DocumentPage.id),
            )
            .label("page_rank"),
        )
        .join(Document, Document.id == DocumentPage.document_id)
        .join(Extraction, _current_extraction_join())
        .where(text_vector.op("@@")(ts_query), *conditions)
        .subquery()
    )
    field_match = field_query_matches(query)
    score = func.coalesce(ranked_pages.c.page_score, 0.0) + case(
        (field_match, 1.0),
        else_=0.0,
    )
    headline = func.ts_headline(
        text_config,
        DocumentPage.text,
        ts_query,
        "MaxFragments=1, MaxWords=25, MinWords=10, StartSel=[[, StopSel=]]",
    )
    statement = (
        select(
            Document.id,
            score.label("score"),
            headline.label("snippet"),
        )
        .join(Extraction, _current_extraction_join())
        .outerjoin(
            ranked_pages,
            and_(
                ranked_pages.c.document_id == Document.id,
                ranked_pages.c.page_rank == 1,
            ),
        )
        .outerjoin(DocumentPage, DocumentPage.id == ranked_pages.c.page_id)
        .where(or_(ranked_pages.c.document_id.is_not(None), field_match), *conditions)
        .order_by(score.desc(), Document.id)
        .limit(50)
    )
    return [
        (document_id, float(score_value), snippet)
        for document_id, score_value, snippet in session.execute(statement)
    ]


def _semantic_search(
    session: Session,
    query: str,
    embedder: Embedder,
    filters: SearchFilters | None,
    min_similarity: float,
) -> list[tuple[UUID, float]]:
    query_vector = embedder.embed_query(query)
    distance = DocumentEmbedding.embedding.cosine_distance(query_vector)
    statement = (
        select(Document.id, distance.label("distance"))
        .join(Extraction, _current_extraction_join())
        .join(
            DocumentEmbedding,
            and_(
                DocumentEmbedding.document_id == Document.id,
                DocumentEmbedding.extraction_id == Extraction.id,
                DocumentEmbedding.model == embedder.name,
            ),
        )
        .where(*build_filter_conditions(filters))
        .where(distance <= 1.0 - min_similarity)
        .order_by(distance, Document.id)
        .limit(50)
    )
    return [
        (document_id, 1.0 - float(distance_value))
        for document_id, distance_value in session.execute(statement)
    ]


def search_documents(
    session: Session,
    query: str,
    *,
    mode: Literal["hybrid", "keyword", "semantic"] = "hybrid",
    embedder: Embedder | None = None,
    filters: SearchFilters | None = None,
    limit: int = 10,
    min_similarity: float = 0.45,
) -> tuple[list[SearchHit], list[str]]:
    query = query.strip()
    if not query:
        raise ProcessingError("VALIDATION_ERROR", "Enter something to search for.")

    keyword_results: list[tuple[UUID, float, str | None]] = []
    semantic_results: list[tuple[UUID, float]] = []
    warnings: list[str] = []

    if mode in ("keyword", "hybrid"):
        keyword_results = _keyword_search(session, query, filters)

    if mode in ("semantic", "hybrid"):
        try:
            if embedder is None:
                raise EmbeddingError()
            semantic_results = _semantic_search(
                session,
                query,
                embedder,
                filters,
                min_similarity,
            )
        except EmbeddingError:
            if mode == "semantic":
                raise ProcessingError(
                    "SEARCH_UNAVAILABLE",
                    "Semantic search is not available.",
                ) from None
            warnings.append(
                "Semantic search is unavailable; showing keyword results only."
            )

    if mode == "keyword":
        hits = [
            SearchHit(
                document_id=document_id,
                score=score,
                matched_by=["keyword"],
                keyword_score=score,
                similarity=None,
                snippet=snippet,
            )
            for document_id, score, snippet in keyword_results
        ]
    elif mode == "semantic":
        hits = [
            SearchHit(
                document_id=document_id,
                score=similarity,
                matched_by=["semantic"],
                keyword_score=None,
                similarity=similarity,
                snippet=None,
            )
            for document_id, similarity in semantic_results
        ]
    else:
        combined: dict[UUID, SearchHit] = {}
        for rank, (document_id, score, snippet) in enumerate(keyword_results, start=1):
            combined[document_id] = SearchHit(
                document_id=document_id,
                score=1.0 / (60 + rank),
                matched_by=["keyword"],
                keyword_score=score,
                similarity=None,
                snippet=snippet,
            )
        for rank, (document_id, similarity) in enumerate(semantic_results, start=1):
            hit = combined.get(document_id)
            if hit is None:
                combined[document_id] = SearchHit(
                    document_id=document_id,
                    score=1.0 / (60 + rank),
                    matched_by=["semantic"],
                    keyword_score=None,
                    similarity=similarity,
                    snippet=None,
                )
            else:
                hit.score += 1.0 / (60 + rank)
                hit.matched_by.append("semantic")
                hit.similarity = similarity
        hits = sorted(
            combined.values(),
            key=lambda hit: (-hit.score, str(hit.document_id)),
        )

    return hits[:limit], warnings
