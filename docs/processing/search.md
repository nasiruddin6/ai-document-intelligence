# Document search

Keyword search uses PostgreSQL full-text search on `extracted_texts.search_vector` (already indexed with GIN) plus parameterized `ILIKE` matches on invoice number, supplier name and customer name. Semantic search uses pgvector cosine distance on `document_chunks.embedding`.

Queries are built with SQLAlchemy bound parameters. The API never returns SQL text.

## Migration and index

From `backend/` with the virtual environment active:

```bash
alembic upgrade head
```

Revision `e13000000013` runs `CREATE EXTENSION IF NOT EXISTS vector` and creates `document_chunks`:

- GIN index on the generated `search_vector`
- HNSW index on `embedding` (`vector_cosine_ops`, m=16, ef_construction=64)

The vector column is `vector(1024)`. `EMBEDDING_DIMENSIONS` must stay 1024. A different model width needs a new migration and a full re-index. The PostgreSQL server must have pgvector installed (the Compose image `pgvector/pgvector:pg16` already includes it). If the extension is missing, the migration fails instead of skipping semantic storage.

## APIs

`GET /api/v1/search`

- `q`: invoice number, supplier, customer, or extracted text
- filters: `file_type`, `processing_status`, `invoice_number`, `supplier_name`, `customer_name`, `invoice_date_from`, `invoice_date_to`, `currency`, `total_min`, `total_max`
- `page`, `page_size` (max 100), `sort` (`relevance`, `uploaded_at`, `invoice_date`, `total`, `filename`), `direction`
- `mode=keyword` (default) never calls an embedding provider. `semantic_available` is false.
- `mode=hybrid` fuses the top keyword and semantic candidates with reciprocal rank. If embeddings are not configured the response is **503** `embedding_not_configured`. It does not return keyword hits labeled as semantic.

`GET /api/v1/search/semantic?q=...`

Same filters. Each hit includes `score` as cosine similarity (`1 - distance`, higher is closer). Same 503 when the provider is missing, the dimensions do not match the column, or no API key/base URL/model is set.

## Embeddings

Set these only in `backend/.env` (never commit the key):

```bash
EMBEDDING_PROVIDER=openai_compatible
EMBEDDING_BASE_URL=https://your-provider.example/v1
EMBEDDING_MODEL=your-embedding-model
EMBEDDING_API_KEY=...
EMBEDDING_DIMENSIONS=1024
```

The adapter calls `POST {EMBEDDING_BASE_URL}/embeddings`. Chunks are written by `index_document` in `app.services.search.indexing` from stored extracted text (about 1200 characters, 150 overlap). Re-indexing a document replaces its chunks. Vectors are not computed during upload.

## Tests

```bash
python -m pytest tests/test_search.py tests/integration/test_search.py
```

Semantic tests inject a local embedder. They do not call a paid API.
