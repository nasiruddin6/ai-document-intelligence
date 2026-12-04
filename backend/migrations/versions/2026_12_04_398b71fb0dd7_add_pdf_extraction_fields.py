"""Add PDF extraction fields.

* documents.page_count, documents.file_metadata (JSONB): filled by text
  extraction (PDF metadata, content profile, page tallies).
* extracted_texts.page_kind: text | empty | needs_ocr | failed. Existing rows
  default to 'text'. A partial index serves the OCR work queue.

The page_kind CHECK constraint comes with the column (sa.Enum with
create_constraint=True). Alembic does not autogenerate table-level CHECK
constraints on existing tables, so ck_documents_page_count_non_negative is
created explicitly.

Revision ID: 398b71fb0dd7
Revises: ee91c3292a05
Create Date: 2026-12-04 20:22:54.936166+00:00
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

# revision identifiers, used by Alembic.
revision: str = "398b71fb0dd7"
down_revision: str | Sequence[str] | None = "ee91c3292a05"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column("documents", sa.Column("page_count", sa.Integer(), nullable=True))
    op.add_column(
        "documents",
        sa.Column("file_metadata", postgresql.JSONB(astext_type=sa.Text()), nullable=True),
    )
    op.add_column(
        "extracted_texts",
        sa.Column(
            "page_kind",
            sa.Enum(
                "text",
                "empty",
                "needs_ocr",
                "failed",
                name="page_kind",
                native_enum=False,
                create_constraint=True,
            ),
            server_default="text",
            nullable=False,
            comment="text | empty | needs_ocr | failed",
        ),
    )
    op.create_check_constraint(
        op.f("ck_documents_page_count_non_negative"),
        "documents",
        "page_count IS NULL OR page_count >= 0",
    )
    op.create_index(
        "ix_extracted_texts_needs_ocr",
        "extracted_texts",
        ["document_id", "page_number"],
        unique=False,
        postgresql_where=sa.text("page_kind = 'needs_ocr'"),
    )


def downgrade() -> None:
    op.drop_index(
        "ix_extracted_texts_needs_ocr",
        table_name="extracted_texts",
        postgresql_where=sa.text("page_kind = 'needs_ocr'"),
    )
    op.drop_constraint(op.f("ck_documents_page_count_non_negative"), "documents", type_="check")
    op.drop_column("extracted_texts", "page_kind")
    op.drop_column("documents", "file_metadata")
    op.drop_column("documents", "page_count")
