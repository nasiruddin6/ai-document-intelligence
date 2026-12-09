# System Architecture

> **Status:** Initial design (v0.1). Components described here are **planned** and not yet implemented.

## 1. Goals

| Goal | Approach |
|------|----------|
| Ingest PDF, JPG, PNG, TIFF, XLSX, XLS, CSV | A single upload API, with a parser chosen by file type |
| Extract invoice data | Native PDF text (PyMuPDF) → OCR fallback (Tesseract) → LLM structured extraction |
| Validate financial calculations | Deterministic rule engine using `Decimal` arithmetic, not the LLM |
| Compare documents | PDF↔PDF and PDF↔Excel field-level and line-item comparison |
| Search | PostgreSQL full-text search (keyword) + pgvector (semantic) |
| Responsiveness | Long-running work runs asynchronously in Celery workers |

## 2. High-Level Component Diagram

```mermaid
flowchart LR
    subgraph Client
        U[User / Browser]
    end

    subgraph Frontend["Frontend (Next.js + TypeScript)"]
        UI[Dashboard UI<br/>upload · results · compare · search]
    end

    subgraph Backend["Backend (Python + FastAPI)"]
        API[REST API<br/>/api/v1]
        SVC[Service Layer]
        REPO[SQLAlchemy<br/>Repositories]
    end

    subgraph Workers["Async Processing (Celery)"]
        W1[Ingestion &<br/>Text Extraction]
        W2[LLM Invoice<br/>Extraction]
        W3[Financial<br/>Validation]
        W4[Embedding &<br/>Indexing]
        W5[Comparison]
    end

    subgraph Engines["Processing Engines"]
        PDF[PyMuPDF]
        OCR[Tesseract OCR]
        XLS[Pandas +<br/>OpenPyXL]
    end

    subgraph Data["Data Layer"]
        PG[(PostgreSQL<br/>+ pgvector)]
        FS[(File Storage<br/>local volume)]
        RQ[(Redis<br/>broker + results)]
    end

    LLM[[External LLM API]]
    EMB[[Embedding API]]

    U --> UI
    UI -- HTTPS / JSON --> API
    API --> SVC
    SVC --> REPO --> PG
    SVC -- store original --> FS
    SVC -- enqueue task --> RQ
    RQ --> W1 & W2 & W3 & W4 & W5
    W1 --> PDF & OCR & XLS
    W1 --> FS
    W2 --> LLM
    W4 --> EMB
    W1 & W2 & W3 & W4 & W5 --> PG
```

## 3. Document Processing Pipeline

```mermaid
sequenceDiagram
    autonumber
    participant UI as Next.js Dashboard
    participant API as FastAPI
    participant DB as PostgreSQL
    participant FS as File Storage
    participant Q as Redis / Celery
    participant W as Worker
    participant LLM as LLM API

    UI->>API: POST /documents (multipart file)
    API->>API: Validate extension, MIME type, size
    API->>FS: Save original file (content-addressed by SHA-256)
    API->>DB: INSERT document (status = queued)
    API->>Q: Enqueue process_document(document_id)
    API-->>UI: 202 Accepted { document_id, status }

    Q->>W: process_document
    W->>DB: status = processing
    alt PDF with text layer
        W->>W: PyMuPDF text extraction
    else Scanned PDF / image
        W->>W: Rasterise → Tesseract OCR
    else XLSX / XLS / CSV
        W->>W: Pandas → normalised tables
    end
    W->>DB: Save pages / tables
    W->>LLM: Structured extraction prompt (JSON schema)
    LLM-->>W: Invoice JSON
    W->>W: Validate against Pydantic schema
    W->>W: Run financial validation rules (Decimal)
    W->>DB: Save invoice, line items, validation results
    W->>W: Chunk text → embeddings
    W->>DB: Save chunks + vectors
    W->>DB: status = completed (or failed + error)

    UI->>API: GET /documents/{id} (poll)
    API-->>UI: Status + extracted data
```

## 4. Backend Layering

```
backend/app/
├── main.py             App factory: creates the FastAPI app and registers routers.
├── api/                HTTP layer: routing, status codes, dependency injection. No business logic.
│   ├── health.py       GET /health (liveness), GET /health/ready (readiness: DB check)
│   └── v1/endpoints/   Versioned resource routes (/api/v1/...)
├── schemas/            Pydantic models (API contracts and LLM output schemas).
├── services/           Use-case orchestration, organised by domain:
│   ├── ingestion/      Upload handling, storage, choosing a processor, pipeline orchestration
│   ├── extraction/     LLM client abstraction, prompts, structured output parsing
│   ├── comparison/     PDF↔PDF and PDF↔Excel matching and diffing
│   └── search/         Keyword (tsvector) and semantic (pgvector) search, hybrid ranking
├── processors/         File-type readers that turn raw files into text/tables:
│                       PyMuPDF (PDF), Tesseract (images, scanned pages), Pandas/OpenPyXL (XLSX/XLS/CSV)
├── validators/         Deterministic financial rule engine (line totals, subtotal, tax, grand total)
├── tasks/              Celery app and task definitions (thin wrappers around services).
├── models/             SQLAlchemy ORM models.
├── db/                 Engine + pool, per-request sessions (get_db), session_scope, DB health check, Base.
├── core/               Settings (pydantic-settings), logging, exceptions, security.
└── utils/              Small, dependency-free helpers.

backend/tests/          Pytest suite (unit/ and integration/).
```

