# Development Setup

> **Status:** The repository contains the project skeleton, documentation, and a minimal FastAPI app with a `/health` endpoint. Steps marked **(planned)** depend on code or manifests (Alembic migrations, the Celery app, `frontend/package.json`) that don't exist yet.

## 1. Prerequisites

| Tool | Version | Purpose | Check |
|------|---------|---------|-------|
| Git | 2.40+ | Version control | `git --version` |
| Python | 3.11+ | Backend & workers | `python3 --version` |
| Node.js | 20 LTS+ | Next.js frontend | `node --version` |
| npm | 10+ (or pnpm) | Frontend packages | `npm --version` |
| Docker + Compose v2 | recent | PostgreSQL + pgvector, Redis | `docker compose version` |
| Tesseract OCR | 5.x | OCR engine (system binary) | `tesseract --version` |

### Installing Tesseract

```bash
# Ubuntu / Debian
sudo apt-get update && sudo apt-get install -y tesseract-ocr tesseract-ocr-eng

# macOS (Homebrew)
brew install tesseract

# Windows: install the UB-Mannheim build, then set TESSERACT_CMD in .env
```

Install extra language packs (for example `tesseract-ocr-deu`) only if you need them, and add them to `OCR_LANGUAGES`.

## 2. Clone & Configure Environment

```bash
git clone <repository-url> ai-document-intelligence
cd ai-document-intelligence
cp .env.example .env                    # docker compose + frontend values
cp backend/.env.example backend/.env    # backend application settings
```

There are two environment files:

| File | Used by | Set at least |
|------|---------|--------------|
| `.env` (root) | `docker compose` | `POSTGRES_PASSWORD` |
| `backend/.env` | FastAPI, Celery, Alembic | `DB_HOST`, `DB_PORT`, `DB_NAME`, `DB_USER`, `DB_PASSWORD`; `SECRET_KEY`; `LLM_*` (extraction); `EMBEDDING_*` (semantic search) |

Generate a `SECRET_KEY` with `python3 -c "import secrets; print(secrets.token_urlsafe(48))"`.

Both `.env` files are git-ignored. **Never commit them.**

## 3. Start Infrastructure (PostgreSQL + Redis)

Choose **one** of the two options. Either way the backend only needs the
`DB_*` values in `backend/.env` to point at the server.

### Option A: native PostgreSQL 16 (no Docker)

```bash
# Ubuntu: install server (+ pgvector, needed later for semantic search)
sudo apt-get install -y postgresql-16 postgresql-16-pgvector redis-server

# Create a least-privilege role and the two databases (run as a superuser)
sudo -u postgres psql <<'SQL'
CREATE ROLE doc_intel LOGIN NOSUPERUSER NOCREATEDB NOCREATEROLE PASSWORD 'choose-a-strong-password';
CREATE DATABASE doc_intel      OWNER doc_intel ENCODING 'UTF8' TEMPLATE template0;
CREATE DATABASE doc_intel_test OWNER doc_intel ENCODING 'UTF8' TEMPLATE template0;
SQL
```

Put the same password in `DB_PASSWORD` in `backend/.env`.

### Option B: Docker Compose

```bash
docker compose up -d       # uses POSTGRES_* from the root .env
docker compose ps          # both services should report "healthy"
docker exec -it doc-intel-postgres psql -U doc_intel -d doc_intel -c "CREATE DATABASE doc_intel_test;"
```

Set `DB_USER` / `DB_PASSWORD` / `DB_NAME` in `backend/.env` to the same values as `POSTGRES_*`.

### Apply migrations

```bash
cd backend                 # virtualenv active (see section 4)
alembic upgrade head       # create / update the schema
alembic current            # shows the applied revision, e.g. 482723fcc0a1 (head)
```

Common Alembic commands:

| Command | Purpose |
|---------|---------|
| `alembic revision --autogenerate -m "add documents table"` | Generate a migration from model changes (always review it) |
| `alembic upgrade head` | Apply all pending migrations |
| `alembic downgrade -1` | Undo the last migration |
| `alembic check` | Fail if models have changes with no migration |
| `alembic upgrade head --sql` | Print the SQL instead of running it |

