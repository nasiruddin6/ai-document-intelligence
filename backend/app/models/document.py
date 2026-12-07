"""Document: the root record for every uploaded file."""

from __future__ import annotations

from datetime import datetime
from typing import TYPE_CHECKING, Any

from sqlalchemy import (
    CHAR,
    BigInteger,
    Boolean,
    CheckConstraint,
    DateTime,
    Index,
    Integer,
    String,
    UniqueConstraint,
    func,
)
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.db.base import Base, UUIDPrimaryKeyMixin, str_enum
from app.models.enums import FileType, ProcessingStatus

if TYPE_CHECKING:
    from app.models.extracted_text import ExtractedText
    from app.models.invoice import Invoice
    from app.models.processing_history import ProcessingHistory
    from app.models.spreadsheet_row import SpreadsheetRow


class Document(UUIDPrimaryKeyMixin, Base):
    """An uploaded file. Deleting it deletes everything derived from it."""

    __tablename__ = "documents"

    original_filename: Mapped[str] = mapped_column(String(255))
    # Server-generated name inside the storage directory (never user input).
    stored_filename: Mapped[str] = mapped_column(String(255))
    file_type: Mapped[FileType] = mapped_column(str_enum(FileType, "file_type"))
    mime_type: Mapped[str] = mapped_column(String(127))
    file_size: Mapped[int] = mapped_column(BigInteger, comment="Size in bytes")
    file_hash: Mapped[str] = mapped_column(CHAR(64), comment="SHA-256, lowercase hex")
    processing_status: Mapped[ProcessingStatus] = mapped_column(
        str_enum(ProcessingStatus, "processing_status"),
        default=ProcessingStatus.UPLOADED,
        server_default=ProcessingStatus.UPLOADED.value,
    )
    uploaded_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now()
    )
    processed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    # Filled by text extraction: page/sheet count and format metadata
    # (PDF title, author, dates, encryption, content profile, ...).
    page_count: Mapped[int | None] = mapped_column(Integer)
    file_metadata: Mapped[dict[str, Any] | None] = mapped_column(JSONB)
    # Pipeline bookkeeping: how many times processing was started, when the
    # current attempt began (to detect a crashed worker) and the last error.
    processing_attempts: Mapped[int] = mapped_column(Integer, default=0, server_default="0")
    processing_started_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    last_error_code: Mapped[str | None] = mapped_column(String(64))
    last_error_retryable: Mapped[bool | None] = mapped_column(Boolean)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now()
    )

    # Children are deleted by the database (ON DELETE CASCADE); passive_deletes
    # stops the ORM from loading them just to delete them one by one.
    extracted_texts: Mapped[list[ExtractedText]] = relationship(
        back_populates="document",
        cascade="all, delete-orphan",
        passive_deletes=True,
        order_by="(ExtractedText.page_number, ExtractedText.extraction_method)",
    )
    invoices: Mapped[list[Invoice]] = relationship(
        back_populates="document",
        cascade="all, delete-orphan",
        passive_deletes=True,
    )
    processing_history: Mapped[list[ProcessingHistory]] = relationship(
        back_populates="document",
        cascade="all, delete-orphan",
        passive_deletes=True,
        order_by="ProcessingHistory.started_at",
    )
    spreadsheet_rows: Mapped[list[SpreadsheetRow]] = relationship(
        back_populates="document",
        cascade="all, delete-orphan",
        passive_deletes=True,
        order_by="(SpreadsheetRow.sheet_index, SpreadsheetRow.row_number)",
    )

    __table_args__ = (
        # Same bytes uploaded twice -> one document (deduplication).
        UniqueConstraint("file_hash"),
        UniqueConstraint("stored_filename"),
        CheckConstraint("file_size > 0", name="file_size_positive"),
        CheckConstraint("file_hash ~ '^[0-9a-f]{64}$'", name="file_hash_sha256_hex"),
        CheckConstraint("page_count IS NULL OR page_count >= 0", name="page_count_non_negative"),
        CheckConstraint("processing_attempts >= 0", name="processing_attempts_non_negative"),
        # Dashboard listing: filter by status, newest first.
        Index("ix_documents_processing_status_uploaded_at", "processing_status", "uploaded_at"),
        Index("ix_documents_uploaded_at", "uploaded_at"),
    )

    def __repr__(self) -> str:
        return f"<Document {self.id} {self.file_type} {self.processing_status}>"
