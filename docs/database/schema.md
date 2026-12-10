# Database Schema

> **Status:** Implemented. Models are in `backend/app/models/`. Migration `ee91c3292a05` creates the tables and builds on the baseline `482723fcc0a1` (`pg_trgm`). Migration `398b71fb0dd7` adds the PDF-extraction fields (`documents.page_count`, `documents.file_metadata`, `extracted_texts.page_kind`). Migration `02d92312381a` adds the `spreadsheet_rows` table (structured spreadsheet data). Migration `7dfcf9efb0f2` adds the pipeline statuses (`extracted`, `review_required`), the `pipeline` history operation and the attempt / last-error columns on `documents`.
> Also stored: `comparisons`, `background_jobs`, and `document_chunks` (`vector(1024)`, HNSW). Search setup is in [search](../processing/search.md). Comparison snapshots are in [cross-document verification](../processing/cross-document-verification.md).

**Engine:** PostgreSQL 16 · **ORM:** SQLAlchemy 2.x (typed `Mapped[...]` models) · **Migrations:** Alembic

## 1. Entity-Relationship Diagram

```mermaid
erDiagram
    documents ||--o{ extracted_texts    : "has pages"
    documents ||--o{ invoices           : "contains"
    documents ||--o{ processing_history : "logs steps"
    documents ||--o{ spreadsheet_rows   : "has data rows"
    invoices  ||--o{ invoice_line_items : "has lines"
    invoices  ||--o{ validation_errors  : "has problems"
    invoice_line_items |o--o{ validation_errors : "line-level problems"
    documents ||--o{ document_chunks    : "search vectors"
    documents ||--o{ background_jobs    : "durable tasks"
    documents ||--o{ comparisons        : "source or compared"

    documents {
        uuid id PK
        varchar original_filename
        varchar stored_filename UK
        varchar file_type "pdf|jpg|png|tiff|xlsx|xls|csv"
        varchar mime_type
        bigint file_size "> 0"
        char64 file_hash UK "sha-256 hex"
        varchar processing_status "uploaded|queued|processing|extracted|review_required|completed|failed"
        int page_count ">= 0, nullable"
        jsonb file_metadata "nullable"
        timestamptz uploaded_at
        timestamptz processed_at "nullable"
        int processing_attempts ">= 0"
        timestamptz processing_started_at "nullable"
        varchar last_error_code "nullable"
        bool last_error_retryable "nullable"
        timestamptz updated_at
    }
    extracted_texts {
        uuid id PK
        uuid document_id FK
        int page_number ">= 1"
        text extracted_content
        varchar extraction_method "native_text|ocr|spreadsheet"
        varchar page_kind "text|empty|needs_ocr|failed"
        numeric ocr_confidence "0-100, nullable"
        tsvector search_vector "generated"
        timestamptz created_at
    }
    invoices {
        uuid id PK
        uuid document_id FK
        varchar invoice_number
        date invoice_date
        varchar supplier_name
        varchar customer_name
        numeric subtotal "18,2"
        numeric tax "18,2"
        numeric total "18,2"
        char3 currency "ISO 4217"
        numeric confidence_score "0-1"
        boolean review_required
        jsonb raw_extraction
        timestamptz created_at
        timestamptz updated_at
    }
    invoice_line_items {
        uuid id PK
        uuid invoice_id FK
        int line_number ">= 1"
        text description
        numeric quantity "18,4"
        numeric unit_price "18,4"
        numeric tax "18,2"
        numeric line_total "18,2"
        timestamptz created_at
        timestamptz updated_at
    }
    validation_errors {
        uuid id PK
        uuid invoice_id FK
        uuid line_item_id FK "nullable"
        varchar field_name
        varchar error_type
        text message
        varchar severity "info|warning|error"
        numeric expected_value
        numeric actual_value
        boolean resolved
        timestamptz resolved_at
        timestamptz created_at
        timestamptz updated_at
    }
    processing_history {
        uuid id PK
        uuid document_id FK
        varchar operation "upload|pipeline|text_extraction|ocr|invoice_extraction|validation|embedding|comparison"
        varchar status "started|succeeded|failed"
        timestamptz started_at
        timestamptz completed_at
        text error_message
        varchar celery_task_id
    }
    spreadsheet_rows {
        uuid id PK
        uuid document_id FK
        int sheet_index ">= 1"
        varchar sheet_name
        int row_number ">= 1, row in the original sheet"
        jsonb cells "column_key -> normalised value"
        timestamptz created_at
    }
```

