"""Validated cross-document comparison requests, rules and results."""

from __future__ import annotations

import uuid
from decimal import Decimal
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator

from app.models.enums import VerificationStatus

HEADER_FIELDS = (
    "invoice_number",
    "supplier_name",
    "customer_name",
    "invoice_date",
    "subtotal",
    "tax",
    "total",
    "currency",
)
LINE_FIELDS = ("description", "quantity", "unit_price", "tax", "line_total")


class ComparisonRules(BaseModel):
    model_config = ConfigDict(extra="forbid", allow_inf_nan=False)
    amount_tolerance: Decimal | None = Field(default=None, ge=0)
    case_sensitive: bool = False
    invoice_number_case_sensitive: bool = True
    identity_fields: list[str] = Field(default_factory=lambda: ["invoice_number", "supplier_name"])
    date_formats: list[str] = Field(default_factory=lambda: ["%Y-%m-%d", "%d/%m/%Y", "%d-%m-%Y"])
    decimal_separator: Literal[".", ","] = "."
    thousands_separator: Literal[".", ",", " "] | None = ","
    column_mapping: dict[str, str] = Field(default_factory=dict)
    line_item_matching: Literal["position", "description"] = "position"
    spreadsheet_layout: Literal["invoice_rows", "line_item_rows"] = "invoice_rows"

    @model_validator(mode="after")
    def valid_rules(self) -> ComparisonRules:
        allowed = {"invoice_number", "supplier_name", "customer_name", "invoice_date"}
        if len(set(self.identity_fields)) < 2 or not set(self.identity_fields) <= allowed:
            raise ValueError("Identity must use at least two distinct nonfinancial fields")
        if self.thousands_separator == self.decimal_separator:
            raise ValueError("Decimal and thousands separators must differ")
        if not self.date_formats or any(not fmt for fmt in self.date_formats):
            raise ValueError("Configure at least one nonempty date format")
        keys = set(HEADER_FIELDS) | {
            "description",
            "quantity",
            "unit_price",
            "line_tax",
            "line_total",
        }
        if not set(self.column_mapping) <= keys or any(
            not key.strip() for key in self.column_mapping.values()
        ):
            raise ValueError("Invalid spreadsheet column mapping")
        return self


class RecordReference(BaseModel):
    document_id: uuid.UUID
    invoice_id: uuid.UUID | None = None
    rows: list[dict[str, Any]] = Field(default_factory=list)


class FieldComparison(BaseModel):
    field: str
    source_value: Any = None
    compared_value: Any = None
    normalized_source: str | None = None
    normalized_compared: str | None = None
    reason: str | None = None


class ComparisonResult(BaseModel):
    comparison_id: uuid.UUID = Field(default_factory=uuid.uuid4)
    source_document_id: uuid.UUID
    compared_document_id: uuid.UUID
    matched_fields: list[FieldComparison] = Field(default_factory=list)
    mismatched_fields: list[FieldComparison] = Field(default_factory=list)
    missing_fields: list[FieldComparison] = Field(default_factory=list)
    verification_status: VerificationStatus = VerificationStatus.INCOMPLETE
    review_required: bool = True
    source_reference: RecordReference
    compared_reference: RecordReference
    reason: str | None = None
    candidate_references: list[RecordReference] = Field(default_factory=list)


class ComparisonRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    source_document_id: uuid.UUID
    compared_document_id: uuid.UUID
    source_invoice_id: uuid.UUID | None = None
    compared_invoice_id: uuid.UUID | None = None
    sheet_index: int | None = Field(default=None, ge=1)
    row_number: int | None = Field(default=None, ge=1)
    rules: ComparisonRules = Field(default_factory=ComparisonRules)

    @model_validator(mode="after")
    def valid_pair(self) -> ComparisonRequest:
        if self.source_document_id == self.compared_document_id:
            raise ValueError("Choose two different documents")
        if (self.sheet_index is None) != (self.row_number is None):
            raise ValueError("Specify both sheet_index and row_number")
        if self.compared_invoice_id and self.row_number:
            raise ValueError("Choose an invoice or a spreadsheet row, not both")
        return self
