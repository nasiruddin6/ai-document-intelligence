# Financial validation

After successful invoice extraction, the unified pipeline runs deterministic
financial rules. No LLM is used for arithmetic or duplicate decisions. Existing
invoices can also be checked using
`FinancialValidationService(session, settings).validate(invoice_id)`.
Apply `alembic upgrade head` before processing: the migration expands invoice
money fields to Numeric(20,4), preserving the existing 16 integer digits and up to
four fractional digits. Extraction accepts the same precision. Downgrading refuses
to silently round values with more than two decimal places.

Required fields: invoice number, date, supplier, customer, currency, subtotal, tax,
total, and each item's description, quantity, unit price, tax and line total.
Missing values never become zero. Zero amounts and quantities are valid. Negative,
nonfinite, non-Decimal and out-of-range numeric values are errors. Credit notes
with negative values require a separate future workflow.

Arithmetic convention: line_total is net of the separately stored line tax.
Checks compare rounded quantity × unit_price against line_total, sum of all line
net totals against subtotal, and subtotal + tax against total. Missing/invalid
operands suppress dependent comparisons, preventing misleading mismatches.
Gross line totals, discounts and inclusive-tax layouts need explicit normalization
to this convention; these extra accounting rules are not inferred here.

All arithmetic uses Decimal in a local precision-80 context and ROUND_HALF_UP.
`VALIDATION_AMOUNT_TOLERANCE` is a nonnegative Decimal in currency units, inclusive
at the boundary. Nonzero differences within tolerance produce informational
ROUNDING_DIFFERENCE findings; larger differences are errors. Overprecision of
currency amounts produces warnings. Quantities and unit prices retain four
fractional digits. Extracted amounts are never rewritten by validation.

`VALIDATION_DEFAULT_PRECISION=2` is the fallback for currency codes not configured
in `VALIDATION_CURRENCY_PRECISION`. The latter is a JSON mapping from uppercase
three-letter codes to 0–4 decimal places; shipped overrides include JPY/KRW (0)
and BHD/KWD/OMR (3). This configurable map is not a full currency registry. Currency
syntax is checked, but membership in an external registry is not assumed.

Duplicate warnings require all of supplier, invoice number, date, exact total and
currency to match. Supplier matching only folds case and whitespace; invoice
numbers only trim outer whitespace and remain case sensitive. Missing keys,
fuzzy names, differing dates/currencies or even a within-tolerance amount difference
never establish a duplicate. This conservative policy can miss spelling variants.
Checks see committed database candidates; concurrent uploads may need revalidation
after both transactions finish. Duplicate detection is a review warning, not a
uniqueness constraint and never deletes an invoice.

Findings use existing InvoiceValidationError / validation_errors rows with error,
warning or info severity and line-item links where applicable. Reruns replace open
findings and retain resolved findings. Warning/error findings set invoice and
document review flags; clean reruns never clear a pre-existing/manual review flag.
History records each validation attempt, including failures. Pipeline lifecycle
remains extracted/review_required, without introducing later-phase behavior.
The existing expected/actual audit columns have a smaller numeric range than money
columns; values beyond that range remain in the message and use null audit numbers.

Tests: `python -m pytest tests/test_financial_validation.py
 tests/integration/test_financial_validation.py` (one command line, from backend/).
PostgreSQL integration tests cover precision, findings, review flags, idempotent
reruns, duplicate candidates, pipeline integration and failure history.
