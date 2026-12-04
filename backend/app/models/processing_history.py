"""ProcessingHistory: audit trail of every pipeline step for a document."""

from __future__ import annotations

import uuid
from datetime import datetime
from typing import TYPE_CHECKING

from sqlalchemy import CheckConstraint, DateTime, ForeignKey, Index, String, Text, func
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.db.base import Base, UUIDPrimaryKeyMixin, str_enum
from app.models.enums import OperationStatus, ProcessingOperation

if TYPE_CHECKING:
    from app.models.document import Document


class ProcessingHistory(UUIDPrimaryKeyMixin, Base):
    """One attempt at one pipeline step. A retry is a new row.

    ``started_at`` / ``completed_at`` are the row's timestamps, so no separate
    created/updated columns are needed. Set ``completed_at`` with
    ``func.now()`` so both values come from the same (database) clock.
    """

    __tablename__ = "processing_history"

    document_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("documents.id", ondelete="CASCADE"))
    operation: Mapped[ProcessingOperation] = mapped_column(
        str_enum(ProcessingOperation, "operation")
    )
    status: Mapped[OperationStatus] = mapped_column(
        str_enum(OperationStatus, "status"),
        default=OperationStatus.STARTED,
        server_default=OperationStatus.STARTED.value,
    )
    started_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    completed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    error_message: Mapped[str | None] = mapped_column(Text)
    celery_task_id: Mapped[str | None] = mapped_column(String(155))

    document: Mapped[Document] = relationship(back_populates="processing_history")

    __table_args__ = (
        # A running step has no end time; a finished one must have one.
        CheckConstraint(
            "(status = 'started') = (completed_at IS NULL)",
            name="completed_at_matches_status",
        ),
        CheckConstraint(
            "status <> 'failed' OR error_message IS NOT NULL",
            name="failed_has_error_message",
        ),
        Index("ix_processing_history_document_id_started_at", "document_id", "started_at"),
        Index("ix_processing_history_celery_task_id", "celery_task_id"),
    )

    def __repr__(self) -> str:
        return f"<ProcessingHistory {self.operation} {self.status}>"
