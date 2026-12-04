"""InvoiceValidationError: a failed financial or data-quality check.

The class is not called ``ValidationError`` so it never shadows
``pydantic.ValidationError`` in modules that use both. The table is
``validation_errors``.
"""

from __future__ import annotations

import uuid
from datetime import datetime
from decimal import Decimal
from typing import TYPE_CHECKING

from sqlalchemy import (
    Boolean,
    CheckConstraint,
    DateTime,
    ForeignKey,
    Index,
    Numeric,
    String,
    Text,
    false,
    text,
)
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.db.base import Base, TimestampMixin, UUIDPrimaryKeyMixin, str_enum
from app.models.enums import Severity

if TYPE_CHECKING:
    from app.models.invoice import Invoice, InvoiceLineItem


class InvoiceValidationError(UUIDPrimaryKeyMixin, TimestampMixin, Base):
    """One problem found on an invoice (or on one of its line items)."""

    __tablename__ = "validation_errors"

    invoice_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("invoices.id", ondelete="CASCADE"))
    # Set for line-level problems, e.g. quantity x unit_price != line_total.
    line_item_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("invoice_line_items.id", ondelete="CASCADE")
    )
    field_name: Mapped[str] = mapped_column(String(100), comment="e.g. total, line_total")
    error_type: Mapped[str] = mapped_column(String(50), comment="Rule code, e.g. TOTAL_MISMATCH")
    message: Mapped[str] = mapped_column(Text)
    severity: Mapped[Severity] = mapped_column(str_enum(Severity, "severity"))
    expected_value: Mapped[Decimal | None] = mapped_column(Numeric(18, 4))
    actual_value: Mapped[Decimal | None] = mapped_column(Numeric(18, 4))
    resolved: Mapped[bool] = mapped_column(Boolean, default=False, server_default=false())
    resolved_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))

    invoice: Mapped[Invoice] = relationship(back_populates="validation_errors")
    line_item: Mapped[InvoiceLineItem | None] = relationship(back_populates="validation_errors")

    __table_args__ = (
        # resolved and resolved_at must always agree.
        CheckConstraint(
            "resolved = (resolved_at IS NOT NULL)", name="resolved_matches_resolved_at"
        ),
        Index("ix_validation_errors_invoice_id_resolved", "invoice_id", "resolved"),
        Index("ix_validation_errors_line_item_id", "line_item_id"),
        # Open problems across all invoices (review dashboard).
        Index(
            "ix_validation_errors_open_by_severity",
            "severity",
            postgresql_where=text("NOT resolved"),
        ),
    )

    def __repr__(self) -> str:
        return f"<InvoiceValidationError {self.error_type} {self.severity} on {self.field_name}>"
