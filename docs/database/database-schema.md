# Database Schema (Proposed)

> **Status:** Original design proposal (v0.1). **The implemented schema is documented in [schema.md](schema.md)**; where the two differ, schema.md is authoritative. This file still describes the planned `comparisons`, `comparison_differences` and `document_chunks` (pgvector) tables, which will be added in later phases.

**Engine:** PostgreSQL 16 with the `pgvector` extension.
**Conventions:**
- Primary keys are `UUID` (generated in the application, `uuid4`).
- Every table has `created_at` / `updated_at` as `TIMESTAMPTZ` (UTC).
- Monetary values use `NUMERIC(18,2)`. Quantities, unit prices, and rates use `NUMERIC(18,4)`. **No floats for money.**
- Enumerations are PostgreSQL `ENUM` types (or `VARCHAR` with `CHECK` constraints, decided at implementation time).
- Foreign keys use `ON DELETE CASCADE` from derived data back to `documents`.

## 1. Entity-Relationship Diagram

```mermaid
erDiagram
    documents ||--o{ processing_jobs : "has"
    documents ||--o{ document_pages : "has"
    documents ||--o{ document_tables : "has"
    documents ||--o| extracted_invoices : "produces"
    documents ||--o{ document_chunks : "indexed as"
    extracted_invoices ||--o{ invoice_line_items : "contains"
    extracted_invoices ||--o{ validation_results : "checked by"
    documents ||--o{ comparisons : "source"
    documents ||--o{ comparisons : "target"
    comparisons ||--o{ comparison_differences : "has"

    documents {
        uuid id PK
        varchar original_filename
        varchar file_type "pdf|jpg|png|tiff|xlsx|xls|csv"
        varchar mime_type
        bigint file_size_bytes
        char64 sha256 UK
        varchar storage_path
        varchar status "uploaded|queued|processing|completed|failed"
        int page_count
        text error_message
        timestamptz created_at
        timestamptz updated_at
    }

    processing_jobs {
        uuid id PK
        uuid document_id FK
        varchar job_type "ingest|ocr|extract|validate|embed|compare"
        varchar celery_task_id
        varchar status "pending|running|succeeded|failed"
        int attempts
        timestamptz started_at
        timestamptz finished_at
        text error_message
    }

    document_pages {
        uuid id PK
        uuid document_id FK
        int page_number
        text text_content
        varchar text_source "native|ocr"
        numeric ocr_confidence
        tsvector search_vector "generated"
    }

    document_tables {
        uuid id PK
        uuid document_id FK
        varchar sheet_name
        int table_index
        jsonb columns
        jsonb rows
        int row_count
    }

    extracted_invoices {
        uuid id PK
        uuid document_id FK,UK
        varchar invoice_number
        date invoice_date
        date due_date
        varchar vendor_name
        varchar vendor_tax_id
        text vendor_address
        varchar customer_name
        text customer_address
        char3 currency
        numeric subtotal
        numeric discount_total
        numeric tax_total
        numeric shipping_total
        numeric grand_total
        numeric extraction_confidence
        varchar llm_model
        varchar prompt_version
        jsonb raw_llm_output
        varchar validation_status "passed|warnings|failed"
    }

    invoice_line_items {
        uuid id PK
        uuid invoice_id FK
        int line_number
        text description
        varchar sku
        numeric quantity
        varchar unit
        numeric unit_price
        numeric discount
        numeric tax_rate
        numeric line_total
    }

    validation_results {
        uuid id PK
        uuid invoice_id FK
        varchar rule_code
        varchar severity "info|warning|error"
        boolean passed
        numeric expected_value
        numeric actual_value
        numeric difference
        text message
        int line_item_ref
    }

    comparisons {
        uuid id PK
        uuid source_document_id FK
        uuid target_document_id FK
        varchar comparison_type "pdf_pdf|pdf_excel"
        varchar status "pending|running|completed|failed"
        numeric match_score
        jsonb summary
        timestamptz completed_at
    }

    comparison_differences {
        uuid id PK
        uuid comparison_id FK
        varchar field_path
        text source_value
        text target_value
        varchar difference_type "mismatch|missing_in_source|missing_in_target"
        varchar severity "info|warning|error"
    }

    document_chunks {
        uuid id PK
        uuid document_id FK
        int page_number
        int chunk_index
        text content
        int token_count
        vector embedding "vector(EMBEDDING_DIMENSIONS)"
        varchar embedding_model
        tsvector search_vector "generated"
    }
```