## 2. Relationships

`documents` is the **aggregate root**. Every other row exists because of a document, and none of them makes sense without it.

| Parent → child | Cardinality | Why |
|---|---|---|
| `documents` → `extracted_texts` | 1 : N | One row per page and extraction method. A scanned page can have both a `native_text` row (often empty) and an `ocr` row, so uniqueness is on `(document_id, page_number, extraction_method)`. For spreadsheets, `page_number` is the 1-based sheet index. |
| `documents` → `invoices` | 1 : N | A PDF usually holds one invoice, but a spreadsheet can hold many. `(document_id, invoice_number)` is unique, so the same invoice can't be stored twice for one document. A missing (`NULL`) number is allowed more than once. |
| `documents` → `spreadsheet_rows` | 1 : N | One row per data row of each sheet (XLSX/XLS/CSV). Column keys, types and order are described in `documents.file_metadata.spreadsheet.sheets[].columns`. JSONB does not keep key order, so use that list for column order. |
| `documents` → `processing_history` | 1 : N | Append-only audit trail. Each attempt at each pipeline step is a new row, so retries stay visible. |
| `invoices` → `invoice_line_items` | 1 : N | Ordered by `line_number`, which is unique per invoice. |
| `invoices` → `validation_errors` | 1 : N | Every problem belongs to an invoice. |
| `invoice_line_items` → `validation_errors` | 0..1 : N | Optional. `line_item_id` is set only for line-level problems, such as `quantity × unit_price ≠ line_total`. |

### ORM navigation

```python
document.extracted_texts       # ordered by page_number, extraction_method
document.invoices
document.processing_history    # ordered by started_at
invoice.document
invoice.line_items             # ordered by line_number
invoice.validation_errors      # ordered by created_at
line_item.invoice
line_item.validation_errors
error.invoice / error.line_item
```

## 3. Cascade Behaviour

Deletes cascade at **two levels**, and both levels agree:

1. **Database:** every foreign key is `ON DELETE CASCADE`. A plain `DELETE FROM documents WHERE id = …` (from SQL, a script, or a future service) can't leave orphan rows.
2. **ORM:** parent relationships use `cascade="all, delete-orphan"` with `passive_deletes=True`. The ORM leaves the deleting to PostgreSQL instead of loading every child first. Removing a child from its parent's collection deletes it (for example, `invoice.line_items.remove(item)`).

| Action | Effect |
|---|---|
| Delete a document | Its pages, spreadsheet rows, invoices, line items, validation errors, and history are all deleted |
| Delete an invoice | Its line items and validation errors are deleted. The document, pages, and history stay. |
| Delete a line item | Its line-level validation errors are deleted. The invoice and its invoice-level errors stay. |

**Why cascade rather than `RESTRICT` or `SET NULL`:** derived data has no meaning without its source document. A user who deletes a document expects every copy of its content to disappear, including extracted text and amounts. `SET NULL` would leave anonymous rows with no context.

**A bug the tests caught:** `InvoiceLineItem.validation_errors` uses `cascade="all, delete"` and not `delete-orphan`, because an error already belongs to its invoice. Without any delete cascade, the ORM sets `line_item_id = NULL` on loaded errors when their line is deleted. That silently turns a line-level error into an invoice-level one. The schema test `test_orm_never_nulls_out_a_cascading_foreign_key` now fails for *any* model that repeats this mistake.

