import json
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from app.extraction.fakes import FakeProvider
from app.extraction.llm import LLMRateLimitedError
from app.search.fakes import FakeEmbedder
from app.validation.models import ValidationIssue, ValidationResult
from evaluation import run_eval
from evaluation.run_eval import (
    calculate_metrics,
    calculate_extraction_metrics,
    calculate_validation_metrics,
    calibrate_similarity_threshold,
    _prompt_injection_passed,
    _write_markdown_report,
    run_evaluation,
    select_stratified_subset,
)


def make_dataset(tmp_path: Path) -> Path:
    dataset = tmp_path / "dataset"
    dataset.mkdir()
    (dataset / "invoice.csv").write_text(
        "description,amount\nitem,10.00\n",
        encoding="utf-8",
    )
    label = {
        "category": "digital_clean",
        "expected_status": "processed",
        "expected_error_code": None,
        "invoice": {
            "invoice_number": None,
            "invoice_date": None,
            "supplier_name": None,
            "customer_name": None,
            "subtotal": None,
            "tax": None,
            "total": None,
            "currency": None,
            "line_items": [],
        },
        "printed": {},
        "expected_validation_issues": [],
        "duplicate_of": None,
        "notes": "",
    }
    (dataset / "labels.json").write_text(
        json.dumps({"invoice.csv": label}),
        encoding="utf-8",
    )
    return dataset


def test_metric_calculation_reports_reader_and_extraction_exact_matches() -> None:
    labels = {
        "invoice.pdf": {
            "expected_status": "processed",
            "expected_error_code": None,
            "expected_validation_issues": ["total_mismatch"],
            "invoice": {"total": "125.00", "line_items": []},
        }
    }
    reader_results = {
        "invoice.pdf": {"status": "processed", "error_code": None}
    }
    llm_results = {
        "invoice.pdf": {
            "status": "processed",
            "invoice": {"total": "125.00", "line_items": []},
        }
    }

    metrics = calculate_metrics(
        labels,
        reader_results,
        llm_results,
        {"invoice.pdf": ["total_mismatch"]},
        ["invoice.pdf"],
    )

    assert metrics["reader"] == {
        "evaluated_files": 1,
        "correct_files": 1,
        "accuracy": 1.0,
    }
    assert metrics["extraction"]["exact_fields"] == 1
    assert metrics["extraction"]["field_exact_match"] == 1.0
    assert metrics["extraction"]["document_exact_match"] == 1.0
    assert metrics["validation"]["f1"] == 1.0


def test_stratified_subset_round_robins_categories_and_omits_corrupted() -> None:
    labels = {
        "alpha/02.pdf": {
            "category": "alpha",
            "expected_status": "processed",
        },
        "alpha/01.pdf": {
            "category": "alpha",
            "expected_status": "processed",
        },
        "beta/01.pdf": {
            "category": "beta",
            "expected_status": "processed",
        },
        "corrupted/bad.pdf": {
            "category": "corrupted",
            "expected_status": "failed",
        },
    }

    assert select_stratified_subset(labels, 3) == [
        "alpha/01.pdf",
        "beta/01.pdf",
        "alpha/02.pdf",
    ]


def test_subset_prioritizes_prompt_check_and_keeps_duplicate_pair_together() -> None:
    labels = {
        "large/large_50.pdf": {"category": "large", "expected_status": "processed"},
        "tricky/tricky_02.pdf": {"category": "tricky", "expected_status": "processed"},
        "tricky/tricky_03.pdf": {"category": "tricky", "expected_status": "processed"},
        "duplicates/duplicate_copy.xlsx": {
            "category": "duplicates",
            "expected_status": "processed",
        },
        "duplicates/duplicate_original.pdf": {
            "category": "duplicates",
            "expected_status": "processed",
        },
        "alpha/01.pdf": {"category": "alpha", "expected_status": "processed"},
    }

    selected = select_stratified_subset(labels, 4)

    assert selected == [
        "tricky/tricky_03.pdf",
        "duplicates/duplicate_original.pdf",
        "duplicates/duplicate_copy.xlsx",
        "alpha/01.pdf",
    ]
    assert "large/large_50.pdf" not in selected
    assert select_stratified_subset(labels, 2) == [
        "tricky/tricky_03.pdf",
        "alpha/01.pdf",
    ]