## 2. Table Descriptions

### `documents`
The root record for every uploaded file. `sha256` is unique, so re-uploading identical bytes can return the existing document instead of processing it again. `storage_path` is generated by the server and never comes from user input. `status` drives the UI's progress display.

### `processing_jobs`
An audit trail of each pipeline step and its Celery task. It supports retries (`attempts`), timing metrics, and debugging failed documents without relying on Redis result expiry.

### `document_pages`
Per-page text for PDFs and images. `text_source` records whether text came from the native PDF layer or from OCR. `ocr_confidence` is Tesseract's mean confidence (0–100). `search_vector` is a generated column used for keyword search:
```sql
search_vector tsvector GENERATED ALWAYS AS (to_tsvector('english', coalesce(text_content, ''))) STORED
```

### `document_tables`
Normalised tabular content from XLSX, XLS, and CSV files (one row per sheet or detected table). Stored as JSONB so the comparison engine can match spreadsheet rows against PDF line items.

### `extracted_invoices`
One structured invoice per document (`document_id` is unique). Header-level fields come from the LLM. The record also keeps `raw_llm_output`, `llm_model`, and `prompt_version` for reproducibility. `validation_status` is a summary of the related `validation_results` rows.

### `invoice_line_items`
The line items of an invoice, ordered by `line_number`.

### `validation_results`
One row per rule evaluation (see the rule codes in [architecture.md §7](../architecture/architecture.md#7-financial-validation-rules-initial-set)). The `expected_value`, `actual_value`, and `difference` columns let the dashboard explain *why* a check failed. `line_item_ref` is set for line-level rules.

### `comparisons` / `comparison_differences`
A comparison job between two documents. `summary` holds aggregate statistics (fields matched, line items matched, and so on). Each difference is a separate row addressed by a `field_path`, such as `grand_total` or `line_items[3].unit_price`.

### `document_chunks`
Text chunks used for semantic search. The `vector` dimension **must equal** `EMBEDDING_DIMENSIONS`. Changing the embedding model requires a migration and re-embedding all chunks.

## 3. Indexes

| Table | Index | Type | Purpose |
|-------|-------|------|---------|
| `documents` | `sha256` | UNIQUE B-tree | Deduplication |
| `documents` | `(status, created_at DESC)` | B-tree | Dashboard listing/filtering |
| `processing_jobs` | `document_id` | B-tree | Job lookup |
| `document_pages` | `(document_id, page_number)` | UNIQUE B-tree | Page ordering |
| `document_pages` | `search_vector` | GIN | Keyword search |
| `extracted_invoices` | `document_id` | UNIQUE B-tree | 1:1 with document |
| `extracted_invoices` | `invoice_number`, `vendor_name`, `invoice_date` | B-tree | Filtering / exact lookup |
| `invoice_line_items` | `(invoice_id, line_number)` | UNIQUE B-tree | Ordering |
| `validation_results` | `(invoice_id, passed)` | B-tree | Failed-check queries |
| `comparisons` | `source_document_id`, `target_document_id` | B-tree | Lookup |
| `document_chunks` | `search_vector` | GIN | Keyword search over chunks |
| `document_chunks` | `embedding vector_cosine_ops` | HNSW | Approximate nearest-neighbour search |

## 4. Extensions & Setup

```sql
CREATE EXTENSION IF NOT EXISTS vector;     -- pgvector
CREATE EXTENSION IF NOT EXISTS pg_trgm;    -- optional: fuzzy vendor/invoice-number matching
```

These statements will run in the first Alembic migration.

## 5. Example Queries (illustrative)

**Keyword search**
```sql
SELECT document_id, page_number,
       ts_rank(search_vector, websearch_to_tsquery('english', :q)) AS rank
FROM document_pages
WHERE search_vector @@ websearch_to_tsquery('english', :q)
ORDER BY rank DESC
LIMIT 20;
```

**Semantic search**
```sql
SELECT document_id, chunk_index, content,
       1 - (embedding <=> :query_embedding) AS similarity
FROM document_chunks
ORDER BY embedding <=> :query_embedding
LIMIT 20;
```

## 6. Open Points

- Final embedding dimension, which depends on the embedding model chosen.
- Whether to add `users` / `organizations` tables (authentication is out of scope for v0.1).
- Retention policy for `raw_llm_output` and for original files.