**Dependency rule:** `api → services → processors / validators / models`. Celery tasks call services. Services never import from `api`. This keeps business logic testable without HTTP or Celery.

## 5. Key Design Decisions

| # | Decision | Rationale |
|---|----------|-----------|
| D1 | **Text first, OCR second.** Use PyMuPDF's native text layer, and OCR only pages with too little text (`PDF_TEXT_MIN_CHARS`). | Native text is faster and more accurate than OCR. |
| D2 | **The LLM extracts; code validates.** The LLM returns structured JSON. All arithmetic checks run in Python using `Decimal`. | LLMs are unreliable at arithmetic. Validation must be deterministic and auditable. |
| D3 | **Store raw LLM output, model name, and prompt version** with each extraction. | Reproducibility, debugging, and re-processing when prompts change. |
| D4 | **Money uses `NUMERIC`, never float**, in both the database and Python. | Avoids binary floating-point rounding errors. |
| D5 | **Hybrid search.** Combine PostgreSQL full-text rank and pgvector cosine similarity (e.g. Reciprocal Rank Fusion). | Keyword search handles exact invoice numbers. Semantic search handles natural-language queries. |
| D6 | **Async by default.** Uploads return `202 Accepted`. Clients poll for status. | OCR and LLM calls can take seconds to minutes. |
| D7 | **Provider-agnostic LLM interface.** Code depends on an internal `LLMClient` protocol, not on a vendor SDK. | Lets us swap providers and mock in tests. |
| D8 | **Content-addressed storage (SHA-256).** | Deduplicates repeated uploads and gives files integrity checks. |
| D9 | **Single PostgreSQL instance** for relational data, full-text search, and vectors. | Fewer moving parts for this project's scale. |

## 6. Planned REST API Surface (draft)

| Method | Path | Purpose |
|--------|------|---------|
| `GET` | `/health` | Liveness probe (implemented) |
| `GET` | `/health/ready` | Readiness: database check, 503 when down (implemented). Redis check added with Celery |
| `POST` | `/api/v1/documents/upload` | Upload one or more files (multipart) (implemented) |
| `GET` | `/api/v1/documents` | List documents: filter, search, sort, paginate (implemented) |
| `GET` | `/api/v1/documents/{id}` | Document metadata + processing history (implemented) |
| `GET` | `/api/v1/documents/{id}/file` | Download the original file |
| `DELETE` | `/api/v1/documents/{id}` | Delete document and derived data |
| `POST` | `/api/v1/documents/{id}/reprocess` | Re-run the pipeline |
| `GET` | `/api/v1/documents/{id}/invoice` | Extracted invoice + line items |
| `GET` | `/api/v1/documents/{id}/validation` | Validation results |
| `POST` | `/api/v1/comparisons` | Verify an explicit pair (`source_document_id`, `compared_document_id`) |
| `GET` | `/api/v1/comparisons/{id}` | Comparison result + differences |
| `GET` | `/api/v1/search` | `?q=…&mode=keyword\|semantic\|hybrid` |

The final contract will be published automatically through FastAPI's OpenAPI docs at `/docs`.

## 7. Financial Validation Rules (initial set)

| Code | Rule |
|------|------|
| `LINE_TOTAL` | `quantity × unit_price` (− line discount) = `line_total` |
| `SUBTOTAL` | Σ `line_total` = `subtotal` |
| `TAX` | `subtotal × tax_rate` = `tax_total` (when a rate is present) |
| `GRAND_TOTAL` | `subtotal − discount + tax + shipping` = `grand_total` |
| `REQUIRED_FIELDS` | Invoice number, date, vendor, and total are present |
| `DATE_ORDER` | `due_date ≥ invoice_date` |
| `CURRENCY` | ISO-4217 code |

All amount comparisons use the configurable `VALIDATION_AMOUNT_TOLERANCE`.

## 8. Cross-Cutting Concerns

- **Security:** File type checked by extension *and* magic bytes. Enforced size limit. Stored filenames are server-generated (no user-supplied paths). Secrets come only from environment variables. CORS is restricted.
- **Observability:** Structured (JSON) logging with request and task correlation IDs. Processing jobs are recorded in the `processing_jobs` table.
- **Error handling:** Failed tasks retry with backoff. Permanent failures set the document to `failed` and store the error message.
- **Testing:** Unit tests mock the OCR and LLM boundaries. Integration tests run against real PostgreSQL and Redis. See [development-setup.md](../development-setup.md).

## 9. Open Questions

- Which LLM provider and embedding model to use? The embedding dimension fixes the `vector(N)` column size.
- Should authentication or multi-tenancy be in scope for the assessment?
- File storage: local volume only, or S3-compatible storage for deployment?