## 4. Type Choices

| Data | PostgreSQL type | Python type | Notes |
|---|---|---|---|
| Primary keys | `UUID` | `uuid.UUID` | Generated in Python (`uuid4`), with `gen_random_uuid()` as the server-side default for raw SQL inserts. IDs can't be guessed or enumerated. |
| Money (`subtotal`, `tax`, `total`, `line_total`) | `NUMERIC(18,2)` | `Decimal` | Exact. Up to 9,999,999,999,999,999.99. Inputs with more decimals are rounded **half up** by PostgreSQL (10.005 → 10.01), so validators should quantize explicitly. |
| `quantity`, `unit_price` | `NUMERIC(18,4)` | `Decimal` | Fractional units and prices (0.3333 kg at 12.3456). |
| `confidence_score` | `NUMERIC(5,4)` | `Decimal` | 0–1, enforced by a `CHECK` constraint. |
| `ocr_confidence` | `NUMERIC(5,2)` | `Decimal` | 0–100, Tesseract's scale. |
| Enumerations | `VARCHAR` + `CHECK` | `StrEnum` | Adding a value means replacing a `CHECK` constraint, not `ALTER TYPE`. The lower-case *values* are stored. |
| `file_hash` | `CHAR(64)` | `str` | Lower-case hex SHA-256, checked by a regex. |
| `currency` | `CHAR(3)` | `str` | `^[A-Z]{3}$` |
| Timestamps | `TIMESTAMPTZ` | aware `datetime` | Defaults to `now()`. |
| `raw_extraction` | `JSONB` | `dict` | The LLM's raw output, kept for audit and re-processing. |
| `search_vector` | `TSVECTOR` (generated, stored) | — | Kept in sync automatically from `extracted_content`. |

No column anywhere is a float. A schema test enforces this.

### Timestamps

- `created_at` / `updated_at` are on the mutable tables: `invoices`, `invoice_line_items`, `validation_errors`. `documents` uses `uploaded_at` as its creation time, plus `updated_at`.
- `extracted_texts` is append-only and only has `created_at`. `processing_history` uses `started_at` / `completed_at`.
- `updated_at` is refreshed by the ORM on every update. `now()` is the **transaction start time**, so set `completed_at` / `processed_at` with `func.now()`. That way all timestamps come from the database clock.

## 5. Integrity Rules (CHECK / UNIQUE)

| Table | Rule |
|---|---|
| `documents` | `file_hash` unique (deduplication) and 64 lower-case hex characters. `stored_filename` unique. `file_size > 0`. `page_count` is NULL or `>= 0`. `processing_attempts >= 0`. Valid `file_type` / `processing_status`. |
| `extracted_texts` | `page_number >= 1`. `ocr_confidence` between 0 and 100. Valid `page_kind`. Unique `(document_id, page_number, extraction_method)`. |
| `invoices` | `currency` matches `^[A-Z]{3}$`. `confidence_score` between 0 and 1. Unique `(document_id, invoice_number)`. |
| `invoice_line_items` | `line_number >= 1`. Unique `(invoice_id, line_number)`. |
| `validation_errors` | `resolved = (resolved_at IS NOT NULL)`: the flag and the timestamp can't disagree. |
| `spreadsheet_rows` | `sheet_index >= 1`, `row_number >= 1`. Unique `(document_id, sheet_index, row_number)`. |
| `processing_history` | `status = 'started'` exactly when `completed_at IS NULL`. `status = 'failed'` requires `error_message`. |

Extracted invoice fields are **nullable on purpose**. When extraction misses a field, the row is still stored and the validators record the gap in `validation_errors`, instead of the insert failing.

## 6. Indexes

PostgreSQL does not index foreign-key columns automatically. Every foreign key here is covered by an index or unique constraint that starts with it, and a schema test enforces this.

