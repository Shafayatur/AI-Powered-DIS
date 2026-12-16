# AI-Powered Document Intelligence System

Invoice ingestion, extraction, validation, review, and search through a REST API and a browser-based frontend.

## Overview & Key Capabilities

- Ingests PDF, JPG/JPEG, PNG, TIFF, XLSX, XLS, and CSV files.
- Extracts digital PDF text with PyMuPDF and applies Tesseract OCR to image files and PDF pages that need OCR.
- Uses Gemini structured output for invoice extraction, followed by normalization with typed values, evidence metadata, and a filesystem response cache.
- Runs deterministic validation for missing or unreadable fields, arithmetic, dates, OCR quality, evidence, and duplicate invoices; validation results inform `pending`, `not_required`, and `reviewed` review states.
- Supports manual corrections with extraction versions and optimistic locking through `expected_version`.
- Provides hybrid search combining PostgreSQL full-text search over page text with FastEmbed embeddings stored in pgvector.
- Exposes upload, list/filter, status, document detail, page text, events, extraction history, original-file, correction, review, reprocess, search, health, and statistics APIs.

## Architecture & Documentation

- [Architecture and data model](docs/architecture.md)
- [Evaluation report](docs/evaluation-report.md)
- [Recorded test results](docs/test-results.txt)
- [AI-assisted development disclosure](docs/ai-disclosure.md)

The API persists document metadata, extracted pages, extraction versions, validation issues, processing events, jobs, and embeddings in PostgreSQL. Uploaded originals and successful LLM response-cache entries are stored on the local filesystem. A separate polling worker claims jobs from PostgreSQL, processes files, and persists each stage. See the architecture guide for the system and ER diagrams, indexes, endpoints, and design trade-offs.

## Technology Stack

| Area | Technologies |
|---|---|
| Backend API | Python 3.12, FastAPI, Pydantic Settings, SQLAlchemy, psycopg |
| Document processing | PyMuPDF, Pillow, pytesseract/Tesseract, openpyxl, xlrd |
| Extraction | Gemini API via `google-genai`; local filesystem response cache |
| Database and search | PostgreSQL, pgvector, PostgreSQL full-text search, FastEmbed |
| Frontend | React 19, TypeScript, React Router 7, Tailwind CSS 4, Vite 8 |
| Frontend checks | Vitest, Testing Library, oxlint, TypeScript build |

## Repository Layout

```text
.
├── backend/
│   ├── app/
│   │   ├── api/             # FastAPI routers, schemas, auth, error handling
│   │   ├── db/              # SQLAlchemy models, repository, sessions, init_db
│   │   ├── extraction/      # Gemini provider, response cache, normalization
│   │   ├── processing/      # Upload, PDF/OCR, image, and spreadsheet readers
│   │   ├── search/          # Search cards, embeddings, keyword/semantic/hybrid search
│   │   ├── services/        # Background job orchestration
│   │   ├── validation/      # Deterministic validation and cross-verification helper
│   │   └── worker.py        # Polling worker entry point
│   ├── scripts/             # Operational scripts
│   ├── tests/               # Backend tests
│   └── requirements.txt
├── docs/                    # Architecture, evaluation, and recorded test results
├── evaluation/
│   ├── data/                # Synthetic corpus and labels
│   ├── generate_dataset.py
│   └── run_eval.py
├── frontend/
│   ├── src/                 # React application, API client, and tests
│   └── package.json
├── .env.example
└── README.md
```

## Prerequisites (macOS)

- Python 3.12.
- Node.js and npm versions supported by the installed Vite release.
- PostgreSQL 18 with the pgvector extension available to the server.
- Tesseract OCR installed and accessible on `PATH`.
- Poppler PDF utilities installed and accessible on `PATH`.
- A Gemini API key and a Gemini model name for LLM-backed extraction.

With Homebrew, the local toolchain can be installed with:

```bash
brew install python@3.12 node postgresql@18 pgvector tesseract poppler
brew services start postgresql@18
```

Create a local PostgreSQL database (and a database role if your PostgreSQL setup requires one):

```bash
createdb docintel
```

The application currently stores uploaded documents and LLM cache files on local disk; ensure the configured storage paths are writable.

## Environment Configuration

Create a private, untracked repository-root `.env` using `.env.example` as the reference. Set a non-empty `API_KEY`, `GEMINI_API_KEY`, and `GEMINI_MODEL` for authenticated API access and LLM processing. Do not commit the local `.env`.

| Variable | Default | Description |
|---|---|---|
| `DATABASE_URL` | `postgresql+psycopg://localhost:5432/docintel` | SQLAlchemy PostgreSQL connection URL. |
| `GEMINI_API_KEY` | Empty | Credential used by the Gemini extraction provider. |
| `GEMINI_MODEL` | Empty | Gemini model name; required to initialize the provider. |
| `GEMINI_MIN_INTERVAL_SECONDS` | `0.0` | Minimum interval between provider requests. |
| `API_KEY` | Empty | Shared API key required by protected API routes. |
| `UPLOAD_DIR` | `backend/storage` | Root directory for original uploaded files. Relative paths resolve from the repository root. |
| `LLM_CACHE_ENABLED` | `true` | Enables the successful-response filesystem cache. |
| `LLM_CACHE_DIR` | `backend/storage/llm_cache` | Directory for cached LLM responses. |
| `LLM_CHUNK_CHARS` | `120000` | Maximum extraction text chunk size configured for the LLM pipeline. |
| `MAX_UPLOAD_MB` | `25` | Maximum size of each uploaded file in MiB. |
| `CORS_ORIGINS` | `http://localhost:5173,http://127.0.0.1:5173` | Comma-separated browser origins allowed by the API. |
| `MAX_FILES_PER_REQUEST` | `20` | Maximum number of files accepted in one upload request. |
| `EMBEDDINGS_ENABLED` | `true` | Enables FastEmbed-backed semantic search and embedding generation. |
| `EMBEDDING_MODEL` | `BAAI/bge-small-en-v1.5` | FastEmbed model used for document/query embeddings. |
| `EMBEDDING_DIM` | `384` | Embedding dimension; must match the database vector column. |
| `EMBEDDING_CACHE_DIR` | `~/.cache/docintel/models` | Local FastEmbed model cache directory. |
| `SEARCH_MIN_SIMILARITY` | `0.80` | Minimum semantic similarity threshold, calibrated against the synthetic evaluation corpus. |
| `VITE_API_BASE_URL` | `http://localhost:8000/api` | Frontend API base URL; configure in `frontend/.env.local` when overriding the default. |
| `VITE_API_KEY` | Empty | Frontend request header value; set it to the same value as backend `API_KEY`. |

