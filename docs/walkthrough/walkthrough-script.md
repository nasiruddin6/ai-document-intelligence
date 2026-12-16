# Walkthrough script (5–8 minutes)

Local demo only. There is no public URL. Open the dashboard at `http://localhost:3000` (not `127.0.0.1:3000`). API docs: `http://127.0.0.1:8000/docs`.

Say only what the screen shows. Features that are not configured are listed at the end. Do not open `.env`.

## 1. Introduction (30s)

This system takes financial files, extracts their text, and keeps a job history. The business problem is a pile of PDFs, scans, and spreadsheets that nobody wants to retype. The desk shows what was stored and what the worker finished.

## 2. Architecture (40s)

Show `docs/architecture/system-architecture.md`.

Browser talks to Next.js. Next.js calls FastAPI. FastAPI writes PostgreSQL and the `storage/` files, then puts a job id on Redis. Celery does OCR, spreadsheets, and, when configured, the LLM call. PostgreSQL is the status ledger. Redis is only the queue.

Stack: Python 3.12, FastAPI, Celery, Redis, PostgreSQL 16 with pgvector, Next.js, Tesseract.

## 3. Upload (40s)

Upload page. Add one text PDF, one PNG, one `.xlsx`, and one `.csv`.

The upload API stores files and returns. It does not start the worker. Status stays `uploaded` until something calls `POST /api/v1/documents/{id}/process`. The dashboard has no Process button for `uploaded` rows. For the recording, either process from `/docs`, or show files that are already `extracted` (`demo-invoice.pdf`, `demo-lines.xlsx`, `demo-lines.csv`, `banner-fixed-2.png`).

## 4. PDF text (30s)

Open `demo-invoice.pdf` or `ai invoice test.pdf`. Both reached `extracted` with method `native_text`. `demo-invoice.pdf` contains the sentence `DEMO INVOICE INV-DEMO-1 Acme Supplies total 115.00`. `ai invoice test.pdf` contains the CPABooks header. Do not claim invoice fields were extracted from either file.

## 5. Image OCR (30s)

Open `banner-fixed-2.png`. Live result after the deskew fix: text `INVOICE INV-IMG-1 Acme Supplies`, confidence 93.25, status `extracted`.

Do not open `demo-scan.png`. That file is the earlier bad read (`Voice NMG. Tacme Supplies`, 25.73%, `review_required`).

## 6. Excel and CSV (30s)

Open `demo-lines.xlsx`. Sheet `Lines` has `Bolts | 2 | 20`.

Open `demo-lines.csv`. Sheet text has `Washers | 4 | 8`.

Committed file `sample_data/upload-tests/valid/invoice-lines.csv` can be used for a fresh upload. There is no committed `.xlsx` invoice with real rows. `sample_data/spreadsheets/invalid-workbook.xlsx` is an invalid file, not a demo invoice.

## 7. AI invoice extraction — do not demonstrate

`INVOICE_EXTRACTION_ENABLED` is false. `LLM_PROVIDER`, `LLM_BASE_URL`, `LLM_MODEL`, and `LLM_API_KEY` are empty. The invoice list for `ai invoice test.pdf` is empty. Say: extraction is implemented and off. Do not invent supplier, number, date, tax, total, currency, or line items.

Setup, when a key exists, is in `docs/ai/ai-prompts.md`. Restart the API and the Celery worker after editing `backend/.env`, then process the document again.

## 8. Financial validation — do not demonstrate

Validation runs after an invoice row exists. There is no live invoice, so the UI cannot show a validation error. Pytest covers the rules. That is not this screen.

## 9. PDF-to-PDF and PDF-to-Excel — do not demonstrate

The comparison API exists. Live pairs were not run. Automated scores (7/7) were on labeled in-memory records, not on two uploaded files. Skip the Verification page, or say it is not part of this recording.

## 10. Celery and Redis (30s)

Point at the worker terminal: queues `documents,ocr,extraction,validation,verification,maintenance`, and the word `ready`. Redis answered `PONG` on this machine. A finished job is the status change from `queued` to `extracted` on the files above.

## 11. Keyword search (20s)

Search `INV-DEMO-1`, mode keyword. The live check returned 1 hit for `demo-invoice.pdf`.

## 12. Semantic search — do not demonstrate

`EMBEDDING_PROVIDER`, `EMBEDDING_BASE_URL`, `EMBEDDING_MODEL`, and `EMBEDDING_API_KEY` are empty. `GET /api/v1/search/semantic` returns 503 `embedding_not_configured`. Do not call that a search result. Dimensions must stay 1024.

## 13. Manual correction — do not demonstrate

The review form patches an invoice. No invoice row exists, so there is nothing to correct.

## 14. Failed job (30s)

Processing page. Reprocess `empty.pdf`. It queues and finishes `failed` again, because the file has no text. That is the reprocess path, not a successful extract.

## 15. API and tests (40s)

Show `http://127.0.0.1:8000/docs` and `GET /health`.

Recorded tests, not estimates:

- OCR image-ops and processor: 86 passed.
- Full pytest: 883 passed, 2 failed. Those two assumed a bitmap caption was blank. They were updated and then passed (2 passed). The full suite was not repeated after that.
- Validation, comparison, and fake-provider extraction tests: 156 passed. The fake provider is not a live LLM call.
- Evaluation script: 8/8 synthetic documents. Live `llm_invoice_accuracy` is null.

## Close

Working on this machine: upload, native PDF text, the fixed PNG OCR, Excel, CSV, keyword search, Celery, Redis, PostgreSQL, failed-job reprocess, and the OpenAPI page.

Not in this recording: live LLM fields, validation findings, PDF-to-PDF, PDF-to-Excel, semantic search, manual correction, and Docker. Docker is not installed here, and the host database was not replaced.
