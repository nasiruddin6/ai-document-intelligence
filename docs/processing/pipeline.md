# Unified Document Processing Pipeline

All supported formats go through one entry point. The pipeline does not call an LLM; invoice extraction comes later.

Code: `backend/app/services/pipeline/`

| File | Contents |
|---|---|
| `base.py` | `DocumentProcessor` (the common interface), `ProcessorResult`, retry policy |
| `processors.py` | One processor per format family, and `processor_for(file_type)` (routing) |
| `pipeline.py` | `DocumentPipeline`: enqueue, claim, route, finish, retry; `run_pipeline_job` |
| `content.py` | `load_content()`: normalised text per page / sheet, with its source |

File type detection from content is `detect_file_type()` in `app/services/ingestion/file_validation.py`.

## Flow

```mermaid
flowchart LR
    U[uploaded] -->|enqueue| Q[queued]
    U -->|process| P[processing]
    Q -->|claim| P
    P -->|text looks fine| E[extracted]
    P -->|text stored, needs a check| R[review_required]
    P -->|error| F[failed]
    F -->|retryable and attempts left| P
    E -.->|later LLM stages| C[completed]
    R -.->|later LLM stages| C
```

For each document, `DocumentPipeline.process(id)` runs these steps:

1. **Claim.** One conditional `UPDATE … RETURNING` sets `processing`, adds 1 to `processing_attempts` and records `processing_started_at`. Only one worker can win this update, so a document is never processed twice at the same time. If the claim fails, the outcome is `skipped` with a reason.
2. **Detect.** The stored bytes are checked by magic number (`%PDF-`, PNG, JPEG, TIFF, ZIP with `xl/workbook.xml`, OLE2, text). The result must match the document's recorded `file_type`. Otherwise the outcome is `file_type_mismatch`. The original file name is never used.
3. **Route.** `processor_for(file_type)` picks the processor:

   | Processor | File types | Steps (services that store the results) |
   |---|---|---|
   | `pdf` | PDF | Native text (`PdfExtractionService`), then OCR of the pages marked `needs_ocr` (`OcrExtractionService`) |
   | `image` | JPG, PNG, TIFF | OCR of every page or frame |
   | `spreadsheet` | XLSX, XLS, CSV | Rows and one text per sheet (`SpreadsheetExtractionService`) |

4. **Finish.** The pipeline sets the final status, `last_error_code` and `last_error_retryable`. It writes `file_metadata["pipeline"]` and closes the `pipeline` history row.

`completed` is not set here. It is reserved for when the later stages (invoice extraction, validation) finish.

## Statuses

| Status | Meaning |
|---|---|
| `uploaded` | Stored and validated; not processed yet |
| `queued` | Waiting for a worker (`enqueue`, `POST /documents/process`) |
| `processing` | Claimed by a worker |
| `extracted` | Text (and rows) stored; no problems found |
| `review_required` | Text stored, but a person should check it. The reasons are in `file_metadata.pipeline.review_reasons` |
| `failed` | Nothing usable could be extracted. The reason is in `last_error_code` and the history |
| `completed` | Set later by the invoice / validation stages |

### When review is required

| Format | Reasons |
|---|---|
| PDF | Pages that could not be read. OCR failed on scanned pages while other pages have digital text. Scanned pages that OCR could not read. Low OCR confidence |
| Image | Some pages or frames could not be read. Low OCR confidence (below `OCR_LOW_CONFIDENCE`) |
| Spreadsheet | Cells with error values (`#DIV/0!`). Values that do not fit their column's type. Mixed currencies. Ambiguous dates. Ragged CSV rows. A non-UTF-8 CSV. The fixed "legacy .xls" note is information, not a reason |

Spreadsheets are not assumed to be invoices. The reasons only concern data quality.

### When it fails

* The format engine reports an error: `corrupted_pdf`, `password_protected`, `corrupted_image`, `malformed_spreadsheet`, `no_data`, …
* No page has any text (`no_text_found`).
* The content does not match the type (`file_type_mismatch`).
* The stored file is missing (`file_missing`).
* A processor raised an exception (`internal_error`), the database had an error (`database_error`), or the storage did (`storage_error`).

A failure is never an empty success.

## Retries

