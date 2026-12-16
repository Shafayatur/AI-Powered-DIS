# System Architecture

## System & Processing Pipeline

```mermaid
flowchart LR
    Browser["React frontend<br/>upload, documents, detail, search"]
    API["FastAPI<br/>/api"]
    Uploads[("Local upload directory")]
    DB[("PostgreSQL 18<br/>documents, pages, extractions,<br/>issues, events, jobs")]
    Jobs["jobs table<br/>polling queue"]

    subgraph Worker["Separate Python worker process"]
        Claim["Claim job<br/>FOR UPDATE SKIP LOCKED"]
        Read["Reader dispatch<br/>PDF / image / XLSX / XLS / CSV"]
        PDF["PyMuPDF text extraction"]
        OCR["Tesseract OCR<br/>images + flagged PDF pages"]
        Sheets["Spreadsheet/CSV parsing"]
        PersistText["Persist normalized page text"]
        Gemini["Gemini structured extraction"]
        Normalize["Normalize values<br/>retain field evidence/metadata"]
        Validate["Deterministic validation<br/>and duplicate checks"]
        Card["Build compact search card"]
        Embed["FastEmbed<br/>384-dimensional vector"]
    end

    subgraph Search["Hybrid search in PostgreSQL"]
        FTS["PostgreSQL full-text search<br/>GIN over document_pages"]
        Vector["pgvector cosine search<br/>HNSW over document_embeddings"]
        Fuse["Hybrid reciprocal-rank fusion"]
    end

    Browser -->|"X-API-Key; multipart files or JSON/query"| API
    API -->|"save originals"| Uploads
    API -->|"create document + queued job"| DB
    DB --- Jobs
    Jobs --> Claim
    Claim --> Read
    Read --> PDF
    Read --> OCR
    Read --> Sheets
    PDF --> PersistText
    OCR --> PersistText
    Sheets --> PersistText
    PersistText --> DB
    PersistText --> Gemini
    Gemini --> Normalize
    Normalize --> Validate
    Validate -->|"current extraction, validation issues, events,<br/>document/review state and job result"| DB
    Validate --> Card
    Card --> Embed
    Embed -->|"upsert for current extraction"| DB
    API -->|"GET /search"| FTS
    API -->|"embed query + semantic candidates"| Vector
    DB --> FTS
    DB --> Vector
    FTS --> Fuse
    Vector --> Fuse
    Fuse --> API
    API --> Browser
    API -->|"GET /documents/{id}/file"| Uploads
```

### Request and Processing Lifecycle

1. `POST /api/documents` validates each filename and file signature, stores accepted files beneath `UPLOAD_DIR`, and creates a `documents` row, a queued `jobs` row, and an upload event. The request returns without waiting for extraction.
2. The worker claims one eligible job in a short database transaction. PostgreSQL row locks with `SKIP LOCKED` allow multiple workers to poll without claiming the same job. The worker releases the claim transaction before reading files or calling external services.
3. `process_file` dispatches by validated file type. Digital PDF pages are read with PyMuPDF; pages without a usable text layer are rendered and OCRed sequentially. Images are OCRed frame-by-frame. XLSX, XLS, and CSV inputs use their respective local readers. Normalized page text, source, confidence, and warnings are persisted.
4. The extraction service requests structured output from Gemini and normalizes it into the invoice schema, including field metadata/evidence. When enabled, successful model responses are cached on disk by request content and response schema.
5. Deterministic validation checks completeness, numeric consistency, line arithmetic, subtotal/total arithmetic, evidence metadata, dates, OCR warnings, and duplicate invoices. Extractions are versioned; the prior current version is made non-current when another is saved.
6. The worker persists issues and events, updates the document and job states, and builds an embedding card from the current invoice and a bounded text excerpt. Embedding failures are recorded without discarding the completed extraction.
7. Search runs keyword and/or semantic retrieval over the persisted page text and current extraction embeddings. Hybrid results combine ranked candidates with reciprocal-rank fusion.

The worker recovers running jobs whose lock has been stale for 900 seconds. Retryable Gemini rate-limit failures are rescheduled after 600 seconds; other retryable LLM errors use exponential delay. The configured job attempt limit is three.

## Relational Model & Indexes

### Entity Relationship Diagram

