"""Keyword search over extracted text and invoice header fields."""

from __future__ import annotations

import math
import uuid
from dataclasses import dataclass
from datetime import date
from decimal import Decimal

from sqlalchemy import ColumnElement, func, or_, select
from sqlalchemy.exc import DBAPIError
from sqlalchemy.orm import Session

from app.core.exceptions import AppError
from app.models.document import Document
from app.models.enums import FileType, ProcessingStatus
from app.models.extracted_text import ExtractedText
from app.models.invoice import Invoice
from app.services.search.query import (
    SearchFilters,
    SortDirection,
    SortField,
    document_where,
    like_pattern,
)


class InvalidSearchQueryError(AppError):
    code = "invalid_search_query"

    def __init__(self) -> None:
        super().__init__("Search text could not be parsed. Try a simpler query.")


@dataclass(frozen=True)
class SearchHit:
    document_id: uuid.UUID
    filename: str
    file_type: FileType
    processing_status: ProcessingStatus
    uploaded_at: object
    invoice_number: str | None
    supplier_name: str | None
    customer_name: str | None
    invoice_date: date | None
    currency: str | None
    total: Decimal | None
    snippet: str | None
    score: float | None


def _tsquery(text: str) -> ColumnElement[object]:
    return func.websearch_to_tsquery("english", text)


def search_keyword(
    session: Session,
    *,
    query_text: str | None,
    filters: SearchFilters,
    page: int,
    page_size: int,
    sort: SortField,
    direction: SortDirection,
) -> tuple[list[SearchHit], int]:
    text_match = None
    if query_text:
        tsquery = _tsquery(query_text)
        pattern = like_pattern(query_text)
        text_match = or_(
            ExtractedText.search_vector.op("@@")(tsquery),
            Invoice.invoice_number.ilike(pattern, escape="\\"),
            Invoice.supplier_name.ilike(pattern, escape="\\"),
            Invoice.customer_name.ilike(pattern, escape="\\"),
        )
    rank = func.coalesce(func.ts_rank(ExtractedText.search_vector, _tsquery(query_text or "")), 0)
    matched = (
        select(
            Document.id.label("document_id"),
            func.max(rank).label("score"),
        )
        .select_from(Document)
        .outerjoin(ExtractedText, ExtractedText.document_id == Document.id)
        .outerjoin(Invoice, Invoice.document_id == Document.id)
        .where(*document_where(filters))
        .group_by(Document.id)
    )
    if text_match is not None:
        matched = matched.where(text_match)
    matched = matched.subquery()
    try:
        total = int(session.scalar(select(func.count()).select_from(matched)) or 0)
    except DBAPIError:
        session.rollback()
        raise InvalidSearchQueryError() from None

    invoice_row = (
        select(
            Invoice.document_id.label("document_id"),
            Invoice.invoice_number,
            Invoice.supplier_name,
            Invoice.customer_name,
            Invoice.invoice_date,
            Invoice.currency,
            Invoice.total,
        )
        .distinct(Invoice.document_id)
        .order_by(Invoice.document_id, Invoice.created_at.desc())
        .subquery()
    )
    snippet = func.max(func.left(ExtractedText.extracted_content, 180))
    statement = (
        select(
            Document,
            invoice_row.c.invoice_number,
            invoice_row.c.supplier_name,
            invoice_row.c.customer_name,
            invoice_row.c.invoice_date,
            invoice_row.c.currency,
            invoice_row.c.total,
            snippet.label("snippet"),
            matched.c.score,
        )
        .join(matched, matched.c.document_id == Document.id)
        .outerjoin(invoice_row, invoice_row.c.document_id == Document.id)
        .outerjoin(ExtractedText, ExtractedText.document_id == Document.id)
        .group_by(
            Document.id,
            invoice_row.c.invoice_number,
            invoice_row.c.supplier_name,
            invoice_row.c.customer_name,
            invoice_row.c.invoice_date,
            invoice_row.c.currency,
            invoice_row.c.total,
            matched.c.score,
        )
    )
    score_order = matched.c.score.desc() if direction == "desc" else matched.c.score.asc()
    order = {
        "relevance": score_order,
        "uploaded_at": (
            Document.uploaded_at.desc() if direction == "desc" else Document.uploaded_at.asc()
        ),
        "invoice_date": invoice_row.c.invoice_date.desc().nulls_last()
        if direction == "desc"
        else invoice_row.c.invoice_date.asc().nulls_last(),
        "total": invoice_row.c.total.desc().nulls_last()
        if direction == "desc"
        else invoice_row.c.total.asc().nulls_last(),
        "filename": Document.original_filename.desc()
        if direction == "desc"
        else Document.original_filename.asc(),
    }[sort]
    statement = statement.order_by(order, Document.id).offset((page - 1) * page_size).limit(
        page_size
    )
    try:
        rows = session.execute(statement).all()
    except DBAPIError:
        session.rollback()
        raise InvalidSearchQueryError() from None
    hits = [
        SearchHit(
            document_id=document.id,
            filename=document.original_filename,
            file_type=document.file_type,
            processing_status=document.processing_status,
            uploaded_at=document.uploaded_at,
            invoice_number=invoice_number,
            supplier_name=supplier_name,
            customer_name=customer_name,
            invoice_date=invoice_date,
            currency=invoice_currency,
            total=total_amount,
            snippet=text_snippet,
            score=float(score) if score is not None else None,
        )
        for (
            document,
            invoice_number,
            supplier_name,
            customer_name,
            invoice_date,
            invoice_currency,
            total_amount,
            text_snippet,
            score,
        ) in rows
    ]
    return hits, total


def reciprocal_rank(
    ranks: dict[uuid.UUID, int], weight: float = 1.0, constant: int = 60
) -> dict[uuid.UUID, float]:
    return {doc_id: weight / (constant + rank) for doc_id, rank in ranks.items()}


def page_count(total: int, page_size: int) -> int:
    return max(1, math.ceil(total / page_size)) if total else 0
