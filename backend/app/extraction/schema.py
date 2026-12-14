"""Structured schemas for LLM extraction and normalized invoices."""

from datetime import date
from decimal import Decimal
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

Certainty = Literal["high", "medium", "low"]

FIELD_NAMES = (
    "invoice_number",
    "invoice_date",
    "supplier_name",
    "customer_name",
    "subtotal",
    "tax",
    "total",
    "currency",
)


class LlmField(BaseModel):
    """A raw document value with its confidence and textual evidence."""

    value: str | None = None
    certainty: Certainty | None = None
    evidence: str | None = None


class LlmLineItem(BaseModel):
    """A line item as written in the document."""

    description: str | None = None
    quantity: str | None = None
    unit_price: str | None = None
    amount: str | None = None


class LlmInvoiceExtraction(BaseModel):
    """The partial, raw invoice structure returned by an LLM."""

    model_config = ConfigDict(extra="ignore")

    invoice_number: LlmField = Field(default_factory=LlmField)
    invoice_date: LlmField = Field(default_factory=LlmField)
    supplier_name: LlmField = Field(default_factory=LlmField)
    customer_name: LlmField = Field(default_factory=LlmField)
    subtotal: LlmField = Field(default_factory=LlmField)
    tax: LlmField = Field(default_factory=LlmField)
    total: LlmField = Field(default_factory=LlmField)
    currency: LlmField = Field(default_factory=LlmField)
    line_items: list[LlmLineItem] = Field(default_factory=list)
    notes: str | None = None


class FieldMeta(BaseModel):
    """Validation and evidence metadata for a normalized scalar field."""

    raw: str | None = None
    certainty: Certainty | None = None
    evidence: str | None = None
    grounded: bool | None = None
    issues: list[str] = Field(default_factory=list)


class LineItem(BaseModel):
    """A normalized invoice line item with its raw values."""

    description: str | None = None
    quantity: Decimal | None = None
    unit_price: Decimal | None = None
    amount: Decimal | None = None
    raw: dict[str, str | None] = Field(default_factory=dict)


class InvoiceExtraction(BaseModel):
    """Normalized invoice fields and extraction metadata."""

    invoice_number: str | None = None
    invoice_date: date | None = None
    supplier_name: str | None = None
    customer_name: str | None = None
    subtotal: Decimal | None = None
    tax: Decimal | None = None
    total: Decimal | None = None
    currency: str | None = None
    line_items: list[LineItem] = Field(default_factory=list)
    field_meta: dict[str, FieldMeta] = Field(default_factory=dict)
    warnings: list[str] = Field(default_factory=list)
    model_name: str | None = None
    prompt_version: str | None = None
