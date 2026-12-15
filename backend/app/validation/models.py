"""Pydantic models for invoice validation results."""

from datetime import date
from decimal import Decimal
from typing import Literal

from pydantic import BaseModel, Field, model_validator

Severity = Literal["error", "warning", "info"]


class ValidationIssue(BaseModel):
    code: str
    severity: Severity
    field: str | None = None
    message: str
    details: dict[str, str] = Field(default_factory=dict)


class ValidationResult(BaseModel):
    status: Literal["valid", "needs_review"] = "valid"
    issues: list[ValidationIssue] = Field(default_factory=list)

    @model_validator(mode="after")
    def set_status_from_issues(self) -> "ValidationResult":
        self.status = "needs_review" if self.needs_review else "valid"
        return self

    @property
    def needs_review(self) -> bool:
        return any(issue.severity in {"error", "warning"} for issue in self.issues)

    def codes(self) -> set[str]:
        return {issue.code for issue in self.issues}


class KnownInvoice(BaseModel):
    document_id: str
    supplier_name: str | None = None
    invoice_number: str | None = None
    total: Decimal | None = None
    invoice_date: date | None = None