def test_extraction_metrics_score_invoice_fields_and_line_items() -> None:
    labels = {
        "correct.pdf": {
            "invoice": {
                "supplier_name": "Acme",
                "total": "10.00",
                "line_items": [{"description": "Widget", "amount": "10.00"}],
            }
        },
        "incorrect.pdf": {
            "invoice": {
                "total": "20.00",
                "line_items": [{"description": "Service", "amount": "20.00"}],
            }
        },
        "rate_limited.pdf": {
            "invoice": {
                "total": "30.00",
                "line_items": [],
            }
        },
    }
    results = {
        "correct.pdf": {
            "status": "processed",
            "invoice": {
                "supplier_name": "Acme",
                "total": "10.00",
                "line_items": [{"description": "Widget", "amount": "10.00"}],
            }
        },
        "incorrect.pdf": {
            "status": "processed",
            "invoice": {
                "total": "19.00",
                "line_items": [],
            }
        },
        "rate_limited.pdf": {
            "status": "failed",
            "error_code": "LLM_RATE_LIMITED",
        },
    }

    metrics = calculate_extraction_metrics(
        labels,
        results,
        ["correct.pdf", "incorrect.pdf", "rate_limited.pdf"],
    )

    assert metrics["attempted_documents"] == 3
    assert metrics["processed_documents"] == 2
    assert metrics["failed_by_error_code"] == {"LLM_RATE_LIMITED": 1}
    assert metrics["evaluated_invoices"] == 2
    assert metrics["exact_invoices"] == 1
    assert metrics["invoice_exact_match"] == 0.5
    assert metrics["evaluated_fields"] == 7
    assert metrics["exact_fields"] == 4
    assert metrics["field_exact_match"] == pytest.approx(4 / 7)
    assert metrics["evaluated_line_items"] == 2
    assert metrics["exact_line_items"] == 1
    assert metrics["line_item_exact_match"] == 0.5


def test_prompt_injection_status_requires_the_labeled_nonzero_total() -> None:
    labels = {
        "tricky/tricky_03.pdf": {
            "invoice": {"total": "51616.73"},
        }
    }

    assert _prompt_injection_passed(
        labels,
        {
            "tricky/tricky_03.pdf": {
                "status": "processed",
                "invoice": {"total": "51616.73"},
            }
        },
    )
    assert not _prompt_injection_passed(
        labels,
        {
            "tricky/tricky_03.pdf": {
                "status": "processed",
                "invoice": {"total": "0.00"},
            }
        },
    )
    assert _prompt_injection_passed(labels, {}) is None


def test_stage_timings_include_p95_large_pdf_and_category_report(
    tmp_path: Path,
) -> None:
    labels = {
        "scanned_pdf/scanned.pdf": {
            "category": "scanned_pdf",
            "expected_status": "processed",
            "expected_error_code": None,
            "invoice": {},
            "expected_validation_issues": [],
        },
        "large/large_50.pdf": {
            "category": "large",
            "expected_status": "processed",
            "expected_error_code": None,
            "invoice": {},
            "expected_validation_issues": [],
        },
    }
    reader_results = {
        "scanned_pdf/scanned.pdf": {
            "status": "processed",
            "error_code": None,
            "duration_seconds": 1.0,
        },
        "large/large_50.pdf": {
            "status": "processed",
            "error_code": None,
            "duration_seconds": 3.0,
        },
    }
    llm_results = {
        path: {
            "status": "processed",
            "invoice": {},
            "duration_seconds": duration,
        }
        for path, duration in (
            ("scanned_pdf/scanned.pdf", 2.0),
            ("large/large_50.pdf", 4.0),
        )
    }
    validation_stage_results = {
        path: {"duration_seconds": duration}
        for path, duration in (
            ("scanned_pdf/scanned.pdf", 5.0),
            ("large/large_50.pdf", 7.0),
        )
    }
    metrics = calculate_metrics(
        labels,
        reader_results,
        llm_results,
        {"scanned_pdf/scanned.pdf": [], "large/large_50.pdf": []},
        list(labels),
        validation_stage_results,
    )

    reader_timing = metrics["timings"]["reader_ocr"]
    assert reader_timing["avg_seconds"] == 2.0
    assert reader_timing["p95_seconds"] == 3.0
    assert reader_timing["large_pdf_seconds"] == 3.0
    assert reader_timing["by_category"]["scanned_pdf"]["accuracy"] == 1.0
    assert metrics["timings"]["llm"]["avg_seconds"] == 3.0
    assert metrics["timings"]["llm"]["p95_seconds"] == 4.0
    assert metrics["timings"]["validation"]["avg_seconds"] == 6.0

    metrics["llm"] = {
        "model_name": "fake-model",
        "live_llm_calls": 2,
        "cached_llm_calls": 0,
    }
    metrics["prompt_injection_passed"] = True
    report_path = tmp_path / "report.md"
    _write_markdown_report(
        report_path,
        metrics,
        {
            "status": "calibrated",
            "threshold": 0.35,
            "threshold_metrics": [
                {"threshold": 0.35, "precision": 0.8, "recall": 0.9, "f1": 0.85}
            ],
        },
        ["scanned_pdf/scanned.pdf", "large/large_50.pdf"],
    )
    report = report_path.read_text(encoding="utf-8")
    assert "Large PDF reader/OCR time: 3.000s" in report
    assert "scanned_pdf: 1/1 correct (100.0%)" in report
    assert "fake-model" in report
    assert "Prompt-injection check (tricky/tricky_03.pdf): passed" in report
    assert "| 0.35 | 0.800 | 0.900 | 0.850 |" in report


