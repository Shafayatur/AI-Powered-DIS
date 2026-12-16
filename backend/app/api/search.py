"""Authenticated document search endpoint."""

from datetime import date
from decimal import Decimal
from typing import Literal

from fastapi import APIRouter, Depends, Query
from sqlalchemy import and_, case, func, select
from sqlalchemy.orm import Session

from app.api.deps import (
    embedder_dependency,
    require_api_key,
    session_dependency,
    settings_dependency,
)
from app.api.documents import _summary
from app.api.schemas import IssueCounts, SearchResponse, SearchResultItem
from app.config import Settings
from app.db.models import Document, Extraction, ValidationIssueRow
from app.search.embedder import Embedder
from app.search.service import SearchFilters, search_documents

router = APIRouter(
    tags=["search"],
    dependencies=[Depends(require_api_key)],
)


@router.get("/search", response_model=SearchResponse, summary="Search documents")
def search(
    q: str = Query(min_length=1, max_length=200),
    mode: Literal["hybrid", "keyword", "semantic"] = "hybrid",
    status: str | None = None,
    review_state: str | None = None,
    supplier: str | None = None,
    invoice_number: str | None = None,
    currency: str | None = None,
    date_from: date | None = None,
    date_to: date | None = None,
    min_total: Decimal | None = Query(default=None),
    max_total: Decimal | None = Query(default=None),
    issue_code: str | None = None,
    limit: int = Query(default=10, ge=1, le=50),
    session: Session = Depends(session_dependency),
    embedder: Embedder | None = Depends(embedder_dependency),
    settings: Settings = Depends(settings_dependency),
) -> SearchResponse:
    hits, warnings = search_documents(
        session,
        q,
        mode=mode,
        embedder=embedder,
        filters=SearchFilters(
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
        ),
        limit=limit,
        min_similarity=settings.search_min_similarity,
    )
    if not hits:
        return SearchResponse(query=q, mode=mode, items=[], warnings=warnings)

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
    current_join = and_(
        Extraction.document_id == Document.id,
        Extraction.is_current.is_(True),
    )
    rows = session.execute(
        select(
            Document,
            Extraction,
            func.coalesce(issue_counts.c.errors, 0),
            func.coalesce(issue_counts.c.warnings, 0),
            func.coalesce(issue_counts.c.infos, 0),
        )
        .outerjoin(Extraction, current_join)
        .outerjoin(issue_counts, issue_counts.c.extraction_id == Extraction.id)
        .where(Document.id.in_([hit.document_id for hit in hits]))
    ).all()
    summaries = {
        document.id: _summary(
            document,
            extraction,
            IssueCounts(error=errors, warning=warnings_count, info=infos),
        )
        for document, extraction, errors, warnings_count, infos in rows
    }
    return SearchResponse(
        query=q,
        mode=mode,
        items=[
            SearchResultItem(
                document=summaries[hit.document_id],
                score=hit.score,
                matched_by=hit.matched_by,
                keyword_score=hit.keyword_score,
                similarity=hit.similarity,
                snippet=hit.snippet,
            )
            for hit in hits
        ],
        warnings=warnings,
    )
