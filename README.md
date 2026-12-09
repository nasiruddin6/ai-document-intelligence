# AI-Powered Document Intelligence System

A system for ingesting financial documents, extracting invoice data with OCR and an LLM, validating the calculations, comparing documents, and searching them by keyword or meaning. It provides a FastAPI backend and a Next.js dashboard.

> **Project status: 🚧 Phase 0 — Foundation.** The repository contains the folder structure, the architecture and database design, and a configured FastAPI backend (typed settings, logging, error handling, PostgreSQL + Alembic, liveness and readiness checks, core database schema, document upload API, PDF text extraction engine, OCR engine, spreadsheet engine, unified processing pipeline, 647 passing tests). LLM invoice extraction, validation, comparison, search and the dashboard are **not implemented yet**.

---

## Features (planned)

- **Multi-format ingestion:** PDF, JPG, PNG, TIFF, XLSX, XLS, CSV
- **Text extraction:** native PDF text through PyMuPDF, with a Tesseract OCR fallback for scanned pages and images
- **AI invoice extraction:** the LLM returns structured JSON, which is validated against a schema
- **Financial validation:** deterministic `Decimal`-based checks of line totals, subtotal, tax, and grand total
- **Document comparison:** PDF ↔ PDF and PDF ↔ Excel, at field and line-item level
- **Search:** keyword search (PostgreSQL full-text), semantic search (pgvector), and a hybrid of both
- **REST API:** versioned under `/api/v1`, with OpenAPI docs
- **Dashboard:** upload documents, track processing, review extracted data, compare, and search
- **Asynchronous processing:** Celery workers with Redis

## Tech Stack

| Layer | Technology |
|-------|------------|
| Frontend | Next.js, TypeScript |
| Backend API | Python, FastAPI, Pydantic |
| Database / ORM | PostgreSQL 16, SQLAlchemy 2.x, Alembic |
| Vector search | pgvector |
| OCR / PDF | Tesseract, PyMuPDF |
| Spreadsheets | Pandas, OpenPyXL |
| AI | LLM API (provider-agnostic interface) |
| Background jobs | Celery, Redis |
| Testing | Pytest, Jest |

## Architecture at a Glance

```mermaid
flowchart LR
    UI[Next.js Dashboard] --> API[FastAPI]
    API --> PG[(PostgreSQL + pgvector)]
    API --> R[(Redis)]
    R --> W[Celery Workers]
    W --> OCR[PyMuPDF / Tesseract / Pandas]
    W --> LLM[[LLM API]]
    W --> PG
```

See [docs/architecture/architecture.md](docs/architecture/architecture.md) for the full design and [docs/database/schema.md](docs/database/schema.md) for the data model.

## Project Structure

```
ai-document-intelligence/
├── backend/                     # Python / FastAPI service
│   ├── app/
│   │   ├── main.py              # FastAPI app factory (middleware, error handlers, routers)
│   │   ├── api/                 # HTTP route handlers (thin; no business logic)
│   │   ├── core/                # Settings, logging, request-ID middleware, error handling
│   │   ├── db/                  # SQLAlchemy engine, session, base metadata
│   │   ├── models/              # SQLAlchemy ORM models
│   │   ├── schemas/             # Pydantic request/response and LLM output schemas
│   │   ├── services/            # Use-case orchestration (ingestion, extraction, comparison, search)
│   │   ├── processors/          # File readers: PyMuPDF, Tesseract OCR, Pandas/OpenPyXL
│   │   ├── validators/          # Deterministic financial validation rules
│   │   ├── tasks/               # Celery app + background tasks
│   │   └── utils/               # Small shared helpers
│   ├── migrations/              # Alembic migrations (env.py + versions/)
│   ├── alembic.ini              # Alembic config (no credentials; reads DB_*)
│   ├── tests/                   # Pytest suite (unit/, integration/)
│   ├── requirements.txt         # Runtime dependencies
│   ├── requirements-dev.txt     # Test and lint tools
│   ├── pyproject.toml           # Pytest, Ruff and mypy configuration
│   └── .env.example             # Backend environment template
├── frontend/                    # Next.js + TypeScript dashboard (scaffold pending)
│   ├── public/
│   └── src/{app,components,hooks,lib/api,types}/
├── docs/
│   ├── architecture/            # System architecture and design decisions
│   ├── database/                # Implemented schema (schema.md) + original proposal
│   └── development-setup.md     # Local setup guide
├── storage/                     # Local uploaded documents (contents git-ignored)
├── scripts/                     # Developer/ops helper scripts
├── sample_data/                 # Synthetic demo documents + expected outputs
├── tests/                       # Cross-cutting tests: frontend (Jest), e2e, shared fixtures
├── docker-compose.yml           # Local PostgreSQL (pgvector) + Redis
├── .env.example                 # Compose + frontend environment template
└── .gitignore
```

