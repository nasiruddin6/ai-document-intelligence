# Final demonstration checklist

Local verification on 2026-12-11. There is no public deployed URL. API was `http://127.0.0.1:8000`. Dashboard was `http://localhost:3000`.

| Check | Result | Evidence |
|---|---|---|
| Backend starts | Pass | Uvicorn answered `GET /health` with `healthy`. |
| Frontend starts | Pass | Next.js served the dashboard. Counts loaded from the API (16 documents). |
| PostgreSQL | Pass | `GET /health/ready` reported database `up`. |
| Redis | Pass | `PING` returned `PONG`. Worker log showed a Redis connection. |
| Celery worker | Pass | Worker became ready on queues documents, ocr, extraction, validation, verification, maintenance. Upload jobs moved out of `queued`. |
| Document upload | Pass | PDF, PNG, XLSX, and CSV returned created document ids. |
| PDF processing | Pass | Native text stored exactly: `DEMO INVOICE INV-DEMO-1 Acme Supplies total 115.00`. Status `extracted`. |
| Image OCR | Partial | Pipeline ran (`method: ocr`, status `review_required`). Live Pillow caption was read as `Voice NMG. Tacme Supplies` at confidence 25.73, not the source string. Do not present this sample as accurate OCR. |
| Excel | Pass | Sheet `Lines` stored `Bolts \| 2 \| 20`. |
| CSV | Pass | Row `Washers \| 4 \| 8` stored. |
| AI extraction | Not live | `LLM_PROVIDER`, `LLM_MODEL`, `LLM_BASE_URL`, and `LLM_API_KEY` are empty. `INVOICE_EXTRACTION_ENABLED` is off. New PDF has zero invoices. Pytest with a fake provider is in the 156 passing tests below. |
| Validation | Not live | No stored invoice to validate. `tests/test_financial_validation.py` is included in 156 passed. |
| Cross-document verification | Not live | No invoice pair to compare. Comparison tests are included in those 156 passed. |
| Keyword search | Pass | `q=INV-DEMO-1` returned total 1. |
| Semantic search | Not configured | `GET /search/semantic` returned 503 `embedding_not_configured`. |
| Manual correction | Not live | Invoice list is empty, so PATCH was not called. |
| Failed-job reprocess | Pass | `empty.pdf` was already `failed`. `POST /reprocess` queued job `213f2569-0ab5-4fbf-9059-740a85ed1706`. Worker finished it `failed` again (`no_text_found` class of document). |
| Migrations | Pass after upgrade | Before this check the database was at `7dfcf9efb0f2`. `alembic upgrade head` reached `e13000000013`. |
| File storage | Pass | `storage/` contained 18 files after the new uploads. |
| API connectivity | Pass | Dashboard on `http://localhost:3000` showed live totals. |
| Frontend connectivity | Pass | Same page. Use `localhost`, not `127.0.0.1`, or the browser origin misses CORS. |
| Error handling | Pass on the dev server | Missing id: 404 `not_found`. Bad `sort`: 422 `validation_error`. Semantic search: 503 JSON error. `APP_ENV` is `development`. A production process was not started. |
| Docker deployment | Not run | `docker` is not installed here. |

Pytest this session: `test_financial_validation.py`, `test_comparison.py`, `test_invoice_extraction.py` (integration), `test_comparison.py` (integration) — 156 passed. That does not replace a live LLM call.

Dashboard label "Successfully processed" counts status `completed` only. Extracted files stay at 0 in that card.
