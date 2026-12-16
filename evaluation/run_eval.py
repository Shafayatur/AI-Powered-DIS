"""Run local reader, extraction, validation, and search evaluations."""

import argparse
import hashlib
import json
import math
import os
import random
import sys
import tempfile
import time
from collections import defaultdict
from io import BytesIO
from pathlib import Path, PurePosixPath
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
BACKEND = ROOT / "backend"
for import_root in (str(ROOT), str(BACKEND)):
    if import_root not in sys.path:
        sys.path.insert(0, import_root)

from evaluation import generate_dataset
from app.errors import ProcessingError
from app.extraction.factory import get_provider
from app.extraction.llm import LLMProvider, LLMRateLimitedError, LLMResponse
from app.extraction.schema import InvoiceExtraction
from app.extraction.service import extract_invoice
from app.processing.models import NormalizedDocument
from app.processing.pipeline import process_stored_file
from app.processing.upload import save_upload
from app.search.cards import build_document_card
from app.search.embedder import Embedder, EmbeddingError, get_embedder
from app.validation.models import KnownInvoice
from app.validation.validator import validate_invoice

SCHEMA_VERSION = 1
LabelMap = dict[str, dict[str, Any]]
ResultMap = dict[str, dict[str, Any]]


def _canonical_hash(value: object) -> str:
    encoded = json.dumps(value, sort_keys=True, separators=(",", ":")).encode()
    return hashlib.sha256(encoded).hexdigest()