```mermaid
erDiagram
    DOCUMENTS {
        UUID id PK
        string original_filename
        string stored_path
        string file_type
        string extension
        bigint size_bytes
        string sha256
        string status
        string review_state
        string error_code
        text error_message
        int page_count
        string progress_stage
        int progress_current
        int progress_total
        int attempts
        timestamptz created_at
        timestamptz updated_at
        timestamptz processed_at
    }
    DOCUMENT_PAGES {
        UUID id PK
        UUID document_id FK
        int page_number
        text text
        string source
        float ocr_confidence
        JSONB warnings
    }
    EXTRACTIONS {
        UUID id PK
        UUID document_id FK
        int version
        boolean is_current
        string source
        JSONB result
        string invoice_number
        date invoice_date
        string supplier_name
        string customer_name
        numeric subtotal
        numeric tax
        numeric total
        string currency
        string model_name
        string prompt_version
        int llm_calls
        int input_tokens
        int output_tokens
        timestamptz created_at
    }
    VALIDATION_ISSUES {
        UUID id PK
        UUID document_id FK
        UUID extraction_id FK
        string code
        string severity
        string field
        text message
        JSONB details
        timestamptz created_at
    }
    PROCESSING_EVENTS {
        UUID id PK
        UUID document_id FK
        string event_type
        text message
        JSONB details
        timestamptz created_at
    }
    JOBS {
        UUID id PK
        UUID document_id FK
        string status
        int attempts
        int max_attempts
        timestamptz run_after
        timestamptz locked_at
        string locked_by
        text last_error
        timestamptz created_at
        timestamptz updated_at
    }
    DOCUMENT_EMBEDDINGS {
        UUID document_id PK
        UUID extraction_id FK
        string model
        text card_text
        vector_384 embedding
        timestamptz created_at
    }

    DOCUMENTS ||--o{ DOCUMENT_PAGES : has
    DOCUMENTS ||--o{ EXTRACTIONS : versions
    DOCUMENTS ||--o{ VALIDATION_ISSUES : records
    EXTRACTIONS ||--o{ VALIDATION_ISSUES : validates
    DOCUMENTS ||--o{ PROCESSING_EVENTS : records
    DOCUMENTS ||--o{ JOBS : queues
    DOCUMENTS ||--o| DOCUMENT_EMBEDDINGS : indexes
    EXTRACTIONS ||--o{ DOCUMENT_EMBEDDINGS : represents
```

All document-owned rows use cascading foreign keys when their parent document is deleted. Extraction versions are retained; only one extraction per document is current at a time. `document_embeddings` has one row per document, keyed by `document_id`, and its `extraction_id` identifies the extraction represented by the vector.

### Table and Index Reference

| SQLAlchemy model / table | Columns | Constraints and indexes |
|---|---|---|
| `Document` / `documents` | `id`, `original_filename`, `stored_path`, `file_type`, `extension`, `size_bytes`, `sha256`, `status`, `review_state`, `error_code`, `error_message`, `page_count`, `progress_stage`, `progress_current`, `progress_total`, `attempts`, `created_at`, `updated_at`, `processed_at` | Primary key on `id`; B-tree indexes on `sha256` (`ix_documents_sha256`), `status` (`ix_documents_status`), and `review_state` (`ix_documents_review_state`). |
| `DocumentPage` / `document_pages` | `id`, `document_id`, `page_number`, `text`, `source`, `ocr_confidence`, `warnings` | Primary key on `id`; cascading FK `document_id`; unique `(document_id, page_number)`; GIN expression index `ix_document_pages_text_search` on `to_tsvector('simple', text)` for keyword search. |
| `Extraction` / `extractions` | `id`, `document_id`, `version`, `is_current`, `source`, `result`, `invoice_number`, `invoice_date`, `supplier_name`, `customer_name`, `subtotal`, `tax`, `total`, `currency`, `model_name`, `prompt_version`, `llm_calls`, `input_tokens`, `output_tokens`, `created_at` | Primary key on `id`; cascading FK `document_id`; unique `(document_id, version)`; partial unique index `uq_extractions_current_document` on `document_id` where `is_current` is true; B-tree indexes on `is_current`, `invoice_number`, and `supplier_name`. Monetary columns use `NUMERIC(18, 2)`. |
| `ValidationIssueRow` / `validation_issues` | `id`, `document_id`, `extraction_id`, `code`, `severity`, `field`, `message`, `details`, `created_at` | Primary key on `id`; cascading FKs `document_id` and `extraction_id`; B-tree indexes on `extraction_id` and `code`. |
| `ProcessingEvent` / `processing_events` | `id`, `document_id`, `event_type`, `message`, `details`, `created_at` | Primary key on `id`; cascading FK `document_id`; B-tree index on `document_id`. |
| `Job` / `jobs` | `id`, `document_id`, `status`, `attempts`, `max_attempts`, `run_after`, `locked_at`, `locked_by`, `last_error`, `created_at`, `updated_at` | Primary key on `id`; cascading FK and B-tree index on `document_id`; composite B-tree index `ix_jobs_status_run_after` on `(status, run_after)`; partial unique index `uq_jobs_active_document` on `document_id` where status is `queued` or `running`. |
| `DocumentEmbedding` / `document_embeddings` | `document_id`, `extraction_id`, `model`, `card_text`, `embedding`, `created_at` | `document_id` is the primary key and a cascading FK; `extraction_id` is a cascading FK. `embedding` is `pgvector VECTOR(384)` with HNSW index `ix_document_embeddings_embedding_hnsw` using `vector_cosine_ops`. |

The queue uses row locking rather than a broker: claim and recovery queries use `SELECT ... FOR UPDATE SKIP LOCKED`, while extraction and OCR run outside the claim transaction. A partial unique index prevents more than one active job per document. Database initialization runs `CREATE EXTENSION IF NOT EXISTS vector` followed by `Base.metadata.create_all`; schema migrations are not yet managed by Alembic.

