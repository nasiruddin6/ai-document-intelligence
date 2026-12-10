# System architecture

Implemented layout of the current code. The older design note is [architecture.md](architecture.md). Where they disagree, the code and this page win.

```mermaid
flowchart LR
    Browser[Browser] --> Next[Next.js dashboard]
    Next --> API[FastAPI /api/v1]
    API --> DB[(PostgreSQL 16)]
    API --> Disk[storage/documents]
    API --> Broker[Redis]
    Broker --> Celery[Celery worker and Beat]
    Celery --> DB
    Celery --> Disk
    Celery --> OCR[PyMuPDF and Tesseract]
    Celery --> Sheets[pandas / OpenPyXL / xlrd]
    Celery --> LLM[Optional OpenAI-compatible HTTP API]
    DB --> Vec[pgvector document_chunks]
```

Upload returns after the file is stored. Processing is a durable row in `background_jobs` plus a Celery message that contains only the job id. PostgreSQL is the status ledger. Redis is transport.

The worker runs the unified pipeline: native PDF text or OCR or spreadsheet rows, then optional invoice extraction, then deterministic validation. Comparison can run in the API or as a verification job. Keyword search uses `tsvector`. Semantic search calls the embedding API only when it is configured, then orders chunks by cosine distance.

There is no user or organization model. The API does not authenticate callers.
