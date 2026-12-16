"""Request and response models for the HTTP API."""

from datetime import date, datetime
from decimal import Decimal
from typing import Any
from uuid import UUID

from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    condecimal,
    field_validator,
)


class APIModel(BaseModel):
    model_config = ConfigDict(extra="forbid")


class ErrorDetail(APIModel):
    code: str
    message: str


class ErrorEnvelope(APIModel):
    error: ErrorDetail


class HealthResponse(APIModel):
    status: str
    database: str


class InvoiceBrief(APIModel):
    invoice_number: str | None
    invoice_date: date | None
    supplier_name: str | None
    customer_name: str | None
    total: Decimal | None
    currency: str | None


class IssueCounts(APIModel):
    error: int = 0
    warning: int = 0
    info: int = 0


class DocumentSummary(APIModel):
    id: UUID
    original_filename: str
    file_type: str
    size_bytes: int
    status: str
    review_state: str
    error_code: str | None
    error_message: str | None
    page_count: int | None
    attempts: int
    created_at: datetime
    processed_at: datetime | None
    invoice: InvoiceBrief | None
    issue_counts: IssueCounts


class DocumentList(APIModel):
    items: list[DocumentSummary]
    total: int
    limit: int
    offset: int


class SearchResultItem(APIModel):
    document: DocumentSummary
    score: float
    matched_by: list[str]
    keyword_score: float | None
    similarity: float | None
    snippet: str | None


class SearchResponse(APIModel):
    query: str
    mode: str
    items: list[SearchResultItem]
    warnings: list[str]


class UploadItemResult(APIModel):
    filename: str
    id: UUID | None
    status: str | None
    error: ErrorDetail | None
    same_content_as: list[UUID] = Field(default_factory=list)


class UploadResponse(APIModel):
    items: list[UploadItemResult]


class StatusResponse(APIModel):
    status: str
    review_state: str
    progress_stage: str | None
    progress_current: int
    progress_total: int
    error_code: str | None
    error_message: str | None
    attempts: int
    updated_at: datetime


class ExtractionOut(APIModel):
    id: UUID
    version: int
    source: str
    is_current: bool
    created_at: datetime
    model_name: str | None
    prompt_version: str | None
    llm_calls: int
    input_tokens: int | None
    output_tokens: int | None
    result: dict[str, Any]


class IssueOut(APIModel):
    id: UUID
    code: str
    severity: str
    field: str | None
    message: str
    details: dict[str, str]
    created_at: datetime


class DocumentDetail(DocumentSummary):
    progress_stage: str | None
    progress_current: int
    progress_total: int
    extraction: ExtractionOut | None
    issues: list[IssueOut]


class PageOut(APIModel):
    page_number: int
    source: str
    ocr_confidence: float | None
    warnings: list[str]
    text: str


class EventOut(APIModel):
    id: UUID
    event_type: str
    message: str | None
    details: dict[str, str]
    created_at: datetime


class ExtractionVersionOut(APIModel):
    id: UUID
    version: int
    source: str
    is_current: bool
    created_at: datetime
    model_name: str | None
    prompt_version: str | None
    llm_calls: int
    input_tokens: int | None
    output_tokens: int | None


class StatsResponse(APIModel):
    total_documents: int
    by_status: dict[str, int]
    by_review_state: dict[str, int]
    failed_by_error_code: dict[str, int]
    average_processing_seconds: float | None
    maximum_processing_seconds: float | None
    total_llm_calls: int
    total_input_tokens: int
    total_output_tokens: int


Money = condecimal(max_digits=18, decimal_places=2)
LineDecimal = condecimal(max_digits=18, decimal_places=6)


class CorrectionFields(APIModel):
    invoice_number: str | None = Field(default=None, max_length=200)
    invoice_date: date | None = None
    supplier_name: str | None = Field(default=None, max_length=200)
    customer_name: str | None = Field(default=None, max_length=200)
    subtotal: Money | None = None
    tax: Money | None = None
    total: Money | None = None
    currency: str | None = Field(default=None, max_length=200)

    @field_validator(
        "invoice_number", "supplier_name", "customer_name", "currency", mode="before"
    )
    @classmethod
    def strip_optional_strings(cls, value: object) -> object:
        if isinstance(value, str):
            stripped = value.strip()
            return stripped or None
        return value

    @field_validator("invoice_date", mode="before")
    @classmethod
    def blank_date_is_null(cls, value: object) -> object:
        return None if isinstance(value, str) and not value.strip() else value


class CorrectionLineItem(APIModel):
    description: str | None = Field(default=None, max_length=200)
    quantity: LineDecimal | None = None
    unit_price: LineDecimal | None = None
    amount: Money | None = None

    @field_validator("description", mode="before")
    @classmethod
    def strip_description(cls, value: object) -> object:
        if isinstance(value, str):
            stripped = value.strip()
            return stripped or None
        return value


class CorrectionRequest(APIModel):
    expected_version: int = Field(ge=1)
    fields: CorrectionFields = Field(default_factory=CorrectionFields)
    line_items: list[CorrectionLineItem] = Field(default_factory=list)
    note: str | None = Field(default=None, max_length=500)
    mark_reviewed: bool = True

    @field_validator("line_items", mode="before")
    @classmethod
    def reject_null_line_items(cls, value: object) -> object:
        if value is None:
            raise ValueError("line_items must be a list when provided")
        return value

    @field_validator("note", mode="before")
    @classmethod
    def strip_note(cls, value: object) -> object:
        if isinstance(value, str):
            stripped = value.strip()
            return stripped or None
        return value


class ReprocessRequest(APIModel):
    force: bool = False


class ReprocessFailedRequest(APIModel):
    error_codes: list[str] | None = None
    limit: int = Field(default=50, ge=1, le=200)


class ReprocessFailedResponse(APIModel):
    requeued: int
    skipped: int
    document_ids: list[UUID]


class ReprocessResponse(APIModel):
    document_id: UUID
    job_id: UUID
    status: str