## REST API

All routes are rooted at `/api`. Protected routes require the `X-API-Key` header. The API key is compared in constant time. If `API_KEY` is unset on the server, protected routes return `503 API_KEY_NOT_CONFIGURED`; a missing or incorrect header returns `401 UNAUTHORIZED`. `GET /api/health` is public and returns `503` when the database check fails.

### Documents

| Method and path | Auth | Key query/body parameters and behavior |
|---|---|---|
| `POST /api/documents` | API key | Multipart `files` list; accepts up to `MAX_FILES_PER_REQUEST` (20 by default). Returns `202` with per-file results; when every file is rejected, returns `400` with the same per-file result shape. |
| `GET /api/documents` | API key | Filters: `status`, `review_state`, `q`, `supplier`, `invoice_number`, `currency`, `date_from`, `date_to`, `min_total`, `max_total`, `issue_code`. Sort: `created_at`, `invoice_date`, `total`, `supplier_name`, or `original_filename`; `order=asc|desc`; `limit` defaults to 25 (1–100), `offset` defaults to 0. |
| `GET /api/documents/{document_id}` | API key | Returns document summary, current extraction, progress, and current validation issues. |
| `GET /api/documents/{document_id}/status` | API key | Returns document/review states, progress stage and counters, errors, attempts, and update time. |
| `GET /api/documents/{document_id}/text` | API key | Returns ordered page text, source, OCR confidence, and warnings. |
| `GET /api/documents/{document_id}/events` | API key | Returns ordered processing and review events. |
| `GET /api/documents/{document_id}/extractions` | API key | Returns extraction versions, newest first. |
| `GET /api/documents/{document_id}/file` | API key | Streams the original file from within the configured upload directory. |
| `PATCH /api/documents/{document_id}/fields` | API key | JSON body: `expected_version`, partial `fields`, `line_items`, optional `note`, and `mark_reviewed`. The version provides optimistic locking; a supplied `line_items` list replaces the existing list. |
| `POST /api/documents/{document_id}/review` | API key | No body. Marks a processed document as reviewed. |
| `POST /api/documents/{document_id}/reprocess` | API key | Optional JSON body `{ "force": false }`; returns `202` when a job is queued. `force=true` permits reprocessing a processed document. |

### Search and Administration

| Method and path | Auth | Key query/body parameters and behavior |
|---|---|---|
| `GET /api/search` | API key | Required `q` (1–200 characters); `mode=hybrid|keyword|semantic` (default `hybrid`); document filters `status`, `review_state`, `supplier`, `invoice_number`, `currency`, `date_from`, `date_to`, `min_total`, `max_total`, `issue_code`; `limit` defaults to 10 (1–50). Hybrid mode uses the configured `SEARCH_MIN_SIMILARITY` for semantic candidates and returns warnings if semantic search is unavailable. |
| `GET /api/health` | Public | Checks database connectivity; no API key required. |
| `POST /api/documents/reprocess-failed` | API key | Optional body `error_codes` and `limit` (default 50, maximum 200). Without explicit codes, selects retryable processing/LLM errors. Returns queued and skipped counts and document IDs with `202`. |
| `GET /api/stats` | API key | Returns document counts by status/review state, failed counts by error code, processing durations, and aggregate LLM calls/tokens. |

The list endpoint and search endpoint share the same exact filters for status, review state, supplier, invoice number, currency, invoice-date range, total range, and issue code. List `q` searches filename and invoice header fields; search `q` also searches page text and semantic document cards. The browser application sends the shared API key from its configured `VITE_API_KEY`.

## Architectural Trade-offs

- **PostgreSQL-backed queue:** keeps job state and document state in one transactional system and supports concurrent workers through row locks. Polling is simple to operate but is less efficient and feature-rich than a dedicated broker.
- **Local file storage:** avoids an object-storage service for local deployments. A multi-host deployment needs shared durable storage or an object store and coordinated retention/backup.
- **Short claim transactions:** database locks are not held during OCR, Gemini calls, or embedding work. Progress updates use separate short transactions; stale running jobs are recovered after 900 seconds.
- **Versioned JSONB extractions plus relational columns:** preserves full structured output and evidence while indexing frequently filtered invoice fields. Validation issues remain queryable as separate rows.
- **One embedding per document:** the table has a single row keyed by document ID and is updated for a newer current extraction. It records both model identity and extraction identity so search can avoid stale vectors.
- **Hybrid retrieval:** PostgreSQL full-text search supplies page-level keyword matches and snippets; FastEmbed/pgvector supplies semantic candidates; reciprocal-rank fusion avoids treating their raw scores as directly comparable.
- **Shared-key authentication:** appropriate for a trusted local installation, not a substitute for user identity, tenant isolation, or role-based authorization in a multi-user service.
- **Single-invoice extraction:** each extraction version contains one `InvoiceExtraction`. Multi-invoice PDFs require page segmentation and an expanded persistence/API model.
