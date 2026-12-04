"""ExtractedText: text of one page (or spreadsheet sheet) of a document."""

from __future__ import annotations

import uuid
from decimal import Decimal
from typing import TYPE_CHECKING

from sqlalchemy import (
    CheckConstraint,
    Computed,
    ForeignKey,
    Index,
    Integer,
    Numeric,
    Text,
    UniqueConstraint,
    text,
)
from sqlalchemy.dialects.postgresql import TSVECTOR
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.db.base import Base, CreatedAtMixin, UUIDPrimaryKeyMixin, str_enum
from app.models.enums import ExtractionMethod, PageKind

if TYPE_CHECKING:
    from app.models.document import Document


class ExtractedText(UUIDPrimaryKeyMixin, CreatedAtMixin, Base):
    """One page of extracted text. Append-only: re-extraction replaces rows.

    A page can have both a ``native_text`` and an ``ocr`` row (when OCR was
    used as a fallback), so uniqueness is per (document, page, method).
    For spreadsheets, ``page_number`` is the 1-based sheet index.
    """

    __tablename__ = "extracted_texts"

    document_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("documents.id", ondelete="CASCADE"))
    page_number: Mapped[int] = mapped_column(Integer)
    extracted_content: Mapped[str] = mapped_column(Text)
    extraction_method: Mapped[ExtractionMethod] = mapped_column(
        str_enum(ExtractionMethod, "extraction_method")
    )
    page_kind: Mapped[PageKind] = mapped_column(
        str_enum(PageKind, "page_kind"),
        default=PageKind.TEXT,
        server_default=PageKind.TEXT.value,
        comment="text | empty | needs_ocr | failed",
    )
    ocr_confidence: Mapped[Decimal | None] = mapped_column(
        Numeric(5, 2), comment="Tesseract mean confidence 0-100; NULL unless OCR"
    )
    # Maintained by PostgreSQL itself; used for keyword (full-text) search.
    search_vector: Mapped[str | None] = mapped_column(
        TSVECTOR,
        Computed("to_tsvector('english', coalesce(extracted_content, ''))", persisted=True),
        deferred=True,
    )

    document: Mapped[Document] = relationship(back_populates="extracted_texts")

    __table_args__ = (
        # Also serves as the index for document_id lookups (leading column).
        UniqueConstraint("document_id", "page_number", "extraction_method"),
        CheckConstraint("page_number >= 1", name="page_number_positive"),
        CheckConstraint(
            "ocr_confidence IS NULL OR (ocr_confidence >= 0 AND ocr_confidence <= 100)",
            name="ocr_confidence_range",
        ),
        Index("ix_extracted_texts_search_vector", "search_vector", postgresql_using="gin"),
        # OCR work queue: pages whose native text pass found a scan.
        Index(
            "ix_extracted_texts_needs_ocr",
            "document_id",
            "page_number",
            postgresql_where=text("page_kind = 'needs_ocr'"),
        ),
    )

    def __repr__(self) -> str:
        return f"<ExtractedText doc={self.document_id} page={self.page_number}>"