The backend settings are defined in `backend/app/config.py`; the repository `.env.example` contains the primary connection, Gemini, API-key, upload, and request-size settings. The frontend variables are read by the API client and documented in `frontend/.env.example`.

The `.env.example` values `your-gemini-api-key-here` and `change-me` are placeholders, not usable credentials. Replace them with local values; the defaults in the table are the settings model defaults.

## Local Setup & Run

### Backend

From the repository root, create and activate a Python environment, install dependencies, and initialize the schema:

```bash
cd backend
python3.12 -m venv .venv
source .venv/bin/activate
python -m pip install -r requirements.txt
python -m app.db.init_db
```

`init_db` enables the PostgreSQL `vector` extension and creates the SQLAlchemy tables. It does not run schema migrations; the project does not yet include Alembic. The destructive reset option requires explicit confirmation: `python -m app.db.init_db --reset --yes`.

Run the API in one terminal:

```bash
cd backend
source .venv/bin/activate
uvicorn app.main:app --reload --port 8000
```

Run the worker in a separate terminal:

```bash
cd backend
source .venv/bin/activate
python -m app.worker
```

The worker polls the PostgreSQL jobs table every two seconds by default. It can also be started with `python -m app.worker --once` for a single poll cycle.

Swagger UI is available at [http://localhost:8000/docs](http://localhost:8000/docs). Protected routes require the `X-API-Key` header matching `API_KEY`; `/api/health` is public. An unset backend key makes protected routes unavailable rather than disabling authentication.

### Frontend

Configure `frontend/.env.local` with the matching API key and, if needed, an API base URL. Then start the Vite development server:

```bash
cd frontend
npm ci
npm run dev
```

The development server uses port `5173`. The default API URL is `http://localhost:8000/api`.

## Testing

Run the backend suite from `backend/` with the virtual environment active:

```bash
cd backend
pytest -q
```

Run frontend tests, production build, and lint from `frontend/`:

```bash
cd frontend
npm test
npm run build
npm run lint
```

The recorded run in [docs/test-results.txt](docs/test-results.txt) reports **381 backend tests passed, 1 skipped**, and **35 frontend tests passed**.

## Synthetic Dataset & Evaluation

Generate the deterministic synthetic corpus (seed `42`) into a separate directory:

```bash
python evaluation/generate_dataset.py --out evaluation/data/generated --seed 42
```

The generator accepts `--seed` and `--large-pages`; use `--large-pages 1000` to include a generated 1,000-page PDF in a generated dataset. The evaluation runner can also generate a temporary large PDF for a run:

```bash
python evaluation/run_eval.py \
  --dataset evaluation/data \
  --output /tmp/docintel-eval-results.json \
  --llm-subset 12 \
  --large-pages 1000 \
  --report-out /tmp/docintel-eval-report.md
```

The runner checkpoints completed work in its JSON output and supports `--skip-llm`, `--all-llm`, and `--no-calibrate-search`. LLM evaluation requires the configured Gemini credentials; search calibration uses the configured FastEmbed model and may need to download it on first use. The stratified subset keeps evaluation bounded under provider quota limits.

Recorded highlights from [docs/evaluation-report.md](docs/evaluation-report.md):

- Reader/OCR processing matched the expected status and error code for **53/53 files (100.0%)**, including the synthetic 1,000-page PDF, processed in **2.646s**.
- The stratified 12-file extraction subset achieved **97.5% field accuracy (433/444)**, **58.3% exact invoices (7/12)**, and **92.0% line-item accuracy (80/87)**; the prompt-injection check passed.
- Validation measured **0.231 precision**, **1.000 recall**, and **0.375 F1** on the evaluated subset.
- Search calibration selected a `0.80` minimum similarity threshold, with **0.477 F1**, **0.356 precision**, and **0.720 recall** at that threshold.

## Known Limitations & Scalability Roadmap

- **Schema evolution:** replace `Base.metadata.create_all`-only initialization with Alembic migrations.
- **Job queue:** the current PostgreSQL-backed, polling queue is intentionally small and operationally simple; use a dedicated queue such as Redis/BullMQ if throughput and independent queue operations require it.
- **Document throughput:** OCR currently processes flagged PDF pages sequentially and loads PDF page structures through PyMuPDF; add parallel page OCR and streaming/large-file processing after profiling.
- **Search scale:** tune PostgreSQL GIN full-text and pgvector HNSW indexes against representative data and query workloads.
- **Access control:** the API currently uses one shared API key; add user authentication, tenant boundaries, and role-based access control (RBAC) before multi-user deployment.
- **Invoice cardinality:** extraction currently models one invoice per document; add multi-invoice-per-PDF segmentation and persistence if required.
- **Cross-source verification:** `backend/app/validation/cross_verify.py` contains a comparison helper, but it is not wired into the processing/API or frontend review flow.
