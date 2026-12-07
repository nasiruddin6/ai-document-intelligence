"""Add spreadsheet_rows: normalised rows extracted from XLSX/XLS/CSV.

One row per data row of a sheet (cells as JSONB, keyed by column). The
unique (document_id, sheet_index, row_number) also serves document lookups.
Additive only: no existing table or row is changed.

Revision ID: 02d92312381a
Revises: 398b71fb0dd7
Create Date: 2026-12-06 15:29:27.410118+00:00
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

# revision identifiers, used by Alembic.
revision: str = "02d92312381a"
down_revision: str | Sequence[str] | None = "398b71fb0dd7"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "spreadsheet_rows",
        sa.Column("id", sa.Uuid(), server_default=sa.text("gen_random_uuid()"), nullable=False),
        sa.Column("document_id", sa.Uuid(), nullable=False),
        sa.Column("sheet_index", sa.Integer(), nullable=False, comment="1-based sheet position"),
        sa.Column(
            "sheet_name",
            sa.String(length=255),
            nullable=False,
            comment="Sheet name as in the workbook",
        ),
        sa.Column(
            "row_number", sa.Integer(), nullable=False, comment="1-based row in the original sheet"
        ),
        sa.Column("cells", postgresql.JSONB(astext_type=sa.Text()), nullable=False),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.CheckConstraint("row_number >= 1", name=op.f("ck_spreadsheet_rows_row_number_positive")),
        sa.CheckConstraint(
            "sheet_index >= 1", name=op.f("ck_spreadsheet_rows_sheet_index_positive")
        ),
        sa.ForeignKeyConstraint(
            ["document_id"],
            ["documents.id"],
            name=op.f("fk_spreadsheet_rows_document_id_documents"),
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_spreadsheet_rows")),
        sa.UniqueConstraint(
            "document_id",
            "sheet_index",
            "row_number",
            name=op.f("uq_spreadsheet_rows_document_id_sheet_index_row_number"),
        ),
    )


def downgrade() -> None:
    op.drop_table("spreadsheet_rows")
