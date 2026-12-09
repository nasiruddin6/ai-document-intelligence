"""Read and correct stored invoices. Values come from the database, not the client cache."""

from __future__ import annotations

import uuid
from datetime import date, datetime
from decimal import Decimal

from pydantic import BaseModel, ConfigDict, Field

from app.models.enums import Severity


class LineItemRead(BaseModel):
    model_config = ConfigDict(from_attributes=True)
    id: uuid.UUID
    line_number: int
    description: str | None
    quantity: Decimal | None
    unit_price: Decimal | None
    tax: Decimal | None
    line_total: Decimal | None


class ValidationErrorRead(BaseModel):
    model_config = ConfigDict(from_attributes=True)
    id: uuid.UUID
    line_item_id: uuid.UUID | None
    field_name: str
    error_type: str
    message: str
    severity: Severity
    expected_value: Decimal | None
    actual_value: Decimal | None
    resolved: bool


class InvoiceRead(BaseModel):
    model_config = ConfigDict(from_attributes=True)
    id: uuid.UUID
    document_id: uuid.UUID
    invoice_number: str | None
    invoice_date: date | None
    supplier_name: str | None
    customer_name: str | None
    subtotal: Decimal | None
    tax: Decimal | None
    total: Decimal | None
    currency: str | None
    confidence_score: Decimal | None
    review_required: bool
    line_items: list[LineItemRead]
    validation_errors: list[ValidationErrorRead]
    updated_at: datetime


class LineItemUpdate(BaseModel):
    model_config = ConfigDict(extra="forbid")
    id: uuid.UUID
    description: str | None = None
    quantity: Decimal | None = None
    unit_price: Decimal | None = None
    tax: Decimal | None = None
    line_total: Decimal | None = None


class InvoiceUpdate(BaseModel):
    model_config = ConfigDict(extra="forbid")
    invoice_number: str | None = Field(default=None, max_length=100)
    invoice_date: date | None = None
    supplier_name: str | None = Field(default=None, max_length=255)
    customer_name: str | None = Field(default=None, max_length=255)
    subtotal: Decimal | None = None
    tax: Decimal | None = None
    total: Decimal | None = None
    currency: str | None = Field(default=None, min_length=3, max_length=3)
    line_items: list[LineItemUpdate] | None = None
