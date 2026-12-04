# PDF Processing Engine

Code: `backend/app/processors/pdf_processor.py` (PyMuPDF, no database) and
`backend/app/services/extraction/pdf_extraction.py` (stores results).

## What it does

1. **Opens the PDF safely.** Unreadable files raise `corrupted_pdf`. Truncated files that MuPDF can repair are processed, and `repaired: true` is recorded. A PDF that needs a *user* password fails with `password_protected`. Owner-password-only PDFs (print/copy restrictions) open normally. Zero pages gives `no_pages`, and more than `PDF_MAX_PAGES` gives `too_many_pages`.
2. **Reads metadata:** title, author, creator, producer, dates (as ISO 8601), PDF version and encryption.
3. **Reads pages lazily, in batches** of `PDF_PAGE_BATCH_SIZE` (default 50). Only one page object is alive at a time. After each batch, the rows are inserted and MuPDF's cache is trimmed, so a 1000-page file uses about the same memory as a 10-page one.
4. **Classifies every page.** No PDF is assumed to be digital.

| `page_kind` | Rule |
|---|---|
| `text` | At least `PDF_TEXT_MIN_CHARS` (50) characters of real text |
| `needs_ocr` | Little or no text and images cover ≥ `PDF_SCANNED_IMAGE_COVERAGE` (25 %) of the page, **or** no text but ≥ 50 vector paths (text converted to outlines) |
| `empty` | No text and nothing that looks like content |
| `failed` | This page could not be parsed. The other pages still continue |

5. **Stores one `extracted_texts` row per page** with `extraction_method = native_text` and the `page_kind`. Text is cleaned (NUL bytes removed, Unicode NFC, ligatures expanded). A re-run replaces earlier `native_text` rows but keeps `ocr` rows.
6. **Updates the document:**
   - `page_count`;
   - `file_metadata = {"pdf": {...}, "content_profile": "digital|scanned|mixed|empty", "pages": {counts}}`;
   - a `processing_history` row (`text_extraction`, `succeeded` or `failed` with the error code).

   The document stays `processing` on success, because later stages follow. On failure it becomes `failed`.

## OCR hand-off

Scanned pages are **not** OCR'd here. The OCR stage (next phase) finds its work with:

```sql
SELECT document_id, page_number FROM extracted_texts WHERE page_kind = 'needs_ocr';
```

The partial index `ix_extracted_texts_needs_ocr` serves this query.

## Running it by hand

There is no HTTP trigger yet. Background jobs (Celery) will call it after upload.

```bash
cd backend
python -m app.cli.extract_pdf <document-id>
```

Exit code: `0` = success, `1` = the PDF could not be processed (the reason is in `error_code`), `2` = unknown id or not a PDF.
