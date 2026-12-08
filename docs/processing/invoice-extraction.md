# Phase 9: AI invoice extraction

The unified pipeline optionally runs invoice extraction after successful text/OCR/
spreadsheet processing. Enable `INVOICE_EXTRACTION_ENABLED=true` and configure
`LLM_PROVIDER=openai_compatible`, `LLM_BASE_URL` (including `/v1` if needed),
`LLM_MODEL`, and `LLM_API_KEY` through the environment. Apply `alembic upgrade head`
from backend/ before enabling it. The existing processing API and CLI run this stage.
The default is disabled to preserve offline processing behavior.

`LLMProvider.complete(prompt, text, schema)` is the provider-independent boundary.
Other providers can implement it and be injected into `DocumentPipeline` or
`InvoiceExtractionService`. The built-in HTTP adapter supports compatible chat
completion APIs and JSON object responses without a provider SDK.

`load_content` supplies every normalized page/sheet with source markers. Original
stored text remains unchanged. Oversized input fails explicitly rather than being
silently truncated. This version handles one invoice per document; ambiguous or
multiple-invoice documents are instructed to return empty results for review.

The Pydantic schema contains nullable fields, decimal amounts, line items, optional
field evidence, optional confidence and a review flag. No amounts are calculated.
Missing fields, missing/low confidence (<0.8), incomplete items and invalid evidence
force review. Evidence quotations are checked against their source segment; invalid
evidence is discarded. This is not a guarantee that the LLM's values are correct.
Confidence is model-reported and is not a measured extraction accuracy.

Successful extraction atomically replaces the document's invoices and items, using
the existing PostgreSQL tables. `raw_extraction` retains the exact response,
validated result with evidence, provider/model, prompt version and SHA-256. The
versioned default prompt is `backend/app/prompts/invoice-v1.txt`. Set
`INVOICE_PROMPT_PATH` and a distinct `INVOICE_PROMPT_VERSION` for a custom prompt.
Processing history records started/succeeded/failed attempts; document metadata
records the extraction outcome. Failed extraction preserves existing invoices.
The pipeline retains extracted/review_required statuses; completed is reserved for
later stages. No Phase 10 financial validation is performed.

Timeouts, network errors, 408, 429 and server errors receive bounded exponential
backoff, controlled by `LLM_MAX_RETRIES`, `LLM_TIMEOUT_SECONDS`, and
`LLM_RETRY_BACKOFF_SECONDS`. Invalid responses and permanent HTTP errors are not
retried. API error bodies and credentials are excluded from extraction errors.
Pipeline retries remain bounded by the existing attempt limit. Model requests may
be repeated after ambiguous network failures; providers can charge for each call.

Tests use mocked provider responses and HTTP transports. PostgreSQL integration
tests cover persistence, null descriptions, replacement and failure retention.
Run `python -m pytest tests/test_invoice_extraction.py
 tests/integration/test_invoice_extraction.py` from backend/ (on one command line).
The description-nullability migration downgrade refuses to proceed if null
values exist; resolve those explicitly before downgrading.
