"""Invoice and InvoiceLineItem: structured data extracted from a document."""

from __future__ import annotations

import uuid
from datetime import date
from decimal import Decimal
from typing import TYPE_CHECKING, Any

from sqlalchemy import (
    CHAR,
    Boolean,
    CheckConstraint,
    Date,
    ForeignKey,
    Index,
    Integer,
    Numeric,
    String,
    Text,
    UniqueConstraint,
    false,
    text,
)
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.db.base import Base, Money, Quantity, TimestampMixin, UnitPrice, UUIDPrimaryKeyMixin

if TYPE_CHECKING:
    from app.models.document import Document
    from app.models.validation_error import InvoiceValidationError


class Invoice(UUIDPrimaryKeyMixin, TimestampMixin, Base):
    """An invoice found in a document.

    A document usually holds one invoice, but a spreadsheet can hold several,
    so the relationship is one-to-many. Every extracted field is nullable:
    extraction can miss a field, and validation reports it instead of the
    insert failing.
    """

    __tablename__ = "invoices"

    document_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("documents.id", ondelete="CASCADE"))
    invoice_number: Mapped[str | None] = mapped_column(String(100))
    invoice_date: Mapped[date | None] = mapped_column(Date)
    supplier_name: Mapped[str | None] = mapped_column(String(255))
    customer_name: Mapped[str | None] = mapped_column(String(255))
    subtotal: Mapped[Money | None]
    tax: Mapped[Money | None]
    total: Mapped[Money | None]
    currency: Mapped[str | None] = mapped_column(CHAR(3), comment="ISO 4217, e.g. USD")
    confidence_score: Mapped[Decimal | None] = mapped_column(
        Numeric(5, 4), comment="Extraction confidence 0-1"
    )
    review_required: Mapped[bool] = mapped_column(Boolean, default=False, server_default=false())
    # Raw LLM output kept for audit and re-processing.
    raw_extraction: Mapped[dict[str, Any] | None] = mapped_column(JSONB)

    document: Mapped[Document] = relationship(back_populates="invoices")
    line_items: Mapped[list[InvoiceLineItem]] = relationship(
        back_populates="invoice",
        cascade="all, delete-orphan",
        passive_deletes=True,
        order_by="InvoiceLineItem.line_number",
    )
    validation_errors: Mapped[list[InvoiceValidationError]] = relationship(
        back_populates="invoice",
        cascade="all, delete-orphan",
        passive_deletes=True,
        order_by="InvoiceValidationError.created_at",
    )

    __table_args__ = (
        # One invoice number per document (NULLs allowed: not yet extracted).
        # The leading column also indexes document_id lookups.
        UniqueConstraint("document_id", "invoice_number"),
        CheckConstraint("currency ~ '^[A-Z]{3}$'", name="currency_iso4217"),
        CheckConstraint(
            "confidence_score >= 0 AND confidence_score <= 1", name="confidence_score_range"
        ),
        Index("ix_invoices_invoice_number", "invoice_number"),
        Index("ix_invoices_invoice_date", "invoice_date"),
        # Fuzzy supplier search (pg_trgm, enabled by the baseline migration).
        Index(
            "ix_invoices_supplier_name_trgm",
            "supplier_name",
            postgresql_using="gin",
            postgresql_ops={"supplier_name": "gin_trgm_ops"},
        ),
        # Small partial index for the "needs review" queue.
        Index(
            "ix_invoices_review_required",
            "created_at",
            postgresql_where=text("review_required"),
        ),
    )

    def __repr__(self) -> str:
        return f"<Invoice {self.id} number={self.invoice_number!r} total={self.total}>"


class InvoiceLineItem(UUIDPrimaryKeyMixin, TimestampMixin, Base):
    """One line of an invoice, ordered by ``line_number``."""

    __tablename__ = "invoice_line_items"

    invoice_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("invoices.id", ondelete="CASCADE"))
    line_number: Mapped[int] = mapped_column(Integer)
    description: Mapped[str | None] = mapped_column(Text)
    quantity: Mapped[Quantity | None]
    unit_price: Mapped[UnitPrice | None]
    tax: Mapped[Money | None]
    line_total: Mapped[Money | None]

    invoice: Mapped[Invoice] = relationship(back_populates="line_items")
    # "delete" (not delete-orphan): the error also belongs to the invoice.
    # Without it, the ORM would set line_item_id = NULL on loaded errors when
    # the line is deleted, silently turning a line-level error into an
    # invoice-level one.
    validation_errors: Mapped[list[InvoiceValidationError]] = relationship(
        back_populates="line_item",
        cascade="all, delete",
        passive_deletes=True,
    )

    __table_args__ = (
        UniqueConstraint("invoice_id", "line_number"),
        CheckConstraint("line_number >= 1", name="line_number_positive"),
    )

    def __repr__(self) -> str:
        return f"<InvoiceLineItem #{self.line_number} total={self.line_total}>"
