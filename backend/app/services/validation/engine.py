"""Deterministic rules. line_total is net of the separately stored line tax."""

from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import date
from decimal import ROUND_HALF_UP, Decimal, localcontext

from app.models import Invoice, InvoiceLineItem, Severity


@dataclass(frozen=True)
class Finding:
    field: str
    code: str
    message: str
    severity: Severity = Severity.ERROR
    line: InvoiceLineItem | None = None
    expected: Decimal | None = None
    actual: Decimal | None = None


def normalized(value: str | None) -> str:
    return " ".join((value or "").split()).casefold()


def valid_number(value: object) -> bool:
    return isinstance(value, Decimal) and value.is_finite() and value >= 0


def duplicates(left: Invoice, right: Invoice) -> bool:
    """Conservative matching: no fuzzy names, missing keys or amount tolerance."""
    return bool(
        left is not right
        and (left.id is None or left.id != right.id)
        and normalized(left.supplier_name)
        and normalized(left.supplier_name) == normalized(right.supplier_name)
        and (left.invoice_number or "").strip()
        and (left.invoice_number or "").strip() == (right.invoice_number or "").strip()
        and isinstance(left.invoice_date, date)
        and left.invoice_date == right.invoice_date
        and valid_number(left.total)
        and valid_number(right.total)
        and left.total == right.total
        and left.currency
        and re.fullmatch(r"[A-Z]{3}", left.currency)
        and left.currency == right.currency
    )


class FinancialValidator:
    def __init__(
        self, tolerance: Decimal, currency_precision: dict[str, int], default_precision: int = 2
    ) -> None:
        if not isinstance(tolerance, Decimal) or not tolerance.is_finite() or tolerance < 0:
            raise ValueError("Tolerance must be a finite nonnegative Decimal")
        if not 0 <= default_precision <= 4 or any(
            not re.fullmatch(r"[A-Z]{3}", key) or not 0 <= places <= 4
            for key, places in currency_precision.items()
        ):
            raise ValueError("Currency precision must be between zero and four")
        self.tolerance = tolerance
        self.currency_precision = currency_precision
        self.default_precision = default_precision

    def validate(self, invoice: Invoice, candidates: list[Invoice] | None = None) -> list[Finding]:
        # Bound calculations independently of the caller's decimal context.
        with localcontext() as context:
            context.prec = 80
            return self._validate(invoice, candidates or [])

    def _validate(self, invoice: Invoice, candidates: list[Invoice]) -> list[Finding]:
        findings: list[Finding] = []
        places = self.currency_precision.get(invoice.currency or "", self.default_precision)
        quantum = Decimal(1).scaleb(-places)

        def add(
            field: str,
            code: str,
            message: str,
            severity: Severity = Severity.ERROR,
            line: InvoiceLineItem | None = None,
        ) -> None:
            findings.append(Finding(field, code, message, severity, line))

        for field in (
            "invoice_number",
            "invoice_date",
            "supplier_name",
            "customer_name",
            "currency",
        ):
            value = getattr(invoice, field)
            if value is None or isinstance(value, str) and not value.strip():
                add(field, "REQUIRED_FIELD", f"Required field {field} is missing.")
        if invoice.invoice_date is not None and not isinstance(invoice.invoice_date, date):
            add("invoice_date", "INVALID_DATE", "Invoice date must be a date.")
        if invoice.currency and not re.fullmatch(r"[A-Z]{3}", invoice.currency):
            add("currency", "INVALID_CURRENCY", "Currency must be an uppercase three-letter code.")

        def number(owner: Invoice | InvoiceLineItem, field: str, monetary: bool = True) -> bool:
            value = getattr(owner, field)
            line = owner if isinstance(owner, InvoiceLineItem) else None
            if value is None:
                add(field, "REQUIRED_FIELD", f"Required field {field} is missing.", line=line)
                return False
            if not valid_number(value):
                add(
                    field,
                    "INVALID_NUMBER",
                    f"{field} must be a finite nonnegative Decimal.",
                    line=line,
                )
                return False
            # Match storage bounds, without ever quantizing an unbounded exponent.
            limit = Decimal("1e16") if monetary else Decimal("1e14")
            if value >= limit:
                add(field, "INVALID_NUMBER", f"{field} exceeds supported numeric range.", line=line)
                return False
            if monetary and value != value.quantize(quantum, rounding=ROUND_HALF_UP):
                add(
                    field,
                    "CURRENCY_PRECISION",
                    f"{field} exceeds {places} currency decimals.",
                    Severity.WARNING,
                    line,
                )
            return True

        def compare(
            field: str,
            code: str,
            expected: Decimal,
            actual: Decimal,
            line: InvoiceLineItem | None = None,
        ) -> None:
            expected = expected.quantize(quantum, rounding=ROUND_HALF_UP)
            difference = abs(expected - actual)
            if difference:
                severity = Severity.ERROR if difference > self.tolerance else Severity.INFO
                findings.append(
                    Finding(
                        field,
                        code if severity == Severity.ERROR else "ROUNDING_DIFFERENCE",
                        f"{field}: expected {expected}, found {actual}.",
                        severity,
                        line,
                        expected,
                        actual,
                    )
                )

        valid = {f: number(invoice, f) for f in ("subtotal", "tax", "total")}
        if all(valid.values()):
            assert invoice.subtotal is not None and invoice.tax is not None
            assert invoice.total is not None
            compare("total", "TOTAL_MISMATCH", invoice.subtotal + invoice.tax, invoice.total)
        if not invoice.line_items:
            add("line_items", "MISSING_LINE_ITEMS", "No line items available.", Severity.WARNING)
        totals: list[Decimal] = []
        for line in invoice.line_items:
            if not line.description or not line.description.strip():
                add("description", "REQUIRED_FIELD", "Line description is missing.", line=line)
            good = {
                f: number(line, f, monetary=f in ("tax", "line_total"))
                for f in ("quantity", "unit_price", "tax", "line_total")
            }
            if good["quantity"] and good["unit_price"] and good["line_total"]:
                assert line.quantity is not None and line.unit_price is not None
                assert line.line_total is not None
                compare(
                    "line_total",
                    "LINE_TOTAL_MISMATCH",
                    line.quantity * line.unit_price,
                    line.line_total,
                    line,
                )
            if good["line_total"]:
                assert line.line_total is not None
                totals.append(line.line_total)
        if invoice.line_items and len(totals) == len(invoice.line_items) and valid["subtotal"]:
            assert invoice.subtotal is not None
            compare("subtotal", "SUBTOTAL_MISMATCH", sum(totals, Decimal(0)), invoice.subtotal)
        if any(duplicates(invoice, other) for other in candidates):
            add(
                "invoice_number",
                "DUPLICATE_INVOICE",
                "Another invoice matches all duplicate keys.",
                Severity.WARNING,
            )
        return findings
