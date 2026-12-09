# Cross-document financial verification

Apply `alembic upgrade head` from backend/. Explicit pairs are compared without
LLM calls or automatic pairing in the processing pipeline. Source PDFs use the
existing Invoice / InvoiceLineItem records. Targets can be PDF invoice records or
normalized XLSX/XLS/CSV SpreadsheetRow records; no file is re-extracted by this
service. Run ingestion and extraction first.

## API

`POST /api/v1/comparisons` returns a completed comparison (201):

```json
{
  "source_document_id": "source-document-uuid",
  "compared_document_id": "target-document-uuid",
  "rules": {
    "amount_tolerance": "0.01",
    "column_mapping": {"invoice_number": "Invoice No", "total": "Amount"}
  }
}
```

`GET /api/v1/comparisons/{comparison_id}` retrieves the immutable stored snapshot.
The Python entry point is
`CrossDocumentVerificationService(session, settings).verify(ComparisonRequest(...))`.

Results include source_document_id, compared_document_id, matched_fields,
mismatched_fields, missing_fields, verification_status and review_required.
Each field entry includes original source/compared values, normalized values and
an optional reason. References retain selected invoice IDs or sheet names,
1-based sheet indices and original row numbers. Ambiguous candidates retain their
references separately without attributing a result to an arbitrary record.
Dates and Decimal amounts are stored as JSON strings to preserve exact values.

## Rules and statuses

Default identity requires both invoice_number and supplier_name to match.
`identity_fields` can instead specify at least two distinct nonfinancial fields
from invoice_number, supplier_name, customer_name and invoice_date. Totals, taxes,
subtotal and currency cannot establish identity. Identity conflicts return
`unrelated`, even when totals happen to match. Missing identity returns
`incomplete`. Multiple matching records return `ambiguous`; no candidate is chosen
by amount. Once identity matches, conflicting fields return `conflict`, missing
fields return `incomplete`, otherwise status is `matched`.

Whitespace/control characters and Unicode text are normalized. Names ignore case
by default; invoice numbers remain case sensitive and retain punctuation/leading
zeros. `case_sensitive` and `invoice_number_case_sensitive` configure those rules.
Currency codes ignore case and must have three ASCII letters; no exchange-rate
conversion or currency inference is performed. Different/missing currencies
prevent monetary amounts being counted as equivalent.

Amounts are converted to Decimal, including normalized spreadsheet numeric values.
`decimal_separator` and `thousands_separator` configure textual numeric parsing;
malformed grouping, booleans, nonfinite and out-of-range values are invalid/missing.
Missing values never become zero and two missing values never count as a match.
`date_formats` defaults to ISO, day/month/year with slashes, and day-month-year.
Configure month-first sources explicitly. If configured formats produce different
dates for the same string it is invalid/ambiguous; raw Excel serial dates are not
guessed. Typed dates and datetimes use their calendar date.

Amounts use the existing validation currency precision map/fallback and tolerance
(`VALIDATION_CURRENCY_PRECISION`, `VALIDATION_DEFAULT_PRECISION`,
`VALIDATION_AMOUNT_TOLERANCE`). Per-request `amount_tolerance` overrides tolerance.
Overprecision is reported rather than rounded away to hide differences; quantities
and unit prices allow four decimals. Quantity comparison is exact. All monetary
comparisons use an inclusive absolute tolerance; no float arithmetic is used.

## Spreadsheet and line-item selection

Canonical columns and conservative aliases are recognized (invoice_no, supplier,
vendor_name, customer, date, sub_total, tax_amount, grand_total, currency_code, etc.).
`column_mapping` explicitly maps canonical fields to stored column keys. Generic
`Amount` is not assumed to mean total; percentage VAT columns are not assumed to
be tax amounts. Conflicting aliases become missing values. `line_tax` maps the
separate line tax, while `tax` maps the invoice header tax.

A single row can be compared directly, including reporting identity conflicts.
For multiple rows a unique identity match is required. Optional sheet_index AND
row_number select one specific row, allowing missing/conflicting fields on that
record to be inspected. source_invoice_id / compared_invoice_id select specific
invoice records; an invoice selector must belong to its specified document.
A source PDF with multiple invoices requires an explicit source invoice selector.
Spreadsheet rows are preferred over its extracted Invoice records unless an
explicit compared_invoice_id selects the latter.

Default spreadsheet_layout is invoice_rows. Repeated identity matches are ambiguous,
including exact duplicate rows. For explicit line_item_rows layout, matching rows
can be grouped only when every normalized header field agrees. Header totals are
never summed or filled in; each row contributes its line item and original source
reference. Missing/contradictory headers require review.

Line items compare by position by default, including description, quantity, unit
price, line tax and line total. `line_item_matching=description` supports reordered
unique descriptions; repeated/missing descriptions are ambiguous. Extra items and
one-sided line availability are missing-field findings; if neither side supplies
items they are omitted. Invoice-register spreadsheets without items therefore
cannot fully verify itemized PDFs. Discounts, tax reconstruction, fuzzy matching,
financial calculations and exchange-rate conversion are outside this service.

## Persistence and review

The comparisons table stores both document FKs, result, effective rules, engine
version and creation time. Each call records a separate comparison and a comparison
processing-history attempt. Warning outcomes set review_required on selected
invoice records and review_required status on both documents. Matching never clears
pre-existing review flags. Failed comparisons roll back partial writes and record
failed history; mismatches are successful comparison operations, not API failures.
Queued/processing documents are rejected with HTTP 409 to preserve active pipeline
claims. Failed documents keep their failed status and retry eligibility; a separate
comparison_review_required metadata flag records review needs.
Deleting either document cascades its comparison records.

COMPARISON_MAX_ROWS limits target spreadsheet reads (default 10000). Exceeding it
fails explicitly; select a particular row or raise the limit. Comparison snapshots
remain historical if invoice extraction is rerun. Rerun verification explicitly to
check updated data. Original invoice values, extracted text and spreadsheet cells
remain unchanged.

Tests: `python -m pytest tests/test_comparison.py tests/integration/test_comparison.py`
from backend/. No paid APIs are used.
