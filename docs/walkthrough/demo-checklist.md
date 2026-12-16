# Demo checklist

Checked on this machine on 2026-12-11. No public URL.

## Services

| Piece | How to see it | This machine |
|---|---|---|
| PostgreSQL | `pg_isready -h 127.0.0.1 -p 5432` | accepting connections. System PostgreSQL, not Docker. |
| Redis | `redis-cli -h 127.0.0.1 ping` | `PONG` |
| API | `cd backend && ../.venv/bin/uvicorn app.main:app --host 127.0.0.1 --port 8000` | `GET /health` healthy |
| Worker | `cd backend && ../.venv/bin/celery -A app.tasks.celery_app:celery_app worker --loglevel=INFO --queues=documents,ocr,extraction,validation,verification,maintenance` | process is running |
| Beat | `celery -A app.tasks.celery_app:celery_app beat --loglevel=INFO --schedule=/tmp/doc-intel-celerybeat` | not required for the upload demo. One Beat only. |
| Frontend | `cd frontend && npm run dev` | `http://localhost:3000` returned 200 |

Migrations were at Alembic head `e13000000013` after `alembic upgrade head`.

## What to click

| Step | Show | Skip |
|---|---|---|
| Intro | README purpose, one sentence | secrets |
| Architecture | `docs/architecture/system-architecture.md` | |
| Upload | new files, then explain status stays `uploaded` until process | |
| PDF | `demo-invoice.pdf` or `ai invoice test.pdf` text | invoice field cards |
| OCR | `banner-fixed-2.png` | `demo-scan.png` |
| Excel / CSV | `demo-lines.xlsx`, `demo-lines.csv` | `invalid-workbook.xlsx` |
| LLM fields | say off | any invented total |
| Validation | say it needs an invoice row | empty review as if it failed validation |
| Comparisons | say not run on live files | Verification as a success |
| Jobs | worker log and `empty.pdf` reprocess | |
| Keyword search | `INV-DEMO-1` | |
| Semantic search | say 503 until embeddings are set | a keyword hit labeled semantic |
| Manual edit | say no invoice to patch | |
| API | `/docs` and `/health` | |
| Tests | numbers in the walkthrough script | a claim that the full suite was green after the last two test edits |

## Sample files that exist in git

| Need | File | Note |
|---|---|---|
| CSV rows | `sample_data/upload-tests/valid/invoice-lines.csv` | safe to upload |
| CSV variants | `sample_data/spreadsheets/expenses-comma.csv` and the other delimiter files | not invoice-shaped |
| Empty PDF | `sample_data/pdf-tests/empty.pdf` | use for the failed reprocess |
| Corrupt PDF | `sample_data/pdf-tests/corrupted.pdf` | upload rejects it |
| Digital invoice PDF | not in the tree | README points at `sample_data/invoices/pdf/`. Regenerate with `cd backend && ../.venv/bin/python -m tests.pdf_samples ../sample_data/pdf-tests` |
| Scanned PDF / PNG / JPG | not in the tree | `cd backend && ../.venv/bin/python -m tests.ocr_samples ../sample_data/invoices/images` |
| XLSX invoice | not in the tree | `invalid-workbook.xlsx` is not usable. `demo-lines.xlsx` exists only as an already uploaded document, not as a committed sample |

PDF-to-PDF and PDF-to-Excel need two stored invoices. Those rows are not in the database.

## AI configuration (do not fill keys into git)

`backend/.env` today: extraction disabled, no LLM provider, URL, model, or key. Same for embeddings.

```
INVOICE_EXTRACTION_ENABLED=true
LLM_PROVIDER=openai_compatible
LLM_BASE_URL=https://api.openai.com/v1
LLM_MODEL=your-model
LLM_API_KEY=

EMBEDDING_PROVIDER=openai_compatible
EMBEDDING_BASE_URL=https://api.openai.com/v1
EMBEDDING_MODEL=your-embedding-model
EMBEDDING_API_KEY=
EMBEDDING_DIMENSIONS=1024
```

Restart API and worker after a real key is added. Until then, live extraction, validation findings, both comparisons, semantic search, and manual correction cannot be demonstrated.
