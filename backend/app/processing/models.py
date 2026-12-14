from enum import Enum

from pydantic import BaseModel, Field


class FileType(str, Enum):
    pdf = "pdf"
    image = "image"
    xlsx = "xlsx"
    xls = "xls"
    csv = "csv"


class PageSource(str, Enum):
    text = "text"
    ocr = "ocr"
    sheet = "sheet"


class Page(BaseModel):
    page_number: int = Field(ge=1)
    text: str
    source: PageSource
    ocr_confidence: float | None = Field(default=None, ge=0, le=1)
    warnings: list[str] = Field(default_factory=list)


class Table(BaseModel):
    sheet_name: str
    headers: list[str]
    rows: list[list[str | None]]

    @property
    def row_count(self) -> int:
        return len(self.rows)


class NormalizedDocument(BaseModel):
    """Common output format required from every PDF, OCR, and spreadsheet reader."""

    filename: str
    file_type: FileType
    pages: list[Page]
    tables: list[Table] = Field(default_factory=list)
    warnings: list[str] = Field(default_factory=list)

    @property
    def page_count(self) -> int:
        return len(self.pages)

    @property
    def full_text(self) -> str:
        return "\n\n".join(
            f"--- Page {page.page_number} ---\n{page.text}" for page in self.pages
        )

    @property
    def is_empty(self) -> bool:
        return not self.tables and all(not page.text.strip() for page in self.pages)
