# API documentation

Base URL: `http://127.0.0.1:8000`. JSON errors look like:

```json
{"error": {"code": "not_found", "message": "Document was not found.", "request_id": "..."}}
```

Interactive OpenAPI: `GET /docs`.

## Health

`GET /health` returns liveness. `GET /health/ready` checks PostgreSQL.

## Documents

`POST /api/v1/documents/upload` with multipart field `files`. The handler stores files and returns. It does not wait for OCR.

```json
{
  "summary": {"received": 1, "created": 1, "duplicates": 0, "rejected": 0},
  "results": [
    {
      "index": 0,
      "filename": "invoice.pdf",
      "status": "created",
      "document_id": "2d9c2f1a-1111-4222-8333-444455556666",
      "file_type": "pdf",
      "error": null
    }
  ]
}
```

`status` is `created`, `duplicate`, or `rejected`. HTTP 201 if at least one new file was stored, 200 if every file was a duplicate, 207 if some were rejected, 422 if every file was rejected.

`GET /api/v1/documents?page=1&page_size=20&status=failed&file_type=pdf&q=invoice&sort=-uploaded_at`

```json
{"items": [], "total": 0, "page": 1, "page_size": 20, "pages": 0}
```

`sort` is `-uploaded_at`, `uploaded_at`, `original_filename`, `-original_filename`, `-file_size`, or `file_size`.

`GET /api/v1/documents/{id}` returns metadata and processing history.

`GET /api/v1/documents/{id}/content` returns extracted text. `include_rows=true` adds spreadsheet rows.

`GET /api/v1/documents/{id}/invoices` returns stored invoices, line items, confidence, and validation errors. An empty list means extraction has not stored an invoice.

`PATCH /api/v1/documents/{id}/invoices/{invoice_id}` saves corrections and reruns financial validation.

```json
{
  "invoice_number": "INV-9",
  "supplier_name": "Northwind",
  "currency": "USD",
  "total": "115.00",
  "line_items": [{"id": "line-uuid", "description": "Bolts", "quantity": "2", "line_total": "20.00"}]
}
```

`POST /api/v1/documents/{id}/process` and `POST /api/v1/documents/{id}/reprocess` return 202 with a durable job. `GET /api/v1/documents/{id}/status` reads that ledger and does not require Redis to be up.

## Comparison

`POST /api/v1/comparisons`

```json
{"source_document_id": "uuid-a", "compared_document_id": "uuid-b"}
```

The response includes `verification_status`, `matched_fields`, `mismatched_fields`, and `missing_fields`. The two ids must differ.

## Search

`GET /api/v1/search?q=bolts&mode=keyword&processing_status=completed&currency=USD&page=1`

`mode=hybrid` returns 503 `embedding_not_configured` when embeddings are not configured. It does not pretend keyword hits are semantic.

`GET /api/v1/search/semantic?q=steel%20bolts` has the same requirement. Hits include `score` only when a vector search ran.

## Jobs

`POST /api/v1/jobs/verification` queues a comparison. `GET /api/v1/jobs/{id}` reads one job. `POST /api/v1/jobs/{id}/reprocess` creates a new job for a failed one.
