import csv
import importlib.util
import json
import re
import sys
from decimal import Decimal, ROUND_HALF_UP
from pathlib import Path

import pytest
import pymupdf

ROOT = Path(__file__).resolve().parents[2]
GENERATOR_PATH = ROOT / "evaluation" / "generate_dataset.py"
SPEC = importlib.util.spec_from_file_location("dataset_generator", GENERATOR_PATH)
generator = importlib.util.module_from_spec(SPEC)
assert SPEC.loader is not None
SPEC.loader.exec_module(generator)

sys.path.insert(0, str(ROOT / "backend"))

from app.errors import ProcessingError
from app.processing.models import FileType
from app.processing.pdf_reader import read_pdf, pages_needing_ocr
from app.processing.pipeline import process_file


COUNTS = {
    "digital_clean": 8,
    "digital_multipage": 3,
    "scanned_pdf": 6,
    "images": 5,
    "spreadsheets": 8,
    "missing_fields": 5,
    "math_errors": 4,
    "duplicates": 2,
    "european_format": 2,
    "ambiguous_date": 2,
    "tricky": 3,
    "corrupted": 4,
}


def generate(tmp_path: Path, seed: int = 1) -> dict:
    return generator.generate(tmp_path, seed=seed)


def test_category_counts_and_references(tmp_path) -> None:
    labels = generate(tmp_path)
    actual_counts = {
        category: sum(
            1 for entry in labels.values()
            if entry["category"] == category
        )
        for category in COUNTS
    }
    assert actual_counts == COUNTS
    assert len(labels) == sum(COUNTS.values())

    for relative in labels:
        assert (tmp_path / relative).is_file()


def test_deterministic_labels(tmp_path) -> None:
    first = tmp_path / "first"
    second = tmp_path / "second"
    labels_one = generate(first)
    labels_two = generate(second)
    assert labels_one == labels_two


def test_invoice_arithmetic_and_math_category(tmp_path) -> None:
    labels = generate(tmp_path)
    for relative, entry in labels.items():
        invoice = entry["invoice"]
        if invoice is None:
            continue
        line_items = invoice["line_items"]
        if entry["category"] in {"math_errors", "missing_fields"}:
            if entry["category"] == "missing_fields":
                continue
            issues = set(entry["expected_validation_issues"])
            assert (
                "line_amount_mismatch" in issues
                or "subtotal_mismatch" in issues
                or "total_mismatch" in issues
            )
            continue

        line_amounts = [Decimal(item["amount"]) for item in line_items]
        subtotal = Decimal(invoice["subtotal"]) if invoice["subtotal"] is not None else None
        total = Decimal(invoice["total"]) if invoice["total"] is None else Decimal(invoice["total"])
        tax = Decimal(invoice["tax"]) if invoice["tax"] is not None else None

        assert sum(line_amounts, Decimal("0")) == subtotal
        if tax is not None:
            assert Decimal(invoice["total"]) == subtotal + tax
        for item in line_items:
            expected = (
                Decimal(item["quantity"]) * Decimal(item["unit_price"])
            ).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)
            assert expected == Decimal(item["amount"])


def test_digital_pdf_csv_xlsx_xls_readable(tmp_path) -> None:
    labels = generate(tmp_path)
    for relative, entry in labels.items():
        suffix = Path(relative).suffix.lower()
        if entry["category"] in {"digital_clean", "digital_multipage"} and suffix == ".pdf":
            document = process_file(tmp_path / relative, FileType.pdf)
            assert document.full_text
        elif entry["category"] in {"spreadsheets"} and suffix == ".csv":
            document = process_file(tmp_path / relative, FileType.csv)
            assert document.full_text
        elif entry["category"] in {"spreadsheets"} and suffix == ".xlsx":
            document = process_file(tmp_path / relative, FileType.xlsx)
            assert document.full_text
        elif entry["category"] in {"spreadsheets"} and suffix == ".xls":
            document = process_file(tmp_path / relative, FileType.xls)
            assert document.full_text

    for relative, entry in labels.items():
        if entry["category"] in {"digital_clean", "european_format", "tricky"}:
            if entry["invoice"] is not None and entry["printed"]["total"]:
                document = process_file(tmp_path / relative, FileType.pdf)
                assert entry["printed"]["total"] in document.full_text


def test_scanned_pdfs_need_ocr(tmp_path) -> None:
    labels = generate(tmp_path)
    for relative, entry in labels.items():
        if entry["category"] == "scanned_pdf":
            document = read_pdf(tmp_path / relative)
            with pymupdf.open(tmp_path / relative) as pdf:
                assert len(pages_needing_ocr(document)) == pdf.page_count


def test_corrupted_files_raise_labelled_errors(tmp_path) -> None:
    labels = generate(tmp_path)
    for relative, entry in labels.items():
        if entry["category"] != "corrupted":
            continue
        suffix = Path(relative).suffix.lower()
        file_type = FileType.image if suffix in {".png", ".jpg", ".jpeg", ".tif", ".tiff"} else FileType.pdf
        with pytest.raises(ProcessingError) as error:
            process_file(tmp_path / relative, file_type)
        assert error.value.code == entry["expected_error_code"]


def test_names_come_from_fictional_pools(tmp_path) -> None:
    labels = generate(tmp_path)
    pools = set(generator.SUPPLIERS) | set(generator.CUSTOMERS)
    for entry in labels.values():
        invoice = entry["invoice"]
        if invoice is None:
            continue
        assert invoice["supplier_name"] in generator.SUPPLIERS
        if invoice["customer_name"] is not None:
            assert invoice["customer_name"] in generator.CUSTOMERS