| Retryable (temporary) | Not retryable (the same file fails the same way every time) |
|---|---|
| `ocr_unavailable`, `ocr_timeout`, `storage_error`, `database_error`, `internal_error` | Everything else, e.g. `corrupted_pdf`, `password_protected`, `no_text_found`, `no_data`, `malformed_spreadsheet`, `file_type_mismatch`, `file_missing` |

A failed document with a retryable code can be claimed again until `processing_attempts` reaches `PIPELINE_MAX_ATTEMPTS` (default 3). `last_error_retryable` is `true` while another attempt will be made, and the outcome reports it as `will_retry`.

To run a document again on purpose, call `enqueue(ids, reprocess=True)`, use the API with `"reprocess": true`, or run the CLI with `--reprocess`. This works for finished documents and for documents that failed for good, and it resets the attempt counter. A re-run replaces earlier results, so no rows are duplicated.

A worker that crashes leaves its document in `processing`. After `PIPELINE_STALE_AFTER_SECONDS` (default 3600), another worker may claim it. A document left in `processing` by the per-format CLIs has no start time and can be claimed right away.

## Processing history

Each attempt adds a `pipeline` row. A successful attempt is `succeeded`; if it needs review, `error_message` starts with `review_required: …`. A failed attempt is `failed`, with `"<code>: <message>"` as the message. The services add their own rows for their steps (`text_extraction`, `ocr`). Example for a scanned PDF:

| operation | status |
|---|---|
| upload | succeeded |
| pipeline | succeeded |
| text_extraction | succeeded |
| ocr | succeeded |

## Normalised content

`load_content(session, id, include_rows=False)` returns content in the same shape for every format:

* **`segments`:** one per page (PDF, image) or sheet, in order. Each has:
  * `source`: `{"page": 2}`, or `{"sheet_index": 1, "sheet_name": "Staff"}`;
  * `method`: `native_text`, `ocr` or `spreadsheet`;
  * `page_kind`, `text`, and `ocr_confidence`.

  When a PDF page has both a native row and an OCR row, the one with text wins, native first.
* **`rows`** (spreadsheets): `sheet_index`, `sheet_name`, the original `row_number`, and `cells`.
* **`text`:** all segments joined under `--- Page N ---` or `--- Sheet N: name ---` headings.

The text is normalised when it is read; the stored text is not changed. Normalisation applies Unicode NFC, turns line endings into `\n`, removes control characters and trailing spaces, and keeps at most one blank line in a row.

## Running it

**API** (the pipeline runs in a Celery worker after the `202` response; it never runs inside the upload request):

```bash
curl -X POST localhost:8000/api/v1/documents/process \
  -H 'content-type: application/json' \
  -d '{"document_ids": ["<id1>", "<id2>"]}'
curl localhost:8000/api/v1/documents/<id1>            # processing_status, file_metadata.pipeline
curl "localhost:8000/api/v1/documents/<id1>/content?include_rows=true&row_limit=20"
```

**CLI:**

```bash
cd backend
python -m app.cli.process <id> [<id> ...]
python -m app.cli.process --pending          # every claimable document (max 100)
python -m app.cli.process <id> --reprocess
```

The CLI prints one JSON outcome per line. Exit codes: 0 = all extracted or review_required, 1 = at least one failed, 2 = nothing processed or bad arguments.

The API now creates durable PostgreSQL jobs and publishes their IDs to Redis/Celery after the response. Workers reuse DocumentPipeline; see [background jobs](background-jobs.md) for worker, retry and recovery setup.

## Settings

| Variable | Default | Meaning |
|---|---|---|
| `PIPELINE_MAX_ATTEMPTS` | 3 | Attempts allowed for retryable failures |
| `PIPELINE_STALE_AFTER_SECONDS` | 3600 | After this, a document stuck in `processing` may be claimed again |

## Tests

| File | Covers |
|---|---|
| `tests/integration/test_pipeline.py` | All 9 sample formats through one interface (PDF digital, scanned, mixed; PNG, JPG, TIFF; XLSX, XLS, CSV). Also: multi-page sources, multiple documents, review reasons, failures, retry and exhausted retries, no double processing (4 concurrent workers), stale claims, reprocessing, enqueue, and real Tesseract |
| `tests/integration/test_pipeline_api.py` | Upload → `POST /process` → status → `GET /content`; refusals and reprocessing |
| `tests/integration/test_process_cli.py` | The CLI |
| `tests/test_pipeline_units.py` | Content detection, text normalisation, retry policy |