## Quick Start

```bash
cp .env.example .env                       # then edit the placeholder values
cp backend/.env.example backend/.env
docker compose up -d                       # PostgreSQL (pgvector) + Redis

python3.12 -m venv .venv && source .venv/bin/activate
pip install -r backend/requirements-dev.txt
cd backend
alembic upgrade head                       # apply database migrations
pytest                                     # run the test suite
uvicorn app.main:app --reload --port 8000  # http://localhost:8000/docs
```

The full guide, including the worker, frontend, and tests, is in **[docs/development-setup.md](docs/development-setup.md)**.

## Documentation

| Document | Description |
|----------|-------------|
| [docs/architecture/architecture.md](docs/architecture/architecture.md) | Components, processing pipeline, design decisions, API outline |
| [docs/database/schema.md](docs/database/schema.md) | Implemented schema: tables, relationships, cascades, indexes |
| [docs/database/database-schema.md](docs/database/database-schema.md) | Original proposal, incl. planned comparison and embedding tables |
| [docs/api/documents.md](docs/api/documents.md) | Upload, list and detail endpoints, limits, error codes |
| [docs/processing/pdf-extraction.md](docs/processing/pdf-extraction.md) | PDF engine: page classification, batching, OCR hand-off, manual run |
| [docs/processing/ocr.md](docs/processing/ocr.md) | OCR engine: quality checks, preprocessing, confidence, errors, manual run |
| [docs/processing/spreadsheets.md](docs/processing/spreadsheets.md) | Spreadsheet engine: XLSX/XLS/CSV, normalisation rules, formula safety, storage |
| [docs/processing/pipeline.md](docs/processing/pipeline.md) | Unified pipeline: one interface for all formats, statuses, review reasons, retries, no double processing |
| [docs/processing/search.md](docs/processing/search.md) | Keyword, pgvector semantic and hybrid search |
| [docs/development-setup.md](docs/development-setup.md) | Local environment setup, testing, troubleshooting |

## Security Notes

- Secrets are provided only through environment variables. Both `.env` files are git-ignored.
- Uploaded documents in `storage/` are git-ignored.
- Never put secrets in `NEXT_PUBLIC_*` variables, because those are exposed to the browser.
- `sample_data/` must contain **synthetic** documents only. Never commit real invoices or personal data.

## Roadmap

- [x] Phase 0: Project structure, architecture & schema design, `/health` endpoint
- [x] Phase 1: Backend environment (pinned deps, typed config, logging, error handling, `/health`, tests)
- [x] Phase 2: PostgreSQL integration (SQLAlchemy 2, pooling, sessions, Alembic, readiness check)
- [x] Phase 3: Core schema (6 tables, cascades, indexes, migration, model tests)
- [x] Phase 4: Document upload API (validation, dedup, storage, list/detail)
- [x] Phase 5: PDF processing (PyMuPDF, page batches, scanned/empty/corrupted/password detection, metadata)
- [x] Phase 6: OCR engine (Tesseract, image quality checks, preprocessing, multi-frame TIFF, scanned PDF pages)
- [x] Phase 7: Spreadsheet engine (XLSX/XLS/CSV, multi-sheet, merged cells, dates/currency, encodings, structured rows)
- [x] Phase 8: Unified processing pipeline (one interface, content-based routing, statuses, retries, atomic claim, normalised content API)
- [ ] Phase 2: Ingestion + text extraction (PyMuPDF, Tesseract, Pandas)
- [ ] Phase 3: LLM invoice extraction + financial validation
- [ ] Phase 4: Document comparison (PDF↔PDF, PDF↔Excel)
- [ ] Phase 5: Keyword + semantic search
- [ ] Phase 6: Next.js dashboard
- [ ] Phase 7: Hardening, test coverage, containerised deployment

Background processing setup: [Redis/Celery worker and recovery guide](docs/processing/background-jobs.md).
