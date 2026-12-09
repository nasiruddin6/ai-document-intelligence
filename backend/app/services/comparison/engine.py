"""Field-level comparison independent of storage and document format."""

from __future__ import annotations

from dataclasses import dataclass, field
from decimal import ROUND_HALF_UP, Decimal, localcontext
from typing import Any

from app.models.enums import VerificationStatus
from app.schemas.comparisons import (
    HEADER_FIELDS,
    LINE_FIELDS,
    ComparisonResult,
    ComparisonRules,
    FieldComparison,
    RecordReference,
)
from app.services.comparison import normalization as N


@dataclass
class InvoiceRecord:
    reference: RecordReference
    values: dict[str, Any]
    line_items: list[dict[str, Any]] = field(default_factory=list)


class ComparisonEngine:
    def __init__(
        self,
        rules: ComparisonRules,
        tolerance: Decimal,
        currency_precision: dict[str, int],
        default_precision: int = 2,
    ) -> None:
        self.rules = rules
        self.tolerance = rules.amount_tolerance if rules.amount_tolerance is not None else tolerance
        self.currency_precision = currency_precision
        self.default_precision = default_precision

    def normalized(self, name: str, value: Any) -> str | Decimal | None:
        if name == "invoice_date":
            return N.invoice_date(value, self.rules)
        if name in ("subtotal", "tax", "total", "quantity", "unit_price", "line_total"):
            return N.number(value, self.rules)
        return N.text(
            value,
            case_sensitive=(
                self.rules.invoice_number_case_sensitive
                if name == "invoice_number"
                else self.rules.case_sensitive and name != "currency"
            ),
        )

    def identity_matches(self, left: InvoiceRecord, right: InvoiceRecord) -> bool:
        return all(
            self.normalized(f, left.values.get(f)) is not None
            and self.normalized(f, left.values.get(f)) == self.normalized(f, right.values.get(f))
            for f in self.rules.identity_fields
        )

    def compare(self, left: InvoiceRecord, right: InvoiceRecord) -> ComparisonResult:
        with localcontext() as context:
            context.prec = 80
            return self._compare(left, right)

    def _compare(self, left: InvoiceRecord, right: InvoiceRecord) -> ComparisonResult:
        result = ComparisonResult(
            source_document_id=left.reference.document_id,
            compared_document_id=right.reference.document_id,
            source_reference=left.reference,
            compared_reference=right.reference,
        )
        lc = N.text(left.values.get("currency"))
        rc = N.text(right.values.get("currency"))
        currency_valid = bool(
            lc
            and rc
            and len(lc) == 3
            and lc.isalpha()
            and lc.isascii()
            and len(rc) == 3
            and rc.isalpha()
            and rc.isascii()
        )
        same_currency = currency_valid and lc == rc
        places = self.currency_precision.get((lc or "").upper(), self.default_precision)
        quantum = Decimal(1).scaleb(-places)

        def compare_field(path: str, name: str, lv: Any, rv: Any) -> None:
            a, b = self.normalized(name, lv), self.normalized(name, rv)
            comparison = FieldComparison(
                field=path,
                source_value=lv,
                compared_value=rv,
                normalized_source=str(a) if a is not None else None,
                normalized_compared=str(b) if b is not None else None,
            )
            if a is None or b is None or name == "currency" and not currency_valid:
                comparison.reason = "missing_or_invalid_value"
                result.missing_fields.append(comparison)
                return
            money = name in ("subtotal", "tax", "total", "line_total", "unit_price")
            if money and not same_currency:
                comparison.reason = "currency_missing_or_different; amounts_not_equivalent"
                result.mismatched_fields.append(comparison)
                return
            if isinstance(a, Decimal) and isinstance(b, Decimal):
                # Currency precision applies to amounts; unit prices/quantities retain 4 places.
                scale = Decimal("0.0001") if name in ("quantity", "unit_price") else quantum
                if a != a.quantize(scale, rounding=ROUND_HALF_UP) or b != b.quantize(
                    scale, rounding=ROUND_HALF_UP
                ):
                    comparison.reason = "excess_numeric_precision"
                    result.mismatched_fields.append(comparison)
                    return
                equal = abs(a - b) <= (Decimal(0) if name == "quantity" else self.tolerance)
            else:
                equal = a == b
            (result.matched_fields if equal else result.mismatched_fields).append(comparison)

        for name in HEADER_FIELDS:
            compare_field(name, name, left.values.get(name), right.values.get(name))
        if left.line_items or right.line_items:
            if not left.line_items or not right.line_items:
                result.missing_fields.append(
                    FieldComparison(field="line_items", reason="line_items_unavailable_on_one_side")
                )
            else:
                pairs = self._line_pairs(left.line_items, right.line_items)
                if pairs is None:
                    result.missing_fields.append(
                        FieldComparison(
                            field="line_items", reason="ambiguous_or_missing_line_descriptions"
                        )
                    )
                else:
                    for key, a, b in pairs:
                        if a is None or b is None:
                            result.missing_fields.append(
                                FieldComparison(
                                    field=f"line_items[{key}]",
                                    source_value=a,
                                    compared_value=b,
                                    reason="unmatched_line_item",
                                )
                            )
                            continue
                        for name in LINE_FIELDS:
                            compare_field(
                                f"line_items[{key}].{name}", name, a.get(name), b.get(name)
                            )
        identity_missing = any(
            self.normalized(f, left.values.get(f)) is None
            or self.normalized(f, right.values.get(f)) is None
            for f in self.rules.identity_fields
        )
        if identity_missing:
            result.verification_status = VerificationStatus.INCOMPLETE
            result.reason = "identity_fields_missing_or_invalid"
        elif not self.identity_matches(left, right):
            result.verification_status = VerificationStatus.UNRELATED
            result.reason = "identity_fields_conflict"
        elif result.mismatched_fields:
            result.verification_status = VerificationStatus.CONFLICT
        elif result.missing_fields:
            result.verification_status = VerificationStatus.INCOMPLETE
        else:
            result.verification_status = VerificationStatus.MATCHED
            result.review_required = False
        return result

    def _line_pairs(
        self, left: list[dict[str, Any]], right: list[dict[str, Any]]
    ) -> list[tuple[str, dict[str, Any] | None, dict[str, Any] | None]] | None:
        if self.rules.line_item_matching == "position":
            return [
                (
                    str(i + 1),
                    left[i] if i < len(left) else None,
                    right[i] if i < len(right) else None,
                )
                for i in range(max(len(left), len(right)))
            ]
        indexes = []
        for items in (left, right):
            index = {}
            for item in items:
                key = N.text(item.get("description"), case_sensitive=self.rules.case_sensitive)
                if key is None or key in index:
                    return None
                index[key] = item
            indexes.append(index)
        return [
            (key, indexes[0].get(key), indexes[1].get(key))
            for key in sorted(indexes[0].keys() | indexes[1].keys())
        ]
