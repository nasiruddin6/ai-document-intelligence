"""Extraction contracts; no financial calculations or validation rules."""

from datetime import date
from decimal import Decimal
from typing import Annotated

from pydantic import BaseModel, ConfigDict, Field

Confidence = Annotated[Decimal, Field(ge=0, le=1, max_digits=5, decimal_places=4)]
Money = Annotated[Decimal, Field(max_digits=18, decimal_places=2)]
Quantity = Annotated[Decimal, Field(max_digits=18, decimal_places=4)]


class ExtractionModel(BaseModel):
    model_config = ConfigDict(extra="forbid", allow_inf_nan=False)


class Evidence(ExtractionModel):
    source_page: int | None = Field(default=None, ge=1)
    sheet_index: int | None = Field(default=None, ge=1)
    source_text: str | None = None
    confidence_score: Confidence | None = None


class LineItem(ExtractionModel):
    description: str | None = None
    quantity: Quantity | None = None
    unit_price: Quantity | None = None
    tax: Money | None = None
    line_total: Money | None = None
    evidence: dict[str, Evidence] = Field(default_factory=dict)


class InvoiceExtraction(ExtractionModel):
    invoice_number: str | None = Field(default=None, max_length=100)
    invoice_date: date | None = None
    supplier_name: str | None = Field(default=None, max_length=255)
    customer_name: str | None = Field(default=None, max_length=255)
    subtotal: Money | None = None
    tax: Money | None = None
    total: Money | None = None
    currency: str | None = Field(default=None, pattern=r"^[A-Z]{3}$")
    line_items: list[LineItem] = Field(default_factory=list)
    confidence_score: Confidence | None = None
    review_required: bool = True
    evidence: dict[str, Evidence] = Field(default_factory=dict)
