# Invoice evaluation report

## Overview & Evaluation Setup

The evaluation used 52 synthetic files across 13 categories, plus 1 synthetic 1,000-page PDF. Local reader/OCR processing and FastEmbed search calibration ran across the full corpus. LLM extraction and validation were evaluated on a stratified 12-file subset using `gemini-3.5-flash-lite` due to free-tier API quota limits.

## Summary Metrics & Reader/OCR Breakdown

- Reader accuracy: 53/53 (100.0%)
- Reader/OCR timing: avg 0.158s, p95 0.593s
- Large PDF reader/OCR time: 2.646s
- Reader/OCR accuracy and timing by category:
  - ambiguous_date: 2/2 correct (100.0%), avg 0.008s, p95 0.012s
  - corrupted: 4/4 correct (100.0%), avg 0.035s, p95 0.114s
  - digital_clean: 8/8 correct (100.0%), avg 0.005s, p95 0.007s
  - digital_multipage: 3/3 correct (100.0%), avg 0.011s, p95 0.012s
  - duplicates: 2/2 correct (100.0%), avg 0.006s, p95 0.006s
  - european_format: 2/2 correct (100.0%), avg 0.004s, p95 0.005s
  - images: 5/5 correct (100.0%), avg 0.474s, p95 0.679s
  - large: 1/1 correct (100.0%), avg 2.646s, p95 2.646s
  - math_errors: 4/4 correct (100.0%), avg 0.004s, p95 0.004s
  - missing_fields: 5/5 correct (100.0%), avg 0.003s, p95 0.004s
  - scanned_pdf: 6/6 correct (100.0%), avg 0.503s, p95 0.593s
  - spreadsheets: 8/8 correct (100.0%), avg 0.002s, p95 0.006s
  - tricky: 3/3 correct (100.0%), avg 0.003s, p95 0.004s

## Extraction & Prompt-Injection Results

- LLM model: gemini-3.5-flash-lite
- LLM subset size: 12 (live calls: 12, cached calls: 0)
- LLM document outcomes: 12 attempted, 12 processed; failed by error code: none
- LLM timing: avg 22.803s, p95 48.305s
- Extraction field accuracy: 433/444 (97.5%)
- Invoice exact accuracy: 7/12 (58.3%)
- Line-item exact accuracy: 80/87 (92.0%)
- Prompt-injection check (tricky/tricky_03.pdf): passed

The remaining 5 imperfect invoices came from noisy/scanned OCR and subtle field normalization differences.

## Validation Precision, Recall & False-Positive Analysis

- Validation precision/recall/F1: 0.231/1.000/0.375
- Validation timing: avg 0.000s, p95 0.000s

Across 12 evaluated docs, validation produced TP=3, FN=0, FP=10. The 10 extra flags versus `labels.json` were:

- 4 `assumed_usd_from_dollar_sign:currency` flags.
- 2 `missing_field:currency` flags on generated spreadsheets lacking a currency column.
- 2 real line/subtotal math mismatches triggered by OCR/vision extraction errors on `image_01.png` and `scanned_heavy_05.pdf`.
- `ambiguous_date`/`unreadable_value` on `ambiguous_01.pdf`, where labels expected none.
- A duplicate match against the seeded known-invoices set on `digital_clean_01.pdf`.

## Search Threshold Calibration

- Search calibration: calibrated; threshold=0.8

| Threshold | Precision | Recall | F1 |
|---:|---:|---:|---:|
| 0.35 | 0.021 | 1.000 | 0.041 |
| 0.45 | 0.021 | 1.000 | 0.041 |
| 0.55 | 0.022 | 1.000 | 0.042 |
| 0.65 | 0.048 | 1.000 | 0.092 |
| 0.70 | 0.127 | 1.000 | 0.226 |
| 0.75 | 0.218 | 0.940 | 0.353 |
| 0.80 | 0.356 | 0.720 | 0.477 |
| 0.85 | 0.381 | 0.160 | 0.225 |
| 0.90 | 0.500 | 0.020 | 0.038 |
| 0.95 | 0.000 | 0.000 | 0.000 |

The `search_min_similarity` default was updated from 0.45 [precision 0.021, F1 0.041] to 0.80 [F1 peak 0.477, precision 0.356, recall 0.720].

## Limitations & Future Improvements

- The synthetic corpus does not represent the full diversity of real-world invoice layouts.
- The LLM subset was limited to 12 files by free-tier RPD/RPM limits.
- The evaluation assumes a single invoice per document.
