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
| Image OCR | Pass after fix | First live caption was `Voice NMG. Tacme Supplies` at 25.73%. Cause: deskew treated one text line as tilted (~12°) and then shrank the enlarged glyphs. A single text band is no longer rotated. Live re-upload of the same caption returned `INVOICE INV-IMG-1 Acme Supplies` at confidence 93.25, status `extracted`. Library checks on clean, 6° skew, noise, fade, half-size blur, and a 110 dpi page all kept the labeled tokens (confidence 87–95). Table rows can still misread a word (`Office` as `Ottice`). |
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
| Docker deployment | Not run | `docker` and `podman` are absent. Installing them needs a sudo password, which was not available. Compose was not started, so the existing PostgreSQL data was left untouched. |

Automated tests this work: full `pytest` 883 passed, then 2 failed because a bitmap scan caption is no longer treated as blank. Those two pipeline tests were updated and re-run: 2 passed. OCR image-ops and processor: 86 passed. Financial validation, comparison, and fake-provider extraction: 156 passed. Passing tests are not a live LLM or embedding call.

Dashboard label "Successfully processed" counts status `completed` only. Extracted files stay at 0 in that card.
