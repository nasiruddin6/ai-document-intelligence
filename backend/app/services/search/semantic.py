"""pgvector cosine search. Scores are real similarities, never invented."""

from __future__ import annotations

import uuid

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.models.chunk import DocumentChunk
from app.models.document import Document
from app.models.invoice import Invoice
from app.services.search.embeddings import Embedder
from app.services.search.keyword import SearchHit
from app.services.search.query import SearchFilters, document_where


def search_semantic(
    session: Session,
    *,
    embedder: Embedder,
    query_text: str,
    filters: SearchFilters,
    limit: int,
) -> list[SearchHit]:
    vector = embedder.embed([query_text])[0]
    distance = DocumentChunk.embedding.cosine_distance(vector)
    similarity = (1 - distance).label("similarity")
    best = (
        select(
            DocumentChunk.document_id.label("document_id"),
            func.max(similarity).label("similarity"),
        )
        .join(Document, Document.id == DocumentChunk.document_id)
        .where(DocumentChunk.embedding.is_not(None), *document_where(filters))
        .group_by(DocumentChunk.document_id)
        .order_by(func.max(similarity).desc())
        .limit(limit)
        .subquery()
    )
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
    snippet = func.max(func.left(DocumentChunk.content, 180))
    rows = session.execute(
        select(
            Document,
            invoice_row.c.invoice_number,
            invoice_row.c.supplier_name,
            invoice_row.c.customer_name,
            invoice_row.c.invoice_date,
            invoice_row.c.currency,
            invoice_row.c.total,
            snippet,
            best.c.similarity,
        )
        .join(best, best.c.document_id == Document.id)
        .outerjoin(invoice_row, invoice_row.c.document_id == Document.id)
        .outerjoin(DocumentChunk, DocumentChunk.document_id == Document.id)
        .group_by(
            Document.id,
            invoice_row.c.invoice_number,
            invoice_row.c.supplier_name,
            invoice_row.c.customer_name,
            invoice_row.c.invoice_date,
            invoice_row.c.currency,
            invoice_row.c.total,
            best.c.similarity,
        )
        .order_by(best.c.similarity.desc(), Document.id)
    ).all()
    hits: list[SearchHit] = []
    for (
        document,
        invoice_number,
        supplier_name,
        customer_name,
        invoice_date,
        currency,
        total,
        text_snippet,
        score,
    ) in rows:
        hits.append(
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
                currency=currency,
                total=total,
                snippet=text_snippet,
                score=float(score),
            )
        )
    return hits


def ranked_ids(hits: list[SearchHit]) -> dict[uuid.UUID, int]:
    return {hit.document_id: index + 1 for index, hit in enumerate(hits)}
