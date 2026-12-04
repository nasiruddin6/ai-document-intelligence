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
| `backend/.env` | FastAPI and Celery | The same password inside `DATABASE_URL` / `TEST_DATABASE_URL`; `SECRET_KEY`; `LLM_*` (extraction); `EMBEDDING_*` (semantic search) |

Generate a `SECRET_KEY` with `python3 -c "import secrets; print(secrets.token_urlsafe(48))"`.

Both `.env` files are git-ignored. **Never commit them.**

## 3. Start Infrastructure (PostgreSQL + Redis)

```bash
docker compose up -d
docker compose ps          # both services should report "healthy"
```

Check that pgvector is available:
```bash
docker exec -it doc-intel-postgres psql -U doc_intel -d doc_intel \
  -c "CREATE EXTENSION IF NOT EXISTS vector; SELECT extversion FROM pg_extension WHERE extname='vector';"
```

Create the test database (used by integration tests):
```bash
docker exec -it doc-intel-postgres psql -U doc_intel -d doc_intel -c "CREATE DATABASE doc_intel_test;"
```

## 4. Backend

The virtual environment lives at the repository root (`.venv/`, git-ignored). Python 3.12 is required: on systems where `python3` is older, call `python3.12` explicitly.

```bash
# From the repository root
python3.12 -m venv .venv
source .venv/bin/activate            # Windows: .venv\Scripts\activate
pip install --upgrade pip
pip install -r backend/requirements-dev.txt   # runtime + test/lint tools

cd backend
alembic upgrade head                 # (planned) once migrations exist
uvicorn app.main:app --reload --port 8000
```

When the backend is running:
- Health check: http://localhost:8000/health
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
pytest tests/unit                    # (planned) unit tests
pytest tests/integration             # (planned) requires docker compose services

# Frontend (planned)
cd frontend && npm test              # Jest
```

Test conventions:
- **Unit tests** must not call external services. OCR, the LLM, and embeddings are mocked behind interfaces.
- **Integration tests** use `TEST_DATABASE_URL` and real PostgreSQL and Redis.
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
| `type "vector" does not exist` | Run `CREATE EXTENSION vector;`, or make sure you use the `pgvector/pgvector` image |
| Port 5432 / 6379 already in use | Stop the local service or change `POSTGRES_PORT` / the compose port mapping |
| `POSTGRES_PASSWORD` compose error | Create the root `.env` from `.env.example` first |