| Index | Purpose |
|---|---|
| `uq_documents_file_hash` | Deduplicate uploads |
| `ix_documents_processing_status_uploaded_at` | Dashboard: filter by status, newest first |
| `ix_documents_uploaded_at` | Dashboard: all documents, newest first |
| `uq_extracted_texts_document_id_page_number_extraction_method` | Page lookup; also covers the `document_id` foreign key |
| `ix_extracted_texts_needs_ocr` (partial: `WHERE page_kind = 'needs_ocr'`) | OCR work queue: scanned pages waiting for the OCR stage |
| `ix_extracted_texts_search_vector` (GIN) | Keyword (full-text) search with stemming: "invoice" matches "invoices" |
| `uq_invoices_document_id_invoice_number` | Duplicate guard; also covers the `document_id` foreign key |
| `ix_invoices_invoice_number`, `ix_invoices_invoice_date` | Exact lookup and date-range filters |
| `ix_invoices_supplier_name_trgm` (GIN, `pg_trgm`) | Fuzzy supplier search: "ACME Supplies Limited" ≈ "Acme Supplies Ltd" |
| `ix_invoices_review_required` (partial: `WHERE review_required`) | Small "needs review" queue |
| `uq_invoice_line_items_invoice_id_line_number` | Ordering; covers the foreign key |
| `ix_validation_errors_invoice_id_resolved` | Open or closed problems per invoice |
| `ix_validation_errors_line_item_id` | Covers the foreign key; makes cascading deletes fast |
| `ix_validation_errors_open_by_severity` (partial: `WHERE NOT resolved`) | Review dashboard across all invoices |
| `ix_processing_history_document_id_started_at` | A document's timeline |
| `ix_processing_history_celery_task_id` | Find the history row for a Celery task |
| `uq_spreadsheet_rows_document_id_sheet_index_row_number` | Ordered rows per sheet; also covers the `document_id` foreign key |

## 7. Differences from the Original Field List

| Change | Reason |
|---|---|
| The `ValidationError` entity is the Python class **`InvoiceValidationError`** (table `validation_errors`) | Avoids shadowing `pydantic.ValidationError` in validator code that uses both |
| `Invoice` is 1 : N per document, not 1 : 1 | Spreadsheets can contain several invoices |
| Added `documents.mime_type` | Needed to serve downloads with the right `Content-Type` |
| Added `extracted_texts.ocr_confidence`, `search_vector` | OCR quality signal; keyword search |
| Added `invoices.raw_extraction` | Audit and re-processing (architecture decision D3) |
| Added `invoice_line_items.line_number` | Stable ordering and duplicate protection |
| Added `validation_errors.line_item_id`, `expected_value`, `actual_value`, `resolved_at` | Line-level errors; the dashboard can show "expected 115.00, got 114.00" |
| Added `processing_history.celery_task_id` | Links history rows to background jobs |

## 8. Working with Migrations

```bash
cd backend
alembic upgrade head                                   # apply
alembic downgrade -1                                   # undo the last revision (drops its tables and data)
alembic revision --autogenerate -m "describe change"   # after changing models; always review the file
alembic check                                          # CI guard: models and migrations in sync
```

The test suite checks automatically that:

- every revision upgrades, downgrades, and upgrades again (stairway test);
- there is exactly one head;
- the models match the migrations (`compare_metadata` is empty).

## Cross-document comparisons

`comparisons` stores source_document_id and compared_document_id foreign keys
(cascading on document deletion), verification_status, review_required, JSONB result
and effective rules snapshots, and created_at. Results include field differences
and original invoice or spreadsheet row references. See the
[cross-document verification contract](../processing/cross-document-verification.md).

## Durable background jobs

`background_jobs` stores document ID, task kind, queued/running/retry/succeeded/failed
state, unique active key and task ID, input/result JSON, attempt limits, dispatch,
retry and completion timestamps, and errors. Processing history includes the
`background_job` operation and Celery task IDs. See [background jobs](../processing/background-jobs.md).
