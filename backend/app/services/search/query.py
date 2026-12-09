"""Shared, parameterized filters for keyword and semantic search."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date
from decimal import Decimal
from typing import Literal

from sqlalchemy import exists, or_, select
from sqlalchemy.sql.elements import ColumnElement

from app.models.document import Document
from app.models.enums import FileType, ProcessingStatus
from app.models.invoice import Invoice

SortField = Literal["relevance", "uploaded_at", "invoice_date", "total", "filename"]
SortDirection = Literal["asc", "desc"]


@dataclass(frozen=True)
class SearchFilters:
    file_type: FileType | None = None
    processing_status: ProcessingStatus | None = None
    invoice_number: str | None = None
    supplier_name: str | None = None
    customer_name: str | None = None
    invoice_date_from: date | None = None
    invoice_date_to: date | None = None
    currency: str | None = None
    total_min: Decimal | None = None
    total_max: Decimal | None = None


def like_pattern(value: str) -> str:
    escaped = value.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
    return f"%{escaped}%"


def invoice_filters(filters: SearchFilters, query_text: str | None = None) -> ColumnElement[bool]:
    clauses: list[ColumnElement[bool]] = []
    if filters.invoice_number:
        clauses.append(
            Invoice.invoice_number.ilike(like_pattern(filters.invoice_number), escape="\\")
        )
    if filters.supplier_name:
        clauses.append(
            Invoice.supplier_name.ilike(like_pattern(filters.supplier_name), escape="\\")
        )
    if filters.customer_name:
        clauses.append(
            Invoice.customer_name.ilike(like_pattern(filters.customer_name), escape="\\")
        )
    if filters.invoice_date_from is not None:
        clauses.append(Invoice.invoice_date >= filters.invoice_date_from)
    if filters.invoice_date_to is not None:
        clauses.append(Invoice.invoice_date <= filters.invoice_date_to)
    if filters.currency:
        clauses.append(Invoice.currency == filters.currency.upper())
    if filters.total_min is not None:
        clauses.append(Invoice.total >= filters.total_min)
    if filters.total_max is not None:
        clauses.append(Invoice.total <= filters.total_max)
    if query_text:
        pattern = like_pattern(query_text)
        clauses.append(
            or_(
                Invoice.invoice_number.ilike(pattern, escape="\\"),
                Invoice.supplier_name.ilike(pattern, escape="\\"),
                Invoice.customer_name.ilike(pattern, escape="\\"),
            )
        )
    if not clauses:
        return Invoice.document_id == Invoice.document_id
    return clauses[0] if len(clauses) == 1 else clauses[0] & _and_rest(clauses[1:])


def _and_rest(clauses: list[ColumnElement[bool]]) -> ColumnElement[bool]:
    current = clauses[0]
    for clause in clauses[1:]:
        current = current & clause
    return current


def document_where(filters: SearchFilters) -> list[ColumnElement[bool]]:
    clauses: list[ColumnElement[bool]] = []
    if filters.file_type is not None:
        clauses.append(Document.file_type == filters.file_type)
    if filters.processing_status is not None:
        clauses.append(Document.processing_status == filters.processing_status)
    needs_invoice = any(
        value is not None
        for value in (
            filters.invoice_number,
            filters.supplier_name,
            filters.customer_name,
            filters.invoice_date_from,
            filters.invoice_date_to,
            filters.currency,
            filters.total_min,
            filters.total_max,
        )
    )
    if needs_invoice:
        clauses.append(
            exists(
                select(Invoice.id)
                .where(
                    Invoice.document_id == Document.id,
                    invoice_filters(filters),
                )
                .correlate(Document)
            )
        )
    return clauses

