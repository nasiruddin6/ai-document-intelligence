# Documents API

Base path: `/api/v1`. Interactive docs: `http://localhost:8000/docs`.

## `POST /documents/upload`

Upload one or more files as `multipart/form-data`. Repeat the `files` field once per file.

```bash
curl -F files=@invoice.pdf -F files=@scan.png http://localhost:8000/api/v1/documents/upload
```

**Accepted types:** `.pdf`, `.jpg` / `.jpeg`, `.png`, `.tif` / `.tiff`, `.xlsx`, `.xls`, `.csv`.
`.jpeg` is stored as `jpg` and `.tif` as `tiff`.

**Limits** (set in `backend/.env`):

| Setting | Default | Response when exceeded |
|---|---|---|
| `MAX_UPLOAD_SIZE_MB` | 25 per file | That file is rejected with `file_too_large` |
| `MAX_FILES_PER_UPLOAD` | 10 per request | `400 too_many_files` |
| Whole request body | files × size + 1 MB | `413 request_too_large`, applied while the body streams in |
| `MAX_XLSX_UNCOMPRESSED_MB` | 200 | That file is rejected with `file_too_large` (zip-bomb guard) |

### What each file goes through

1. **Name:** directory parts and control characters are removed (`../../x.pdf` becomes `x.pdf`). The name is kept for display only and never used as a path.
2. **Extension:** must be on the allowed list.
3. **Declared Content-Type:** must match the extension. A generic type (`application/octet-stream`) is accepted, and then the bytes decide.
4. **Size + SHA-256:** the file is streamed to a temp file and hashed. Reading stops at the size limit.
5. **Magic bytes and structure:** PDF header and `%%EOF` marker; the image header is verified without decoding pixels; the XLSX ZIP directory is checked, and macros or zip bombs are rejected; the XLS OLE2 header; CSV must be text.
6. **Duplicate check:** identical bytes already stored → `duplicate`, and the existing document id is returned. Nothing new is stored.
7. **Store:** the file is saved as `storage/documents/<2 hex>/<uuid>.<ext>` with mode `0640` (not executable). A `documents` row is created with status `uploaded`, plus a `processing_history` row for the upload.

No parsing, OCR, or execution happens during the request. Processing runs later as background jobs.

### Response

```json
{
  "summary": {"received": 3, "created": 1, "duplicates": 1, "rejected": 1},
  "results": [
    {"index": 0, "filename": "invoice.pdf", "status": "created",
     "document_id": "…", "file_type": "pdf", "file_size": 865, "file_hash": "…"},
    {"index": 1, "filename": "copy.pdf", "status": "duplicate", "document_id": "…"},
    {"index": 2, "filename": "virus.exe", "status": "rejected",
     "error": {"code": "unsupported_file_type", "message": "…"}}
  ]
}
```

| HTTP status | Meaning |
|---|---|
| `201` | Every file accepted, at least one new |
| `200` | Every file was a duplicate |
| `207` | Mixed: some accepted, some rejected (partial success) |
| `422` | Every file rejected (or the `files` field is missing) |
| `400` | Too many files |
| `413` | Request body too large |
| `503` | Database unavailable. The whole request is rolled back and stored bytes are removed. |

**Per-file error codes:** `unsupported_file_type`, `mime_type_mismatch`, `signature_mismatch`, `corrupted_file`, `macro_not_allowed`, `file_too_large`, `empty_file`.

## `GET /documents`

Paginated list, newest first by default.

| Query parameter | Example | Notes |
|---|---|---|
| `page` | `1` | 1-based |
| `page_size` | `20` | 1–100 |
| `status` | `uploaded` | `uploaded`, `queued`, `processing`, `extracted`, `review_required`, `completed`, `failed` |
| `file_type` | `pdf` | `pdf`, `jpg`, `png`, `tiff`, `xlsx`, `xls`, `csv` |
| `q` | `invoice` | Case-insensitive search in the original filename. `%` and `_` are literal. |
| `uploaded_from` / `uploaded_to` | `2026-12-01T00:00:00Z` | `from` is inclusive, `to` is exclusive |
| `sort` | `-uploaded_at` | `-uploaded_at`, `uploaded_at`, `original_filename`, `-original_filename`, `file_size`, `-file_size` |

```json
{"items": [{"id": "…", "original_filename": "invoice.pdf", "file_type": "pdf", "…": "…"}],
 "total": 42, "page": 1, "page_size": 20, "pages": 3}
```

## `GET /documents/{document_id}`

One document plus its processing history. After processing, `page_count` (pages, frames or sheets) and `file_metadata` are filled; before that they are `null`. `file_metadata.pipeline` holds the outcome, the steps and any `review_reasons` (see [the pipeline](../processing/pipeline.md)). List and detail also return `processing_attempts`, `last_error_code` and `last_error_retryable`. Returns `404 not_found` for an unknown id and `422` for an id that isn't a UUID.

The internal `stored_filename` is never returned by any endpoint.

## `POST /documents/process`

Queue documents for the [unified pipeline](../processing/pipeline.md). The response comes back at once with `202`, and processing runs in Celery workers using durable PostgreSQL job records. Every format is accepted.

```json
{"document_ids": ["<uuid>", "<uuid>"], "reprocess": false}
```

1–100 ids. `reprocess: true` also re-queues documents that already finished (`extracted`, `review_required`) or failed for good, and resets their attempt counter.

```json
{"queued": 1,
 "results": [
   {"document_id": "…", "queued": true,  "status": "queued", "reason": null},
   {"document_id": "…", "queued": false, "status": "extracted", "reason": "already_processed"}]}
```

| `reason` | Meaning |
|---|---|
| `not_found` | Unknown id |
| `already_processing` | A worker is processing it right now |
| `already_processed` | Finished (`extracted`, `review_required`, `completed`). Use `reprocess` to run it again |
| `retries_exhausted` | Failed with a temporary error `PIPELINE_MAX_ATTEMPTS` times |
| `not_retryable` | Failed with a permanent error (corrupted, password-protected, …) |

Then poll `GET /documents/{id}` until `processing_status` is `extracted`, `review_required` or `failed`.

## `GET /documents/{document_id}/content`

The extracted content in one normalised shape for every format: one segment per page or sheet, each with its source.

| Query parameter | Default | Notes |
|---|---|---|
| `include_rows` | `false` | Also return spreadsheet rows (structured data) |
| `row_limit` | `1000` | 1–10 000 rows |

```json
{"document_id": "…", "file_type": "csv", "status": "extracted", "page_count": 1,
 "segments": [{"source": {"sheet_index": 1, "sheet_name": "expenses"}, "method": "spreadsheet",
               "page_kind": "text", "text": "Sheet: expenses\n…", "ocr_confidence": null}],
 "text": "--- Sheet 1: expenses ---\n…",
 "rows": [{"sheet_index": 1, "sheet_name": "expenses", "row_number": 2,
           "cells": {"date": "2026-11-01", "amount": 45.5}}],
 "rows_total": 3}
```

For a PDF or image, the source is `{"page": N}` and `method` is `native_text` or `ocr`. Returns `404` for an unknown id.


## Durable background job endpoints

POST `/api/v1/documents/{document_id}/process`, GET
`/api/v1/documents/{document_id}/status`, and POST
`/api/v1/documents/{document_id}/reprocess` provide per-document queued processing,
progress and explicit reprocessing. See [background jobs](../processing/background-jobs.md)
for schemas, stage selection, verification jobs, failures and recovery.
