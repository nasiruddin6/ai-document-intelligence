# Evaluation report

This page records the latest local evaluation. The generator is `backend/tests/evaluation/measure.py`. It rewrites [../evaluation/evaluation-report.md](../evaluation/evaluation-report.md) and [../evaluation/results.json](../evaluation/results.json). Re-run the script before quoting the numbers elsewhere. Do not treat them as a production accuracy claim.

## Method

The script builds a temporary synthetic set: a 3-page digital PDF with known tokens, a 2-page scanned PDF, a page-sized PNG with a short bitmap caption, an xlsx workbook with two sheets, a CSV invoice row, and a corrupt PDF. It also builds in-memory invoices for validation, duplicate keys, PDF-to-PDF comparison, and PDF-to-Excel comparison. Ground truth is whatever the generators wrote.

LLM invoice extraction is not called. `llm_invoice_accuracy` is null.

Comparison labels say which bucket a field must land in: matched, mismatched, or missing. A correct decision is the engine putting that field in that bucket. A false negative is a miss. A false positive is counted when the field is reported in a different bucket.

## Latest generated figures

Copied from the report file produced by the script after the OCR fix:

- 8 document cases, 8 succeeded, 0 failed
- Labeled text and spreadsheet fields: 9 checked, 9 correct
- Validation confusion: tp 2, tn 1, fp 0, fn 0
- Image OCR: pass, 22 characters, about 2.69s
- PDF-to-PDF: 7 checked, 7 correct, 0 false positives, 0 false negatives
- PDF-to-Excel: 7 checked, 7 correct, 0 false positives, 0 false negatives

## Pytest and Vitest

- One full `pytest` run: 876 passed, 4 failed (migration ownership of the `vector` extension, chunk constraint name, and the expected table list). Those four were fixed and the focused migration tests then passed. The entire suite was not repeated.
- After the OCR change: `test_ocr_processor.py`, `test_ocr_image_ops.py`, and `test_comparison.py` — 129 passed.
- Frontend `npm test`: 5 passed.

## Follow-up OCR measurements (2026-12-11)

These are direct `OcrProcessor` runs, not the evaluation script. A one-line bitmap caption used to be deskewed by about 12 degrees and read as `Voice NMG. Tacme Supplies` (confidence 25.73). After skipping deskew when the page has only one text band:

- clean 200 dpi invoice: 5/5 tokens, confidence 90.85
- 6° skew: 5/5, 94.21
- light noise: 5/5, 87.36 (some table words still wrong)
- faded: 5/5, 93.94
- half-size blur: 5/5, 94.97
- bitmap banner: `INVOICE INV-IMG-1 Acme Supplies`, 93.39
- A4 at 110 dpi: 4/4 tokens, 94.24

The same banner uploaded through the live API after the worker restart was status `extracted`, confidence 93.25, text exact. The first upload of that file is still the old bad OCR; reprocess was blocked as a duplicate (HTTP 409) until a new file hash was sent.

## Limits

The set is small and synthetic. Comparison scores are on records, not on a file that was OCR'd and then compared. Semantic search quality is not part of this script.
