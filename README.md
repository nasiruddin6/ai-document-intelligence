# AI-Powered Document Intelligence System

A system for ingesting financial documents, extracting invoice data with OCR and an LLM, validating the calculations, comparing documents, and searching them by keyword or meaning. It provides a FastAPI backend and a Next.js dashboard.

> **Project status: 🚧 Phase 0 — Scaffolding.** The repository contains the folder structure, architecture, and database design. Application features are **not implemented yet**.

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

See [docs/architecture.md](docs/architecture.md) for the full design and [docs/database-schema.md](docs/database-schema.md) for the data model.

## Repository Structure

```
ai-document-intelligence/
├── backend/                    # Python / FastAPI service
│   ├── app/
│   │   ├── api/v1/endpoints/   # HTTP route handlers (thin; no business logic)
│   │   ├── core/               # Settings, logging, exceptions, security
│   │   ├── db/                 # SQLAlchemy engine, session, base metadata
│   │   ├── models/             # ORM models
│   │   ├── schemas/            # Pydantic request/response and LLM output schemas
│   │   ├── services/           # Business logic by domain
│   │   │   ├── ingestion/      #   upload validation, storage, type dispatch
│   │   │   ├── ocr/            #   PyMuPDF text + Tesseract OCR
│   │   │   ├── extraction/     #   LLM client, prompts, structured parsing
│   │   │   ├── validation/     #   financial rule engine
│   │   │   ├── comparison/     #   PDF↔PDF, PDF↔Excel diffing
│   │   │   └── search/         #   keyword, semantic, hybrid search
│   │   ├── workers/            # Celery app + tasks
│   │   └── utils/              # Small shared helpers
│   └── migrations/             # Alembic migrations
├── frontend/                   # Next.js + TypeScript dashboard
│   ├── public/                 # Static assets
│   └── src/
│       ├── app/                # App Router pages and layouts
│       ├── components/         # Reusable UI components
│       ├── hooks/              # Custom React hooks
│       ├── lib/api/            # Typed API client for the backend
│       └── types/              # Shared TypeScript types
├── tests/
│   ├── backend/unit/           # Pytest unit tests (external services mocked)
│   ├── backend/integration/    # Pytest tests against real Postgres/Redis
│   ├── frontend/               # Jest tests for the dashboard
│   ├── e2e/                    # End-to-end tests (future)
│   └── fixtures/               # Small test inputs
├── sample_data/                # Synthetic demo documents + expected outputs
├── scripts/                    # Developer/ops helper scripts
├── docs/                       # Architecture, schema, setup docs
├── docker-compose.yml          # Local Postgres (pgvector) + Redis
├── .env.example                # Environment variable template
└── .gitignore
```

## Quick Start

```bash
cp .env.example .env            # then edit the placeholder values
docker compose up -d            # start PostgreSQL (pgvector) + Redis
```

Backend, worker, and frontend start commands are documented in **[docs/development-setup.md](docs/development-setup.md)**. They become usable once the dependency manifests are added in the next phase.

## Documentation

| Document | Description |
|----------|-------------|
| [docs/architecture.md](docs/architecture.md) | Components, processing pipeline, design decisions, API outline |
| [docs/database-schema.md](docs/database-schema.md) | Proposed tables, ER diagram, indexes |
| [docs/development-setup.md](docs/development-setup.md) | Local environment setup, testing, troubleshooting |

## Security Notes

- Secrets are provided only through environment variables. `.env` is git-ignored.
- Never put secrets in `NEXT_PUBLIC_*` variables, because those are exposed to the browser.
- `sample_data/` must contain **synthetic** documents only. Never commit real invoices or personal data.

## Roadmap

- [x] Phase 0: Project structure, architecture & schema design
- [ ] Phase 1: Backend foundation (config, DB models, migrations, health endpoint)
- [ ] Phase 2: Ingestion + text extraction (PyMuPDF, Tesseract, Pandas)
- [ ] Phase 3: LLM invoice extraction + financial validation
- [ ] Phase 4: Document comparison (PDF↔PDF, PDF↔Excel)
- [ ] Phase 5: Keyword + semantic search
- [ ] Phase 6: Next.js dashboard
- [ ] Phase 7: Hardening, test coverage, containerised deployment
