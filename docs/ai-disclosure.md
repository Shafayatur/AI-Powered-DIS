# AI-Assisted Development Disclosure

## Tools and Scope

GitHub Copilot in VS Code assisted with scoped code, test, and documentation generation throughout the project. AI assistance also supported architecture design and code review. Generated suggestions were treated as proposed changes: implementation scope, diffs, and verification results were reviewed before changes were integrated.

## Prompting and Verification Workflow

I organized work around milestone-scoped prompts with explicit files, constraints, and acceptance criteria. Typical constraints included limiting edits to named directories, preserving API contracts, avoiding new dependencies, and requiring mocked or deterministic tests for new behavior.

I reviewed relevant source files and diffs before commits, ran automated pytest and Vitest checks, and performed live end-to-end checks across the local database, API, worker, and browser UI for milestones that crossed those boundaries. Recorded test and evaluation results are summarized below.

## Prompt Patterns

- **Schema-grounded extraction:** `backend/app/extraction/prompts.py` constrains extraction to values present in the supplied document, requests schema-shaped JSON, and asks for evidence snippets and certainty for extracted fields. It distinguishes supplier from customer, forbids calculating or inferring values, treats document contents as untrusted input, and includes chunk-aware and invalid-JSON repair prompts.
- **Test audits and edge cases:** Prompts specified acceptance cases for API errors and filter parity, mocked clients with no network access, and boundary or failure cases such as rejected files, rate limits, stale responses, optimistic-lock conflicts, and temporary polling errors.
- **Evaluation tooling:** Prompts scoped the evaluation runner to deterministic reader, extraction, validation, and search metrics; resumable result caching; stratified subsets; and fake providers or embedders for tests that make no network calls.
- **Documentation grounding:** Prompts required checking implementation sources before documenting models, columns, indexes, endpoints, environment settings, commands, and measured evaluation results. Documentation changes were constrained to avoid altering recorded measurements unless explicitly requested.

## Milestones

### Tasks 0–1: Repository Setup and Document Ingestion

AI assistance supported repository setup and configuration, upload validation, and the processing pipeline for digital and scanned PDFs, images, XLSX, XLS, and CSV files. The work established local reader/OCR stages and the document-processing boundary used by later extraction and worker milestones.

**Human ownership & verification:** I configured the macOS Python 3.12, PostgreSQL 18 with pgvector, Tesseract, and Poppler environment, reviewed ingestion diffs, and ran the backend test suite locally. The recorded project-level backend test snapshot is 381 passed and 1 skipped.

### Task 2: Structured Extraction and Dataset

AI assistance supported Gemini structured invoice extraction, chunk handling, normalization, evidence metadata, the successful-response cache, and the synthetic labeled dataset generator. Prompts and tests addressed document text as untrusted input, exact-value extraction, evidence grounding, and malformed model output.

**Human ownership & verification:** I configured local Gemini credentials in `.env`, generated the 52-file synthetic corpus with seed 42 using `evaluation/generate_dataset.py`, and ran extraction and dataset tests. The evaluation report records reader/OCR status and error-code accuracy of 53/53, including the generated 1,000-page PDF, and a 12-document LLM subset with 12 live calls, 12 processed documents, and no recorded failures.

### Task 3: Validation and Duplicate Detection

AI assistance supported deterministic field, date, arithmetic, OCR/evidence, and duplicate-invoice validation, along with the cross-source invoice verification helper in `backend/app/validation/cross_verify.py`.

**Human ownership & verification:** I ran the deterministic validation and duplicate-detection test suites locally and reviewed the validation false-positive breakdown against `labels.json`. The evaluation report records validation precision 0.231, recall 1.000, and F1 0.375 over the evaluated subset.

### Task 4: Persistence, Worker Queue, and REST API

AI assistance supported the PostgreSQL/pgvector schema and repository, database initialization, the PostgreSQL-backed polling job queue and worker, and REST API endpoints for upload, document status and data, corrections, review, reprocessing, administration, and search integration.

**Human ownership & verification:** I initialized the `docintel` PostgreSQL database, ran the FastAPI server and polling worker locally, and verified end-to-end document processing from upload through completion. The recorded backend suite reports 381 passed and 1 skipped.

### Task 5: Embeddings and Hybrid Search

AI assistance supported FastEmbed document/query embeddings, search-card generation, PostgreSQL full-text and pgvector retrieval, reciprocal-rank fusion, and the search API.

**Human ownership & verification:** I verified local FastEmbed caching with `BAAI/bge-small-en-v1.5`, pgvector similarity queries, and hybrid search API behavior against local documents. The evaluation report records the full-corpus search calibration and a best F1 threshold of 0.80.

### Task 6: React Frontend

AI assistance supported the React/Vite/Tailwind application and its upload, document-list polling, detail, and hybrid-search experiences. The detail flow includes original-file preview/download, extracted fields and issues, corrections with optimistic locking, and document review/reprocessing actions.

**Human ownership & verification:** I configured `frontend/.env.local`, ran `npm run dev`, `npm test`, `npm run build`, and `npm run lint`, and verified live browser upload, polling, document detail inspection, and keyword/semantic search on `digital_clean_01.pdf`. The recorded frontend test snapshot reports 35 passing tests.

### Task 7: API Audit and Evaluation

AI assistance supported API error-mapping and list/search filter-parity test audits, the evaluation runner, threshold calibration, and the evaluation report. The calibrated `search_min_similarity` default changed from 0.45 to 0.80 based on the recorded sweep.

**Human ownership & verification:** I ran the audited backend (381 passed, 1 skipped) and frontend (35 passed) suites saved to `docs/test-results.txt`, executed `evaluation/run_eval.py` across all 53 files including the 1,000-page PDF and the 12-file `gemini-3.5-flash-lite` subset, and approved updating `search_min_similarity` to `0.80` in `backend/app/config.py`. Recorded evaluation results include 97.5% field accuracy (433/444), 58.3% exact invoice accuracy (7/12), 92.0% line-item accuracy (80/87), and a passing prompt-injection check.

### Task 8: Project Documentation

AI assistance supported the README rewrite and `docs/architecture.md`, grounded in the project configuration, models, API routers, worker, processing and search implementations, evaluation materials, and recorded test results.

**Human ownership & verification:** I verified `README.md` and `docs/architecture.md` sections against local setup commands, configuration defaults, schema tables, and REST API routes.
