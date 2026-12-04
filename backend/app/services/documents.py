"""Read-side queries for documents (listing with filters, detail)."""

from __future__ import annotations

import math
import uuid
from dataclasses import dataclass
from datetime import datetime
from enum import StrEnum
from typing import Any

from sqlalchemy import ColumnElement, Select, func, select
from sqlalchemy.orm import Session, selectinload

from app.core.exceptions import NotFoundError
from app.models import Document, FileType, ProcessingStatus


class DocumentSort(StrEnum):
    NEWEST = "-uploaded_at"
    OLDEST = "uploaded_at"
    NAME = "original_filename"
    NAME_DESC = "-original_filename"
    LARGEST = "-file_size"
    SMALLEST = "file_size"


_ORDER: dict[DocumentSort, tuple[ColumnElement[Any], ...]] = {
    DocumentSort.NEWEST: (Document.uploaded_at.desc(), Document.id.desc()),
    DocumentSort.OLDEST: (Document.uploaded_at.asc(), Document.id.asc()),
    DocumentSort.NAME: (Document.original_filename.asc(), Document.id.asc()),
    DocumentSort.NAME_DESC: (Document.original_filename.desc(), Document.id.desc()),
    DocumentSort.LARGEST: (Document.file_size.desc(), Document.id.desc()),
    DocumentSort.SMALLEST: (Document.file_size.asc(), Document.id.asc()),
}


@dataclass(frozen=True)
class DocumentFilters:
    status: ProcessingStatus | None = None
    file_type: FileType | None = None
    search: str | None = None  # case-insensitive substring of the original filename
    uploaded_from: datetime | None = None
    uploaded_to: datetime | None = None


def _escape_like(term: str) -> str:
    """Treat %, _ and \\ in user input literally in ILIKE patterns."""
    return term.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")


def _apply_filters(query: Select[Document], filters: DocumentFilters) -> Select[Document]:
    if filters.status is not None:
        query = query.where(Document.processing_status == filters.status)
    if filters.file_type is not None:
        query = query.where(Document.file_type == filters.file_type)
    if filters.search:
        pattern = f"%{_escape_like(filters.search.strip())}%"
        query = query.where(Document.original_filename.ilike(pattern, escape="\\"))
    if filters.uploaded_from is not None:
        query = query.where(Document.uploaded_at >= filters.uploaded_from)
    if filters.uploaded_to is not None:
        query = query.where(Document.uploaded_at < filters.uploaded_to)
    return query


def list_documents(
    session: Session,
    filters: DocumentFilters,
    *,
    page: int,
    page_size: int,
    sort: DocumentSort = DocumentSort.NEWEST,
) -> tuple[list[Document], int, int]:
    """Return ``(items, total, pages)`` for one page of matching documents."""
    base = _apply_filters(select(Document), filters)
    total = session.scalar(select(func.count()).select_from(base.order_by(None).subquery())) or 0
    items = session.scalars(
        base.order_by(*_ORDER[sort]).offset((page - 1) * page_size).limit(page_size)
    ).all()
    return list(items), total, math.ceil(total / page_size) if total else 0


def get_document(session: Session, document_id: uuid.UUID) -> Document:
    document = session.scalar(
        select(Document)
        .where(Document.id == document_id)
        .options(selectinload(Document.processing_history))
    )
    if document is None:
        raise NotFoundError(f"Document {document_id} was not found.")
    return document