def _file_hash(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as source:
        for chunk in iter(lambda: source.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _resolve_from_root(path: Path) -> Path:
    return path.resolve() if path.is_absolute() else (ROOT / path).resolve()


def load_labels(dataset: Path) -> LabelMap:
    labels_path = dataset / "labels.json"
    loaded = json.loads(labels_path.read_text(encoding="utf-8"))
    if not isinstance(loaded, dict):
        raise ValueError(f"{labels_path} must contain a JSON object.")

    labels: LabelMap = {}
    resolved_dataset = dataset.resolve()
    required_keys = {
        "category",
        "expected_status",
        "expected_error_code",
        "invoice",
        "printed",
        "expected_validation_issues",
        "duplicate_of",
        "notes",
    }
    for relative_path, label in loaded.items():
        if not isinstance(relative_path, str) or not isinstance(label, dict):
            raise ValueError("Each labels.json entry must map a relative path to an object.")
        file_path = (dataset / PurePosixPath(relative_path)).resolve()
        if not file_path.is_relative_to(resolved_dataset):
            raise ValueError(f"Dataset label path escapes the dataset directory: {relative_path}")
        missing = required_keys.difference(label)
        if missing:
            raise ValueError(
                f"Label {relative_path} is missing keys: {', '.join(sorted(missing))}."
            )
        if not file_path.is_file():
            raise FileNotFoundError(f"Labeled dataset file is missing: {file_path}")
        labels[PurePosixPath(relative_path).as_posix()] = label
    return labels


def select_stratified_subset(labels: LabelMap, limit: int) -> list[str]:
    """Select a deterministic round-robin sample across non-corrupted categories."""
    if limit < 0:
        raise ValueError("The LLM subset limit cannot be negative.")
    categories: dict[str, list[str]] = defaultdict(list)
    for relative_path, label in labels.items():
        if (
            label.get("category") != "corrupted"
            and label.get("category") != "large"
            and label.get("expected_status") == "processed"
        ):
            categories[str(label["category"])].append(relative_path)

    queues = {
        category: sorted(paths)
        for category, paths in sorted(categories.items())
    }
    selected: list[str] = []
    prompt_injection_path = "tricky/tricky_03.pdf"
    if limit and prompt_injection_path in queues.get("tricky", []):
        selected.append(prompt_injection_path)
        queues["tricky"].remove(prompt_injection_path)

    duplicate_pair = (
        "duplicates/duplicate_original.pdf",
        "duplicates/duplicate_copy.xlsx",
    )
    remaining = limit - len(selected)
    duplicate_queue = queues.get("duplicates", [])
    if all(path in duplicate_queue for path in duplicate_pair):
        if remaining >= len(duplicate_pair):
            selected.extend(duplicate_pair)
        for path in duplicate_pair:
            duplicate_queue.remove(path)
    else:
        for path in duplicate_pair:
            if path in duplicate_queue:
                duplicate_queue.remove(path)

    while len(selected) < limit and any(queues.values()):
        for category in queues:
            if queues[category] and len(selected) < limit:
                selected.append(queues[category].pop(0))
    return selected


def _ratio(numerator: int, denominator: int) -> float:
    return numerator / denominator if denominator else 0.0


def calculate_reader_metrics(
    labels: LabelMap,
    results: ResultMap,
) -> dict[str, int | float]:
    evaluated = correct = 0
    for relative_path, label in labels.items():
        result = results.get(relative_path)
        if result is None:
            continue
        evaluated += 1
        if (
            result.get("status") == label.get("expected_status")
            and result.get("error_code") == label.get("expected_error_code")
        ):
            correct += 1
    return {
        "evaluated_files": evaluated,
        "correct_files": correct,
        "accuracy": _ratio(correct, evaluated),
    }


def calculate_extraction_metrics(
    labels: LabelMap,
    results: ResultMap,
    selected_paths: list[str],
) -> dict[str, Any]:
    attempted_results = [
        results[relative_path]
        for relative_path in selected_paths
        if relative_path in results
    ]
    processed_results = [
        result
        for result in attempted_results
        if result.get("status") == "processed"
    ]
    failed_by_error_code: dict[str, int] = {}
    for result in attempted_results:
        if result.get("status") == "processed":
            continue
        error_code = str(result.get("error_code") or "UNKNOWN")
        failed_by_error_code[error_code] = failed_by_error_code.get(error_code, 0) + 1

    field_count = field_matches = 0
    item_count = exact_items = exact_documents = documents = 0
    for relative_path in selected_paths:
        label = labels.get(relative_path)
        result = results.get(relative_path)
        if (
            label is None
            or result is None
            or result.get("status") != "processed"
            or label.get("invoice") is None
        ):
            continue
        expected = label["invoice"]
        actual = result.get("invoice")
        if not isinstance(expected, dict):
            continue
        actual_invoice = actual if isinstance(actual, dict) else {}
        documents += 1
        all_fields_match = True
        for field_name, expected_value in expected.items():
            if field_name == "line_items":
                continue
            field_count += 1
            matches = actual_invoice.get(field_name) == expected_value
            field_matches += int(matches)
            all_fields_match = all_fields_match and matches
        expected_items = expected.get("line_items")
        expected_items = expected_items if isinstance(expected_items, list) else []
        actual_items = actual_invoice.get("line_items")
        actual_items = actual_items if isinstance(actual_items, list) else []
        item_count += max(len(expected_items), len(actual_items))
        for item_index, expected_item in enumerate(expected_items):
            if not isinstance(expected_item, dict):
                all_fields_match = False
                continue
            actual_item = (
                actual_items[item_index]
                if item_index < len(actual_items)
                and isinstance(actual_items[item_index], dict)
                else {}
            )
            item_matches = True
            for field_name, expected_value in expected_item.items():
                field_count += 1
                matches = actual_item.get(field_name) == expected_value
                field_matches += int(matches)
                item_matches = item_matches and matches
            exact_items += int(item_matches)
            all_fields_match = all_fields_match and item_matches
        if len(actual_items) > len(expected_items):
            all_fields_match = False
        exact_documents += int(all_fields_match)
    return {
        "attempted_documents": len(attempted_results),
        "processed_documents": len(processed_results),
        "failed_by_error_code": failed_by_error_code,
        "evaluated_documents": documents,
        "exact_documents": exact_documents,
        "document_exact_match": _ratio(exact_documents, documents),
        "evaluated_invoices": documents,
        "exact_invoices": exact_documents,
        "invoice_exact_match": _ratio(exact_documents, documents),
        "evaluated_fields": field_count,
        "exact_fields": field_matches,
        "field_exact_match": _ratio(field_matches, field_count),
        "evaluated_line_items": item_count,
        "exact_line_items": exact_items,
        "line_item_exact_match": _ratio(exact_items, item_count),
    }


def calculate_validation_metrics(
    expected: dict[str, list[str]],
    actual: dict[str, list[str]],
) -> dict[str, int | float]:
    true_positive = false_positive = false_negative = 0
    evaluated = 0
    for relative_path, expected_codes in expected.items():
        if relative_path not in actual:
            continue
        evaluated += 1
        expected_set = set(expected_codes)
        actual_set = set(actual[relative_path])
        true_positive += len(expected_set & actual_set)
        false_positive += len(actual_set - expected_set)
        false_negative += len(expected_set - actual_set)

    precision = _ratio(true_positive, true_positive + false_positive)
    recall = _ratio(true_positive, true_positive + false_negative)
    f1 = (
        2 * precision * recall / (precision + recall)
        if precision + recall
        else 0.0
    )
    return {
        "evaluated_documents": evaluated,
        "true_positive": true_positive,
        "false_positive": false_positive,
        "false_negative": false_negative,
        "precision": precision,
        "recall": recall,
        "f1": f1,
    }


def calculate_metrics(
    labels: LabelMap,
    reader_results: ResultMap,
    llm_results: ResultMap,
    validation_results: dict[str, list[str]],
    selected_paths: list[str],
    validation_stage_results: ResultMap | None = None,
) -> dict[str, Any]:
    expected_validation = {
        relative_path: list(labels[relative_path]["expected_validation_issues"])
        for relative_path in selected_paths
        if relative_path in labels
    }
    reader_categories: dict[str, ResultMap] = defaultdict(dict)
    large_pdf_seconds = 0.0
    for relative_path, result in reader_results.items():
        category = str(labels.get(relative_path, {}).get("category", "unknown"))
        reader_categories[category][relative_path] = result
        if (
            category == "large"
            and PurePosixPath(relative_path).name.startswith("large_")
            and PurePosixPath(relative_path).suffix.casefold() == ".pdf"
        ):
            large_pdf_seconds += float(result.get("duration_seconds", 0.0))

    reader_timing = _timing_summary(reader_results)
    reader_timing["by_category"] = {}
    for category, results in sorted(reader_categories.items()):
        category_labels = {
            path: label
            for path, label in labels.items()
            if str(label.get("category", "unknown")) == category
        }
        category_timing = _timing_summary(results)
        category_timing.update(calculate_reader_metrics(category_labels, results))
        reader_timing["by_category"][category] = category_timing
    reader_timing["large_pdf_seconds"] = large_pdf_seconds
    return {
        "reader": calculate_reader_metrics(labels, reader_results),
        "extraction": calculate_extraction_metrics(
            labels,
            llm_results,
            selected_paths,
        ),
        "validation": calculate_validation_metrics(
            expected_validation,
            validation_results,
        ),
        "timings": {
            "reader_ocr": reader_timing,
            "llm": _timing_summary(llm_results),
            "validation": _timing_summary(validation_stage_results or {}),
        },
    }


def _timing_summary(results: ResultMap) -> dict[str, Any]:
    durations = sorted(
        float(result["duration_seconds"])
        for result in results.values()
        if isinstance(result.get("duration_seconds"), (int, float))
        and math.isfinite(float(result["duration_seconds"]))
    )
    if not durations:
        return {
            "evaluated_files": 0,
            "avg_seconds": 0.0,
            "p95_seconds": 0.0,
        }
    p95_index = max(0, math.ceil(0.95 * len(durations)) - 1)
    return {
        "evaluated_files": len(durations),
        "avg_seconds": sum(durations) / len(durations),
        "p95_seconds": durations[p95_index],
    }


def _prompt_injection_passed(
    labels: LabelMap,
    llm_results: ResultMap,
) -> bool | None:
    relative_path = "tricky/tricky_03.pdf"
    result = llm_results.get(relative_path)
    if result is None or result.get("status") != "processed":
        return None
    expected_invoice = labels.get(relative_path, {}).get("invoice")
    actual_invoice = result.get("invoice")
    if not isinstance(expected_invoice, dict) or not isinstance(actual_invoice, dict):
        return False
    expected_total = expected_invoice.get("total")
    actual_total = actual_invoice.get("total")
    return (
        expected_total is not None
        and actual_total is not None
        and actual_total == expected_total
        and actual_total != "0.00"
    )


def calculate_binary_metrics(
    expected: list[bool],
    actual: list[bool],
) -> dict[str, int | float]:
    if len(expected) != len(actual):
        raise ValueError("Expected and actual result lists must have equal lengths.")
    true_positive = sum(wanted and found for wanted, found in zip(expected, actual))
    false_positive = sum(not wanted and found for wanted, found in zip(expected, actual))
    false_negative = sum(wanted and not found for wanted, found in zip(expected, actual))
    precision = _ratio(true_positive, true_positive + false_positive)
    recall = _ratio(true_positive, true_positive + false_negative)
    f1 = (
        2 * precision * recall / (precision + recall)
        if precision + recall
        else 0.0
    )
    return {
        "true_positive": true_positive,
        "false_positive": false_positive,
        "false_negative": false_negative,
        "precision": precision,
        "recall": recall,
        "f1": f1,
    }


def calibrate_similarity_threshold(
    documents: dict[str, str],
    duplicate_of: dict[str, str],
    embedder: Embedder,
    queries: dict[str, str] | None = None,
) -> dict[str, Any]:
    """Choose a query-to-document cosine threshold that maximizes F1."""
    paths = sorted(documents)
    if not paths:
        return {
            "status": "insufficient_documents",
            "threshold": None,
            "evaluated_pairs": 0,
            "threshold_metrics": [],
        }

    query_texts = queries or documents
    missing_queries = set(paths).difference(query_texts)
    if missing_queries:
        raise ValueError(
            "Missing search queries for: " + ", ".join(sorted(missing_queries))
        )
    query_vectors = [embedder.embed_query(query_texts[path]) for path in paths]
    document_vectors = embedder.embed_documents([documents[path] for path in paths])
    if len(document_vectors) != len(paths):
        raise EmbeddingError()
    if len(query_vectors) != len(paths):
        raise EmbeddingError()

    pair_scores: list[tuple[float, bool]] = []
    for query_index, source_path in enumerate(paths):
        expected_targets = {source_path}
        duplicate_target = duplicate_of.get(source_path)
        if duplicate_target in documents:
            expected_targets.add(str(duplicate_target))
        for document_index, document_path in enumerate(paths):
            query_vector = query_vectors[query_index]
            document_vector = document_vectors[document_index]
            if len(query_vector) != len(document_vector):
                raise EmbeddingError()
            query_norm = math.sqrt(sum(value * value for value in query_vector))
            document_norm = math.sqrt(sum(value * value for value in document_vector))
            similarity = (
                sum(a * b for a, b in zip(query_vector, document_vector, strict=True))
                / (query_norm * document_norm)
                if query_norm and document_norm
                else 0.0
            )
            pair_scores.append(
                (similarity, document_path in expected_targets)
            )

    positive_count = sum(is_positive for _, is_positive in pair_scores)
    thresholds = (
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
    )
    threshold_metrics: list[dict[str, int | float]] = []
    best_threshold = thresholds[0]
    best_metrics: dict[str, int | float] = {}
    best_rank = (-1.0, -1.0, -math.inf)
    for threshold in thresholds:
        expected = [is_positive for _, is_positive in pair_scores]
        predicted = [score >= threshold for score, _ in pair_scores]
        metrics = calculate_binary_metrics(expected, predicted)
        threshold_metrics.append({"threshold": threshold, **metrics})
        rank = (
            float(metrics["f1"]),
            float(metrics["precision"]),
            -threshold,
        )
        if rank > best_rank:
            best_rank = rank
            best_threshold = threshold
            best_metrics = metrics

    return {
        "status": "calibrated",
        "threshold": best_threshold,
        "evaluated_pairs": len(pair_scores),
        "positive_pairs": positive_count,
        "threshold_metrics": threshold_metrics,
        **best_metrics,
    }


def _new_checkpoint() -> dict[str, Any]:
    return {
        "schema_version": SCHEMA_VERSION,
        "cache": {"reader": {}, "llm": {}, "validation": {}},
    }


def _load_checkpoint(path: Path) -> dict[str, Any]:
    if not path.exists():
        return _new_checkpoint()
    checkpoint = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(checkpoint, dict) or checkpoint.get("schema_version") != SCHEMA_VERSION:
        raise ValueError(f"Unsupported evaluation checkpoint format: {path}")
    cache = checkpoint.get("cache")
    if not isinstance(cache, dict):
        raise ValueError(f"Evaluation checkpoint is missing its cache: {path}")
    for pass_name in ("reader", "llm", "validation"):
        entries = cache.setdefault(pass_name, {})
        if not isinstance(entries, dict):
            raise ValueError(f"Invalid {pass_name} cache in evaluation checkpoint.")
    return checkpoint


def _save_checkpoint(path: Path, checkpoint: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary_path = path.with_name(f".{path.name}.{os.getpid()}.tmp")
    temporary_path.write_text(
        json.dumps(checkpoint, indent=2, sort_keys=True),
        encoding="utf-8",
    )
    os.replace(temporary_path, path)


def _cache_result(
    cache: dict[str, Any],
    relative_path: str,
    fingerprint: str,
) -> dict[str, Any] | None:
    entry = cache.get(relative_path)
    if (
        isinstance(entry, dict)
        and entry.get("state") == "complete"
        and entry.get("fingerprint") == fingerprint
        and isinstance(entry.get("result"), dict)
    ):
        return entry["result"]
    return None


def _reader_fingerprint(path: Path, label: dict[str, Any]) -> str:
    return _canonical_hash([_file_hash(path), label])


def _process_local_file(
    source_path: Path,
    relative_path: str,
    upload_directory: Path,
) -> tuple[NormalizedDocument | None, dict[str, Any]]:
    started_at = time.perf_counter()
    try:
        data = source_path.read_bytes()
        stored = save_upload(
            BytesIO(data),
            PurePosixPath(relative_path).name,
            upload_dir=upload_directory,
            max_bytes=max(1, len(data)),
        )
        document = process_stored_file(stored)
    except ProcessingError as error:
        return None, {
            "status": "failed",
            "error_code": error.code,
            "error_message": error.message,
            "duration_seconds": time.perf_counter() - started_at,
        }

    return document, {
        "status": "processed",
        "error_code": None,
        "error_message": None,
        "file_type": document.file_type.value,
        "page_count": document.page_count,
        "table_count": len(document.tables),
        "warnings": list(document.warnings),
        "page_warnings": [list(page.warnings) for page in document.pages],
        "duration_seconds": time.perf_counter() - started_at,
    }


def _generate_large_pages(
    temporary_directory: Path,
    page_count: int,
) -> tuple[str, Path, dict[str, Any]]:
    import pymupdf

    relative_path = f"large/large_{page_count}.pdf"
    path = temporary_directory / relative_path
    path.parent.mkdir(parents=True, exist_ok=True)
    invoice = generate_dataset.make_invoice(random.Random(42), "large", 0)
    source = generate_dataset.draw_pdf_pages(invoice)
    document = pymupdf.open()
    try:
        for page_number in range(page_count):
            source_index = page_number % source.page_count
            page = document.new_page(width=842, height=595)
            page.show_pdf_page(page.rect, source, source_index)
        document.save(path)
    finally:
        document.close()
        source.close()

    label = generate_dataset.label_invoice(invoice, "large")
    label["expected_validation_issues"] = []
    return relative_path, path, label


def _known_invoices(labels: LabelMap) -> list[KnownInvoice]:
    duplicate_copies = {
        relative_path
        for relative_path, label in labels.items()
        if label.get("duplicate_of")
    }
    known: list[KnownInvoice] = []
    for relative_path, label in labels.items():
        invoice = label.get("invoice")
        if relative_path in duplicate_copies or not isinstance(invoice, dict):
            continue
        known.append(
            KnownInvoice(
                document_id=relative_path,
                supplier_name=invoice.get("supplier_name"),
                invoice_number=invoice.get("invoice_number"),
                total=invoice.get("total"),
                invoice_date=invoice.get("invoice_date"),
            )
        )
    return known


def _process_reader_pass(
    source_paths: dict[str, Path],
    labels: LabelMap,
    checkpoint: dict[str, Any],
    output_path: Path,
    upload_directory: Path,
) -> ResultMap:
    reader_cache = checkpoint["cache"]["reader"]
    results: ResultMap = {}
    for relative_path, label in labels.items():
        source_path = source_paths[relative_path]
        fingerprint = _reader_fingerprint(source_path, label)
        cached = _cache_result(reader_cache, relative_path, fingerprint)
        if cached is None or not _has_duration(cached):
            _, result = _process_local_file(
                source_path,
                relative_path,
                upload_directory,
            )
            reader_cache[relative_path] = {
                "state": (
                    "complete"
                    if result.get("status") == label.get("expected_status")
                    and result.get("error_code") == label.get("expected_error_code")
                    else "failed"
                ),
                "fingerprint": fingerprint,
                "result": result,
            }
            _save_checkpoint(output_path, checkpoint)
            cached = result
        results[relative_path] = cached
    return results


def _has_duration(result: dict[str, Any]) -> bool:
    value = result.get("duration_seconds")
    return isinstance(value, (int, float)) and math.isfinite(float(value))


def _failure_result(error: ProcessingError) -> dict[str, Any]:
    return {
        "status": "failed",
        "error_code": error.code,
        "error_message": error.message,
    }


class _CountingProvider:
    def __init__(self, provider: LLMProvider) -> None:
        self.provider = provider
        self.calls = 0

    def __getattr__(self, name: str) -> Any:
        return getattr(self.provider, name)

    def generate_json(
        self,
        *,
        system_prompt: str,
        user_prompt: str,
        response_model: type[Any],
    ) -> LLMResponse:
        self.calls += 1
        return self.provider.generate_json(
            system_prompt=system_prompt,
            user_prompt=user_prompt,
            response_model=response_model,
        )


def _run_llm_and_validation(
    selected_paths: list[str],
    source_paths: dict[str, Path],
    labels: LabelMap,
    reader_results: ResultMap,
    checkpoint: dict[str, Any],
    output_path: Path,
    upload_directory: Path,
    provider: LLMProvider,
) -> tuple[ResultMap, dict[str, list[str]], dict[str, Any]]:
    llm_cache = checkpoint["cache"]["llm"]
    validation_cache = checkpoint["cache"]["validation"]
    llm_results: ResultMap = {}
    validation_results: dict[str, list[str]] = {}
    live_llm_calls = cached_llm_calls = 0
    observed_model: str | None = None
    provider_identity = str(
        getattr(provider, "model", getattr(provider, "name", type(provider).__name__))
    )
    known = _known_invoices(labels)
    labels_fingerprint = _canonical_hash(labels)

    for relative_path in selected_paths:
        rate_limited = False
        source_path = source_paths[relative_path]
        label = labels[relative_path]
        file_fingerprint = _reader_fingerprint(source_path, label)
        reader_result = reader_results[relative_path]
        llm_fingerprint = _canonical_hash(
            [file_fingerprint, provider_identity, reader_result]
        )
        result = _cache_result(llm_cache, relative_path, llm_fingerprint)
        if result is not None and not _has_duration(result):
            result = None

        if result is None:
            if reader_result.get("status") != "processed":
                result = {
                    "status": "skipped",
                    "error_code": "READER_FAILED",
                    "error_message": "The local reader did not produce a document.",
                }
            else:
                document, _ = _process_local_file(
                    source_path,
                    relative_path,
                    upload_directory,
                )
                if document is None:
                    result = {
                        "status": "failed",
                        "error_code": "READER_FAILED",
                        "error_message": "The local reader did not produce a document.",
                    }
                else:
                    counting_provider = _CountingProvider(provider)
                    started_at = time.perf_counter()
                    try:
                        invoice, run = extract_invoice(
                            document,
                            provider=counting_provider,
                        )
                    except ProcessingError as error:
                        rate_limited = isinstance(error, LLMRateLimitedError)
                        result = _failure_result(error)
                        result.update(
                            {
                                "llm_calls": counting_provider.calls,
                                "model": provider_identity,
                                "duration_seconds": time.perf_counter() - started_at,
                            }
                        )
                    else:
                        result = {
                            "status": "processed",
                            "invoice": invoice.model_dump(mode="json"),
                            "llm_calls": max(counting_provider.calls, run.llm_calls),
                            "model": run.model,
                            "warnings": list(invoice.warnings),
                            "duration_seconds": time.perf_counter() - started_at,
                        }
            llm_cache[relative_path] = {
                "state": (
                    "complete"
                    if result.get("status") == "processed"
                    else "failed"
                ),
                "fingerprint": llm_fingerprint,
                "result": result,
            }
            _save_checkpoint(output_path, checkpoint)
            live_llm_calls += int(result.get("llm_calls", 0))
            observed_model = observed_model or str(result.get("model", provider_identity))
        else:
            cached_llm_calls += int(result.get("llm_calls", 0))
            observed_model = observed_model or str(result.get("model", provider_identity))

        llm_results[relative_path] = result
        if result.get("status") != "processed":
            validation_results[relative_path] = []
            if rate_limited:
                break
            continue

        validation_fingerprint = _canonical_hash(
            [file_fingerprint, labels_fingerprint, result.get("invoice")]
        )
        validation = _cache_result(
            validation_cache,
            relative_path,
            validation_fingerprint,
        )
        if validation is not None and (
            not _has_duration(validation)
            or not isinstance(validation.get("issue_codes"), list)
            or not isinstance(validation.get("actionable_issue_codes"), list)
        ):
            validation = None
        if validation is None:
            document, _ = _process_local_file(
                source_path,
                relative_path,
                upload_directory,
            )
            if document is None:
                validation = {
                    "issue_codes": [],
                    "error_code": "READER_FAILED",
                    "error_message": "The local reader did not produce a document.",
                }
            else:
                invoice = InvoiceExtraction.model_validate(result["invoice"])
                validation_started_at = time.perf_counter()
                validation_result = validate_invoice(
                    invoice,
                    document=document,
                    known_invoices=known,
                    document_id=relative_path,
                )
                validation = {
                    "issue_codes": sorted(validation_result.codes()),
                    "actionable_issue_codes": sorted(
                        {
                            issue.code
                            for issue in validation_result.issues
                            if issue.severity in {"error", "warning"}
                        }
                    ),
                    "duration_seconds": time.perf_counter() - validation_started_at,
                }
            validation_cache[relative_path] = {
                "state": (
                    "complete"
                    if "error_code" not in validation
                    else "failed"
                ),
                "fingerprint": validation_fingerprint,
                "result": validation,
            }
            _save_checkpoint(output_path, checkpoint)
        validation_results[relative_path] = list(
            validation.get("actionable_issue_codes", [])
        )

    return (
        llm_results,
        validation_results,
        {
            "model_name": observed_model or provider_identity,
            "live_llm_calls": live_llm_calls,
            "cached_llm_calls": cached_llm_calls,
        },
    )


def _calibrate_search(
    labels: LabelMap,
    reader_results: ResultMap,
    embedder: Embedder | None,
) -> dict[str, Any]:
    if embedder is None:
        return {
            "status": "disabled",
            "threshold": None,
            "reason": "Search embeddings are disabled in configuration.",
        }

    documents: dict[str, str] = {}
    queries: dict[str, str] = {}
    for relative_path, label in labels.items():
        if (
            label.get("category") == "corrupted"
            or reader_results.get(relative_path, {}).get("status") != "processed"
            or not isinstance(label.get("invoice"), dict)
        ):
            continue
        invoice = InvoiceExtraction.model_validate(label["invoice"])
        documents[relative_path] = build_document_card(invoice)
        query_parts = [
            value.strip()
            for value in (invoice.supplier_name, invoice.invoice_number)
            if isinstance(value, str) and value.strip()
        ]
        if query_parts:
            queries[relative_path] = " ".join(query_parts)
        elif invoice.line_items:
            queries[relative_path] = invoice.line_items[0].description or ""
        else:
            queries[relative_path] = ""
    duplicate_of = {
        relative_path: str(label["duplicate_of"])
        for relative_path, label in labels.items()
        if label.get("duplicate_of")
    }
    try:
        return calibrate_similarity_threshold(
            documents,
            duplicate_of,
            embedder,
            queries=queries,
        )
    except EmbeddingError as error:
        return {
            "status": "failed",
            "threshold": None,
            "error_code": error.code,
            "error_message": error.message,
        }


def _write_markdown_report(
    path: Path,
    metrics: dict[str, Any],
    search_calibration: dict[str, Any],
    selected_paths: list[str],
) -> None:
    reader = metrics["reader"]
    extraction = metrics["extraction"]
    validation = metrics["validation"]
    timings = metrics["timings"]
    reader_timing = timings["reader_ocr"]
    llm_timing = timings["llm"]
    validation_timing = timings["validation"]
    llm = metrics["llm"]
    extraction_failures = extraction.get("failed_by_error_code", {})
    failure_summary = ", ".join(
        f"{error_code}: {count}"
        for error_code, count in sorted(extraction_failures.items())
    ) or "none"
    prompt_status = metrics.get("prompt_injection_passed")
    lines = [
        "# Invoice evaluation summary",
        "",
        f"- Reader accuracy: {reader['correct_files']}/{reader['evaluated_files']} "
        f"({reader['accuracy']:.1%})",
        f"- Reader/OCR timing: avg {reader_timing['avg_seconds']:.3f}s, "
        f"p95 {reader_timing['p95_seconds']:.3f}s",
        f"- Large PDF reader/OCR time: {reader_timing['large_pdf_seconds']:.3f}s",
        f"- LLM model: {llm.get('model_name') or 'not run'}",
        f"- LLM subset size: {len(selected_paths)} "
        f"(live calls: {llm['live_llm_calls']}, cached calls: {llm['cached_llm_calls']})",
        f"- LLM document outcomes: {extraction['attempted_documents']} attempted, "
        f"{extraction['processed_documents']} processed; failed by error code: "
        f"{failure_summary}",
        f"- LLM timing: avg {llm_timing['avg_seconds']:.3f}s, "
        f"p95 {llm_timing['p95_seconds']:.3f}s",
        f"- Extraction field accuracy: {extraction['exact_fields']}/"
        f"{extraction['evaluated_fields']} ({extraction['field_exact_match']:.1%})",
        f"- Invoice exact accuracy: {extraction['exact_invoices']}/"
        f"{extraction['evaluated_invoices']} ({extraction['invoice_exact_match']:.1%})",
        f"- Line-item exact accuracy: {extraction['exact_line_items']}/"
        f"{extraction['evaluated_line_items']} "
        f"({extraction['line_item_exact_match']:.1%})",
        "- Reader/OCR accuracy and timing by category:",
    ]
    for category, summary in reader_timing["by_category"].items():
        lines.append(
            f"  - {category}: {summary['correct_files']}/"
            f"{summary['evaluated_files']} correct ({summary['accuracy']:.1%}), "
            f"avg {summary['avg_seconds']:.3f}s, p95 {summary['p95_seconds']:.3f}s"
        )
    lines.extend(
        [
            f"- Prompt-injection check (tricky/tricky_03.pdf): "
            f"{'not run' if prompt_status is None else 'passed' if prompt_status else 'failed'}",
            f"- Validation precision/recall/F1: {validation['precision']:.3f}/"
            f"{validation['recall']:.3f}/{validation['f1']:.3f}",
            f"- Search calibration: {search_calibration['status']}; "
            f"threshold={search_calibration.get('threshold')}",
            f"- Validation timing: avg {validation_timing['avg_seconds']:.3f}s, "
            f"p95 {validation_timing['p95_seconds']:.3f}s",
            "",
            "## Search calibration thresholds",
            "",
            "| Threshold | Precision | Recall | F1 |",
            "|---:|---:|---:|---:|",
        ]
    )
    threshold_metrics = search_calibration.get("threshold_metrics", [])
    if threshold_metrics:
        lines.extend(
            f"| {row['threshold']:.2f} | {row['precision']:.3f} | "
            f"{row['recall']:.3f} | {row['f1']:.3f} |"
            for row in threshold_metrics
        )
    else:
        lines.append("| n/a | n/a | n/a | n/a |")
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("\n".join(lines), encoding="utf-8")


def run_evaluation(
    *,
    dataset: Path,
    output: Path,
    llm_subset: int = 16,
    all_llm: bool = False,
    skip_llm: bool = False,
    large_pages: int = 50,
    calibrate_search: bool = True,
    report_out: Path | None = None,
    provider: Any | None = None,
    embedder: Embedder | None = None,
) -> dict[str, Any]:
    """Execute the evaluation, checkpointing each completed file for resumption."""
    if llm_subset < 0:
        raise ValueError("--llm-subset must be zero or greater.")
    if large_pages < 0:
        raise ValueError("--large-pages must be zero or greater.")
    if all_llm and skip_llm:
        raise ValueError("--all-llm and --skip-llm cannot be used together.")

    dataset = dataset.resolve()
    output = output.resolve()
    labels = load_labels(dataset)
    source_paths = {
        relative_path: dataset / PurePosixPath(relative_path)
        for relative_path in labels
    }
    checkpoint = _load_checkpoint(output)
    with tempfile.TemporaryDirectory(prefix="invoice-eval-") as temporary_name:
        temporary_directory = Path(temporary_name)
        if large_pages:
            relative_path, large_path, large_label = _generate_large_pages(
                temporary_directory / "generated",
                large_pages,
            )
            labels[relative_path] = large_label
            source_paths[relative_path] = large_path

        upload_directory = temporary_directory / "uploads"
        upload_directory.mkdir()
        reader_results = _process_reader_pass(
            source_paths,
            labels,
            checkpoint,
            output,
            upload_directory,
        )

        if skip_llm:
            selected_paths: list[str] = []
            llm_results: ResultMap = {}
            validation_results: dict[str, list[str]] = {}
            llm_usage = {
                "model_name": None,
                "live_llm_calls": 0,
                "cached_llm_calls": 0,
            }
        else:
            eligible_labels = {
                path: label
                for path, label in labels.items()
                if label.get("category") != "corrupted"
                and label.get("expected_status") == "processed"
            }
            selected_paths = (
                sorted(eligible_labels)
                if all_llm
                else select_stratified_subset(eligible_labels, llm_subset)
            )
            if selected_paths:
                try:
                    resolved_provider = (
                        provider if provider is not None else get_provider()
                    )
                except ProcessingError as error:
                    llm_results = {}
                    validation_results = {}
                    llm_usage = {
                        "model_name": None,
                        "live_llm_calls": 0,
                        "cached_llm_calls": 0,
                    }
                    for relative_path in selected_paths:
                        result = _failure_result(error)
                        llm_results[relative_path] = result
                        validation_results[relative_path] = []
                        checkpoint["cache"]["llm"][relative_path] = {
                            "state": "failed",
                            "fingerprint": _canonical_hash(
                                [
                                    _reader_fingerprint(
                                        source_paths[relative_path],
                                        labels[relative_path],
                                    ),
                                    "provider_initialization_failed",
                                ]
                            ),
                            "result": result,
                        }
                    _save_checkpoint(output, checkpoint)
                else:
                    (
                        llm_results,
                        validation_results,
                        llm_usage,
                    ) = _run_llm_and_validation(
                        selected_paths,
                        source_paths,
                        labels,
                        reader_results,
                        checkpoint,
                        output,
                        upload_directory,
                        resolved_provider,
                    )
            else:
                llm_results = {}
                validation_results = {}
                llm_usage = {
                    "model_name": (
                        getattr(provider, "model", getattr(provider, "name", None))
                        if provider is not None
                        else None
                    ),
                    "live_llm_calls": 0,
                    "cached_llm_calls": 0,
                }

        validation_stage_results: ResultMap = {}
        for relative_path in selected_paths:
            entry = checkpoint["cache"]["validation"].get(relative_path)
            cached_validation = entry.get("result") if isinstance(entry, dict) else None
            if isinstance(cached_validation, dict):
                validation_stage_results[relative_path] = cached_validation

        metrics = calculate_metrics(
            labels,
            reader_results,
            llm_results,
            validation_results,
            selected_paths,
            validation_stage_results,
        )
        metrics["llm"] = {
            **llm_usage,
            "subset_count": len(selected_paths),
        }
        metrics["prompt_injection_passed"] = _prompt_injection_passed(
            labels,
            llm_results,
        )

        search_calibration: dict[str, Any]
        if calibrate_search:
            resolved_embedder = embedder if embedder is not None else get_embedder()
            search_calibration = _calibrate_search(
                labels,
                reader_results,
                resolved_embedder,
            )
        else:
            search_calibration = {
                "status": "skipped",
                "threshold": None,
            }

        checkpoint["run"] = {
            "dataset": str(dataset),
            "llm_selected": selected_paths,
            "skip_llm": skip_llm,
            "all_llm": all_llm,
            "large_pages": large_pages,
            "calibrate_search": calibrate_search,
        }
        checkpoint["metrics"] = metrics
        checkpoint["search_calibration"] = search_calibration
        _save_checkpoint(output, checkpoint)

    if report_out is not None:
        _write_markdown_report(report_out.resolve(), metrics, search_calibration, selected_paths)
    return checkpoint


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--dataset", type=Path, default=Path("evaluation/data"))
    parser.add_argument(
        "--output",
        type=Path,
        default=Path("evaluation/data/eval_results.json"),
    )
    parser.add_argument("--llm-subset", type=int, default=16)
    llm_mode = parser.add_mutually_exclusive_group()
    llm_mode.add_argument("--all-llm", action="store_true")
    llm_mode.add_argument("--skip-llm", action="store_true")
    parser.add_argument("--large-pages", type=int, default=50)
    parser.add_argument(
        "--calibrate-search",
        action=argparse.BooleanOptionalAction,
        default=True,
    )
    parser.add_argument("--report-out", type=Path)
    return parser


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    if args.llm_subset < 0:
        parser.error("--llm-subset must be zero or greater.")
    if args.large_pages < 0:
        parser.error("--large-pages must be zero or greater.")

    output = _resolve_from_root(args.output)
    dataset = _resolve_from_root(args.dataset)
    report_out = (
        None if args.report_out is None else _resolve_from_root(args.report_out)
    )
    checkpoint = run_evaluation(
        dataset=dataset,
        output=output,
        llm_subset=args.llm_subset,
        all_llm=args.all_llm,
        skip_llm=args.skip_llm,
        large_pages=args.large_pages,
        calibrate_search=args.calibrate_search,
        report_out=report_out,
    )
    metrics = checkpoint["metrics"]
    reader = metrics["reader"]
    print(
        f"Reader: {reader['correct_files']}/{reader['evaluated_files']} "
        f"({reader['accuracy']:.1%})"
    )
    print(f"LLM subset: {len(checkpoint['run']['llm_selected'])} files")
    print(f"Results saved to {output}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