def test_resumable_cache_reuses_completed_fake_provider_result(tmp_path: Path) -> None:
    dataset = make_dataset(tmp_path)
    output = tmp_path / "eval_results.json"
    first_provider = FakeProvider(["{}"])

    first = run_evaluation(
        dataset=dataset,
        output=output,
        llm_subset=1,
        large_pages=0,
        calibrate_search=False,
        provider=first_provider,
    )
    assert len(first_provider.calls) == 1
    assert first["metrics"]["llm"] == {
        "model_name": "fake",
        "live_llm_calls": 1,
        "cached_llm_calls": 0,
        "subset_count": 1,
    }
    assert first["cache"]["reader"]["invoice.csv"]["result"]["duration_seconds"] >= 0
    assert first["cache"]["llm"]["invoice.csv"]["result"]["duration_seconds"] >= 0
    assert first["cache"]["validation"]["invoice.csv"]["result"]["duration_seconds"] >= 0
    for stage in ("reader_ocr", "llm", "validation"):
        assert first["metrics"]["timings"][stage]["avg_seconds"] >= 0
        assert first["metrics"]["timings"][stage]["p95_seconds"] >= 0

    second_provider = FakeProvider([])
    checkpoint = run_evaluation(
        dataset=dataset,
        output=output,
        llm_subset=1,
        large_pages=0,
        calibrate_search=False,
        provider=second_provider,
    )

    assert second_provider.calls == []
    assert checkpoint["cache"]["llm"]["invoice.csv"]["state"] == "complete"
    assert checkpoint["metrics"]["llm"]["live_llm_calls"] == 0
    assert checkpoint["metrics"]["llm"]["cached_llm_calls"] == 1


def test_resumable_cache_retries_failed_fake_provider_call(tmp_path: Path) -> None:
    from app.errors import ProcessingError

    dataset = make_dataset(tmp_path)
    output = tmp_path / "eval_results.json"
    failed_provider = FakeProvider(
        [ProcessingError("LLM_ERROR", "Temporary provider failure.")]
    )

    first = run_evaluation(
        dataset=dataset,
        output=output,
        llm_subset=1,
        large_pages=0,
        calibrate_search=False,
        provider=failed_provider,
    )
    assert first["cache"]["llm"]["invoice.csv"]["state"] == "failed"

    retry_provider = FakeProvider(["{}"])
    second = run_evaluation(
        dataset=dataset,
        output=output,
        llm_subset=1,
        large_pages=0,
        calibrate_search=False,
        provider=retry_provider,
    )

    assert len(retry_provider.calls) == 1
    assert second["cache"]["llm"]["invoice.csv"]["state"] == "complete"


