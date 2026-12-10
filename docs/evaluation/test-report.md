# Test report

Recorded from local runs on 11 December 2026. Counts are the pytest and Vitest output, not estimates.

## Backend

Command: `python -m pytest -q --tb=no` from `backend/`.

First full run: **876 passed, 4 failed**, 130.74s.

Failed tests:

| Test | Cause |
|---|---|
| `test_downgrade_to_base_and_back` | Downgrade ran `DROP EXTENSION vector`. The app user is not the extension owner. |
| `test_every_revision_upgrades_and_downgrades` | Same `DROP EXTENSION` error. |
| `test_models_and_migrations_are_in_sync` | Unique constraint name on `document_chunks` differed from the migration. |
| `test_all_expected_tables_are_registered` | `document_chunks` was missing from the expected table set. |

Those four causes were corrected (downgrade no longer drops the extension, the model constraint name matches the migration, and the table set includes `document_chunks`).

Re-run of `tests/integration/test_migrations.py` and `test_all_expected_tables_are_registered`: **7 passed**.

The full suite was not started a second time after that fix. The only failures in the full run were the four above.

## Frontend

Command: `npm test` in `frontend/` (Vitest + Testing Library).

**5 passed** in `src/components/ui.test.tsx`: status badge, empty state, error state, FastAPI error parsing, unsupported upload type.

## What the suites cover

Existing tests exercise PDF text, scanned-page routing, image OCR, spreadsheets, multi-page and multi-sheet files, corrupted files, mocked LLM extraction, missing fields, financial validation, upload deduplication, PDF-to-PDF and PDF-to-Excel comparison, background jobs, failed-job reprocessing, keyword search, and semantic search with a local embedder.

Manual correction is `PATCH /api/v1/documents/{id}/invoices/{invoice_id}`. This run did not add a new HTTP test for that route.

## Phase 15 follow-up

OCR quality and comparison scoring were re-run after the image-OCR fix.

- `tests/test_ocr_processor.py`, `tests/test_ocr_image_ops.py`, `tests/test_comparison.py`: **129 passed**.
- Evaluation script: 8/8 document cases passed, including image OCR. PDF-to-PDF and PDF-to-Excel each scored 7/7 labeled field decisions, with 0 false positives and 0 false negatives. See `evaluation-report.md`.

## Known limitations

- Live LLM extraction accuracy was not measured.
- Semantic search tests use a fake embedder, not a paid embedding API.
- Comparison accuracy is on labeled in-memory records, not on files that were OCR'd and then compared.