Alembic reads the connection from `DB_*`; `alembic.ini` never contains credentials.

## 4. Backend

The virtual environment lives at the repository root (`.venv/`, git-ignored). Python 3.12 is required: on systems where `python3` is older, call `python3.12` explicitly.

```bash
# From the repository root
python3.12 -m venv .venv
source .venv/bin/activate            # Windows: .venv\Scripts\activate
pip install --upgrade pip
pip install -r backend/requirements-dev.txt   # runtime + test/lint tools

cd backend
alembic upgrade head
uvicorn app.main:app --reload --port 8000
```

When the backend is running:
- Liveness: http://localhost:8000/health (process is up)
- Readiness: http://localhost:8000/health/ready (database reachable; 503 if not)
- Swagger UI: http://localhost:8000/docs
- OpenAPI schema: http://localhost:8000/openapi.json

Every response carries an `X-Request-ID` header, and the same ID appears in every log line for that request. Errors always use one JSON shape: `{"error": {"code", "message", "request_id"}}`.

Dependencies are pinned to exact versions. `opentelemetry-api` is pinned to 1.45.3 on purpose: see the comment in `backend/requirements.txt`.

## 5. Celery Worker (planned)

Run the worker in a separate terminal with the virtualenv activated:
```bash
cd backend
celery -A app.tasks.celery_app worker --loglevel=INFO   # (planned)
```

## 6. Frontend (planned)

```bash
cd frontend
npm install                          # (planned) requires frontend/package.json
npm run dev                          # http://localhost:3000
```

The frontend reads `NEXT_PUBLIC_API_BASE_URL`. Copy it from the root `.env.example` into `frontend/.env.local`.

## 7. Running Tests

```bash
# Backend (from backend/, virtualenv active; settings in backend/pyproject.toml)
pytest                               # all backend tests
pytest -v --cov=app --cov-report=term-missing   # with coverage
pytest -m "not integration"          # unit tests only: no database needed
pytest -m integration                # integration tests: need the test database

# Frontend (planned)
cd frontend && npm test              # Jest
```

Test conventions:
- **Unit tests** must not call external services. OCR, the LLM, and embeddings are mocked behind interfaces.
- **Integration tests** (`backend/tests/integration/`) use the database named by `DB_TEST_NAME`. They refuse to run unless the name ends in `_test`, and are skipped (with the reason shown) if it is unreachable.
- Fixtures come from `tests/fixtures/` and `sample_data/`. Only synthetic, non-confidential documents are allowed.

## 8. Code Quality

| Area | Tool | Command (from `backend/`) |
|------|------|---------------------------|
| Python lint | Ruff | `ruff check .` |
| Python format | Ruff | `ruff format .` |
| Python types | mypy (strict) | `mypy app tests` |
| TS/JS lint | ESLint (planned) | |
| TS/JS format | Prettier (planned) | |
| Git hooks | pre-commit (planned) | |

Tool settings live in `backend/pyproject.toml`.

## 9. Branching & Commits

- `main` must always be in a working state. Develop features on `feature/<short-name>` branches.
- Use Conventional Commit messages (`feat:`, `fix:`, `docs:`, `test:`, `chore:`, `refactor:`).

## 10. Troubleshooting

| Symptom | Fix |
|---------|-----|
| `TesseractNotFoundError` | Set `TESSERACT_CMD` to the binary path (`which tesseract`) |
| `/health/ready` returns 503 | PostgreSQL is down or `DB_*` is wrong; the server log says which |
| `password authentication failed` | `DB_USER` / `DB_PASSWORD` in `backend/.env` don't match the database role |
| `type "vector" does not exist` | Run `CREATE EXTENSION vector;`, or make sure you use the `pgvector/pgvector` image |
| Port 5432 / 6379 already in use | Stop the local service or change `POSTGRES_PORT` / the compose port mapping |
| `POSTGRES_PASSWORD` compose error | Create the root `.env` from `.env.example` first |