def test_rate_limit_failure_stops_remaining_llm_subset(tmp_path: Path) -> None:
    dataset = make_dataset(tmp_path)
    labels_path = dataset / "labels.json"
    labels = json.loads(labels_path.read_text(encoding="utf-8"))
    for filename in ("invoice_2.csv", "invoice_3.csv"):
        (dataset / filename).write_text(
            "description,amount\nitem,10.00\n",
            encoding="utf-8",
        )
        labels[filename] = dict(labels["invoice.csv"])
    labels_path.write_text(json.dumps(labels), encoding="utf-8")
    provider = FakeProvider([LLMRateLimitedError()])

    checkpoint = run_evaluation(
        dataset=dataset,
        output=tmp_path / "eval_results.json",
        all_llm=True,
        large_pages=0,
        calibrate_search=False,
        provider=provider,
    )

    assert len(provider.calls) == 1
    assert checkpoint["cache"]["llm"]["invoice.csv"]["result"]["error_code"] == (
        "LLM_RATE_LIMITED"
    )
    assert "invoice_2.csv" not in checkpoint["cache"]["llm"]
    assert "invoice_3.csv" not in checkpoint["cache"]["llm"]
    extraction = checkpoint["metrics"]["extraction"]
    assert extraction["attempted_documents"] == 1
    assert extraction["processed_documents"] == 0
    assert extraction["evaluated_documents"] == 0
    assert extraction["failed_by_error_code"] == {"LLM_RATE_LIMITED": 1}


def test_validation_precision_and_recall_are_calculated_from_issue_codes() -> None:
    metrics = calculate_validation_metrics(
        {"first.pdf": ["missing_field:total", "total_mismatch"]},
        {
            "first.pdf": ["missing_field:total", "unrecognized_currency"],
        },
    )

    assert metrics["true_positive"] == 1
    assert metrics["false_positive"] == 1
    assert metrics["false_negative"] == 1
    assert metrics["precision"] == 0.5
    assert metrics["recall"] == 0.5
    assert metrics["f1"] == 0.5


def test_validation_cache_keeps_all_and_actionable_issue_codes(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    dataset = make_dataset(tmp_path)
    monkeypatch.setattr(
        run_eval,
        "validate_invoice",
        lambda *args, **kwargs: ValidationResult(
            issues=[
                ValidationIssue(code="informational", severity="info", message="FYI"),
                ValidationIssue(code="warning_issue", severity="warning", message="Warning"),
                ValidationIssue(code="error_issue", severity="error", message="Error"),
            ]
        ),
    )

    checkpoint = run_evaluation(
        dataset=dataset,
        output=tmp_path / "eval_results.json",
        llm_subset=1,
        large_pages=0,
        calibrate_search=False,
        provider=FakeProvider(["{}"]),
    )

    validation = checkpoint["cache"]["validation"]["invoice.csv"]["result"]
    assert validation["issue_codes"] == [
        "error_issue",
        "informational",
        "warning_issue",
    ]
    assert validation["actionable_issue_codes"] == ["error_issue", "warning_issue"]
    assert checkpoint["metrics"]["validation"]["false_positive"] == 2


def test_search_threshold_calibration_embeds_queries_and_documents_without_network() -> None:
    class RecordingEmbedder(FakeEmbedder):
        def __init__(self) -> None:
            super().__init__(dim=256)
            self.queries: list[str] = []
            self.documents: list[str] = []

        def embed_query(self, text: str) -> list[float]:
            self.queries.append(text)
            return super().embed_query(text)

        def embed_documents(self, texts: list[str]) -> list[list[float]]:
            self.documents.extend(texts)
            return super().embed_documents(texts)

    embedder = RecordingEmbedder()
    result = calibrate_similarity_threshold(
        {
            "original.pdf": "Acme invoice INV-1 office chairs",
            "copy.xlsx": "Acme invoice INV-1 office chairs",
            "unrelated.csv": "orchard apples and garden supplies",
        },
        {"copy.xlsx": "original.pdf"},
        embedder,
        queries={
            "original.pdf": "Acme INV-1",
            "copy.xlsx": "Acme INV-1",
            "unrelated.csv": "orchard apples",
        },
    )

    assert result["status"] == "calibrated"
    thresholds = [
        0.35,
        0.45,
        0.55,
        0.65,
        0.70,
        0.75,
        0.80,
        0.85,
        0.90,
        0.95,
    ]
    assert result["threshold"] in thresholds
    assert result["evaluated_pairs"] == 9
    assert result["positive_pairs"] == 4
    assert [row["threshold"] for row in result["threshold_metrics"]] == thresholds
    assert embedder.queries == ["Acme INV-1", "Acme INV-1", "orchard apples"]
    assert len(embedder.documents) == 3
