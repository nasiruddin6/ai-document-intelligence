# Development Setup

> **Status:** The repository currently contains only the project skeleton and documentation. Steps marked **(planned)** depend on dependency manifests (`backend/pyproject.toml`, `frontend/package.json`) that will be added in the next phase.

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
cp .env.example .env
```

Edit `.env` and set at least:
- `POSTGRES_PASSWORD`, and the matching password inside `DATABASE_URL` / `TEST_DATABASE_URL`
- `SECRET_KEY` (generate one with `python3 -c "import secrets; print(secrets.token_urlsafe(48))"`)
- `LLM_PROVIDER`, `LLM_MODEL`, `LLM_API_KEY` (needed only for extraction features)
- `EMBEDDING_*` (needed only for semantic search)

`.env` is git-ignored. **Never commit it.**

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

## 4. Backend (planned)

```bash
cd backend
python3 -m venv .venv
source .venv/bin/activate            # Windows: .venv\Scripts\activate
pip install --upgrade pip
pip install -e ".[dev]"              # (planned) requires backend/pyproject.toml

alembic upgrade head                 # (planned) apply database migrations
uvicorn app.main:app --reload --port 8000   # (planned)
```

When the backend is running:
- API: http://localhost:8000/api/v1
- OpenAPI docs: http://localhost:8000/docs

## 5. Celery Worker (planned)

Run the worker in a separate terminal with the virtualenv activated:
```bash
cd backend
celery -A app.workers.celery_app worker --loglevel=INFO   # (planned)
```

## 6. Frontend (planned)

```bash
cd frontend
npm install                          # (planned) requires frontend/package.json
npm run dev                          # http://localhost:3000
```

The frontend reads `NEXT_PUBLIC_API_BASE_URL`. Expose it to Next.js through `frontend/.env.local`, or load it from the root `.env` as decided during implementation.

## 7. Running Tests (planned)

```bash
# Backend (from repo root, virtualenv active)
pytest tests/backend/unit
pytest tests/backend/integration     # requires docker compose services

# Frontend
cd frontend && npm test              # Jest
```

Test conventions:
- **Unit tests** must not call external services. OCR, the LLM, and embeddings are mocked behind interfaces.
- **Integration tests** use `TEST_DATABASE_URL` and real PostgreSQL and Redis.
- Fixtures come from `tests/fixtures/` and `sample_data/`. Only synthetic, non-confidential documents are allowed.

## 8. Code Quality (planned)

| Area | Tool |
|------|------|
| Python lint + format | Ruff |
| Python types | mypy |
| TS/JS lint | ESLint (Next.js config) |
| TS/JS format | Prettier |
| Git hooks | pre-commit |

## 9. Branching & Commits

- `main` must always be in a working state. Develop features on `feature/<short-name>` branches.
- Use Conventional Commit messages (`feat:`, `fix:`, `docs:`, `test:`, `chore:`, `refactor:`).

## 10. Troubleshooting

| Symptom | Fix |
|---------|-----|
| `TesseractNotFoundError` | Set `TESSERACT_CMD` to the binary path (`which tesseract`) |
| `type "vector" does not exist` | Run `CREATE EXTENSION vector;`, or make sure you use the `pgvector/pgvector` image |
| Port 5432 / 6379 already in use | Stop the local service or change `POSTGRES_PORT` / the compose port mapping |
| `POSTGRES_PASSWORD` compose error | Create `.env` from `.env.example` first |
