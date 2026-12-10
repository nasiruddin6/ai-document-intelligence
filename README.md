# AI-Powered Document Intelligence System

A FastAPI and Next.js system that ingests financial documents, extracts text and invoice fields, checks the arithmetic, compares two documents, and searches them. Long work runs in Celery. PostgreSQL stores documents, invoices, and pgvector embeddings. Redis is the broker.

This repository was built with AI coding assistants (Codex, then Cursor). The assistants wrote code from the phase specifications. Test counts and evaluation scores in this README are copied from recorded local runs, not estimated.

## Technology

| Layer | Choice |
|---|---|
| API | Python 3.12, FastAPI, Pydantic |
| Jobs | Celery, Redis |
| Database | PostgreSQL 16, SQLAlchemy 2, Alembic, pgvector |
| Documents | PyMuPDF, Tesseract, Pillow, pandas, OpenPyXL, xlrd |
| AI | OpenAI-compatible HTTP API for invoice JSON and embeddings. Optional. |
| UI | Next.js App Router, TypeScript, Tailwind CSS |
| Tests | pytest, Vitest, Testing Library |

## Architecture

```mermaid
flowchart LR
    UI[Next.js] --> API[FastAPI]
    API --> PG[(PostgreSQL + pgvector)]
    API --> Redis[(Redis)]
    Redis --> Worker[Celery worker]
    Worker --> PG
    Worker --> Files[Document storage]
    Worker --> LLM[LLM and embedding HTTP APIs]
```

Detail: [docs/architecture/system-architecture.md](docs/architecture/system-architecture.md).

## Database

PostgreSQL holds documents, extracted text, spreadsheet rows, invoices, validation errors, comparisons, background jobs, and `document_chunks` vectors. Diagram and tables: [docs/database/schema.md](docs/database/schema.md).

## Folder structure

```
ai-document-intelligence/
├── backend/          FastAPI app, Celery tasks, Alembic migrations, pytest
├── frontend/         Next.js dashboard
├── docs/             Architecture, API, processing, evaluation, deployment
├── sample_data/      Synthetic files only
├── storage/          Uploaded files (git-ignored)
├── docker-compose.yml
└── .env.example      Compose passwords template, not a real secret file
```

## Install

Requirements: Python 3.12, Node.js 20+, PostgreSQL 16 with pgvector, Redis, and Tesseract (`tesseract-ocr`).

```bash
cp .env.example .env
cp backend/.env.example backend/.env
# Edit both files. Do not commit them.

python3.12 -m venv .venv
source .venv/bin/activate
pip install -r backend/requirements.txt -r backend/requirements-dev.txt
cd frontend && npm install
```

On Ubuntu, `postgresql-16-pgvector` must be installed and a superuser must run `CREATE EXTENSION vector` once in `doc_intel` and `doc_intel_test`. The application user cannot create that extension.

Apply migrations from `backend/` with the virtualenv active:

```bash
alembic upgrade head
```

## Environment

Backend settings are environment variables, listed in `backend/.env.example`. Secrets (`DB_PASSWORD`, `SECRET_KEY`, `LLM_API_KEY`, `EMBEDDING_API_KEY`) belong only in `backend/.env`.

The dashboard reads `NEXT_PUBLIC_API_URL` (default `http://localhost:8000/api/v1`). That value is public in the browser. Do not put keys in it.

Invoice extraction stays off until `INVOICE_EXTRACTION_ENABLED=true` and `LLM_PROVIDER`, `LLM_BASE_URL`, `LLM_MODEL`, and `LLM_API_KEY` are set. Semantic search stays unavailable until the matching `EMBEDDING_*` variables are set. `EMBEDDING_DIMENSIONS` must stay `1024` unless the `document_chunks` column is migrated.

`APP_ENV=production` refuses the default `SECRET_KEY` and refuses `CELERY_TASK_ALWAYS_EAGER=true`.

## Run locally

Three processes, each from a terminal at the repository root unless noted.

```bash
source .venv/bin/activate
cd backend
uvicorn app.main:app --reload --port 8000
```

API docs: `http://127.0.0.1:8000/docs`. Liveness: `http://127.0.0.1:8000/health`.

```bash
cd frontend
npm run dev
```

Open `http://localhost:3000`. Use `localhost`, not `127.0.0.1`, so the browser origin matches `CORS_ALLOWED_ORIGINS`.

```bash
source .venv/bin/activate
cd backend
celery -A app.tasks.celery_app:celery_app worker --loglevel=INFO --queues=documents,ocr,extraction,validation,verification,maintenance
```

```bash
celery -A app.tasks.celery_app:celery_app beat --loglevel=INFO --schedule=/tmp/doc-intel-celerybeat
```

Run one Beat process. Redis and Postgres can come from `docker compose up -d` when Docker is installed. This workspace did not have Docker available, so the Compose stack was not started here.

## API

Versioned routes are under `/api/v1`. Reference and sample JSON: [docs/api/api-documentation.md](docs/api/api-documentation.md). Interactive schema: `/docs`.

## Tests and evaluation

```bash
cd backend && python -m pytest
cd frontend && npm test
cd backend && python -m tests.evaluation.measure
```

The last command rewrites `docs/evaluation/evaluation-report.md` and `docs/evaluation/results.json` from that run.

Recorded local results (not a production benchmark):

- Backend pytest, one full run: 876 passed, 4 failed. Those four were migration and schema checks. After the fixes, the migration file and the table-registration test passed (7 tests). The full suite was not repeated after that.
- Frontend Vitest: 5 passed.
- OCR, image-ops, and comparison tests after the OCR fix: 129 passed.
- Evaluation on the synthetic labeled set: 8/8 cases passed. Field token checks 9/9. Validation confusion tp 2, tn 1, fp 0, fn 0. PDF-to-PDF and PDF-to-Excel each 7/7 labeled decisions. Image OCR on the small caption PNG passed (22 characters). Live LLM accuracy was not measured.

Write-up: [docs/testing/evaluation-report.md](docs/testing/evaluation-report.md).

## Limitations

- No live LLM or paid embedding call is part of the test suite. Semantic tests use a local fake embedder.
- Comparison evaluation scores labeled records, not an OCR-then-compare pipeline.
- The Next.js UI covers dashboard, upload, list, detail, review, verification, search, and the processing monitor. It is not a finished multi-tenant product.
- Authentication is not implemented.
- Docker images are prepared in this repository. A full container deployment was not run here, so this README does not claim that deployment succeeded.
- `CREATE EXTENSION vector` needs a database superuser the first time.

## AI assistance

Phases were implemented with AI coding agents. Prompt notes: [docs/ai/ai-prompts.md](docs/ai/ai-prompts.md). The invoice instruction sent to a configured LLM is `backend/app/prompts/invoice-v1.txt`.

Deployment steps: [docs/deployment/deployment-guide.md](docs/deployment/deployment-guide.md).
