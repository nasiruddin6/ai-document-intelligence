"""Adapters for existing invoice models and normalized spreadsheet rows."""

from __future__ import annotations

import re
from typing import Any

from app.models import Invoice, SpreadsheetRow
from app.schemas.comparisons import HEADER_FIELDS, LINE_FIELDS, ComparisonRules, RecordReference
from app.services.comparison.engine import InvoiceRecord
from app.services.comparison.normalization import text

ALIASES = {
    "invoice_number": ("invoice_number", "invoice_no"),
    "supplier_name": ("supplier_name", "supplier", "vendor_name", "vendor"),
    "customer_name": ("customer_name", "customer"),
    "invoice_date": ("invoice_date", "date"),
    "subtotal": ("subtotal", "sub_total", "net_amount"),
    "tax": ("tax", "tax_amount", "vat_amount"),
    "total": ("total", "grand_total", "total_amount"),
    "currency": ("currency", "currency_code"),
    "description": ("description", "item_description"),
    "quantity": ("quantity", "qty"),
    "unit_price": ("unit_price", "price"),
    "line_tax": ("line_tax",),
    "line_total": ("line_total", "item_total"),
}


def invoice_record(invoice: Invoice) -> InvoiceRecord:
    return InvoiceRecord(
        RecordReference(document_id=invoice.document_id, invoice_id=invoice.id),
        {name: getattr(invoice, name) for name in HEADER_FIELDS},
        [{name: getattr(item, name) for name in LINE_FIELDS} for item in invoice.line_items],
    )


def column_key(value: str) -> str:
    return re.sub(r"[^\w]+", "_", text(value) or "").strip("_")


def spreadsheet_record(row: SpreadsheetRow, rules: ComparisonRules) -> InvoiceRecord:
    cells: dict[str, list[Any]] = {}
    for key, value in row.cells.items():
        cells.setdefault(column_key(key), []).append(value)

    def get(name: str) -> Any:
        keys = (
            (column_key(rules.column_mapping[name]),)
            if name in rules.column_mapping
            else ALIASES[name]
        )
        present = [value for key in keys for value in cells.get(key, [])]
        # Conflicting aliases/duplicate normalized column labels are ambiguous, not guessed.
        if not present or any(value != present[0] for value in present):
            return None
        return present[0]

    values = {name: get(name) for name in HEADER_FIELDS}
    line = {name: get("line_tax" if name == "tax" else name) for name in LINE_FIELDS}
    lines = [line] if any(value is not None for value in line.values()) else []
    return InvoiceRecord(
        RecordReference(
            document_id=row.document_id,
            rows=[
                {
                    "sheet_index": row.sheet_index,
                    "sheet_name": row.sheet_name,
                    "row_number": row.row_number,
                }
            ],
        ),
        values,
        lines,
    )
