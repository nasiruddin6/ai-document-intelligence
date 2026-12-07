"""SpreadsheetRow: one normalised data row of a spreadsheet sheet."""

from __future__ import annotations

import uuid
from typing import TYPE_CHECKING, Any

from sqlalchemy import CheckConstraint, ForeignKey, Integer, String, UniqueConstraint
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.db.base import Base, CreatedAtMixin, UUIDPrimaryKeyMixin

if TYPE_CHECKING:
    from app.models.document import Document


class SpreadsheetRow(UUIDPrimaryKeyMixin, CreatedAtMixin, Base):
    """Structured content of a spreadsheet, row by row.

    ``cells`` maps column keys to normalised values: numbers, ISO dates,
    booleans, text, or null for missing. The keys and column types are
    described in ``documents.file_metadata["spreadsheet"]["sheets"][i]["columns"]``.
    ``row_number`` is the row in the original file, so a reviewer can find it.
    Re-extraction replaces all rows of the document.
    """

    __tablename__ = "spreadsheet_rows"

    document_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("documents.id", ondelete="CASCADE"))
    sheet_index: Mapped[int] = mapped_column(Integer, comment="1-based sheet position")
    sheet_name: Mapped[str] = mapped_column(String(255), comment="Sheet name as in the workbook")
    row_number: Mapped[int] = mapped_column(Integer, comment="1-based row in the original sheet")
    cells: Mapped[dict[str, Any]] = mapped_column(JSONB)

    document: Mapped[Document] = relationship(back_populates="spreadsheet_rows")

    __table_args__ = (
        # Also the index for document_id lookups and ordered reads per sheet.
        UniqueConstraint("document_id", "sheet_index", "row_number"),
        CheckConstraint("sheet_index >= 1", name="sheet_index_positive"),
        CheckConstraint("row_number >= 1", name="row_number_positive"),
    )

    def __repr__(self) -> str:
        return (
            f"<SpreadsheetRow doc={self.document_id} sheet={self.sheet_index} "
            f"row={self.row_number}>"
        )
