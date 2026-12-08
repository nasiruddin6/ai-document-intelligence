"""Preserve up to four currency decimals without reducing integer capacity."""
from alembic import op
import sqlalchemy as sa

revision = "b10000000010"
down_revision = "a91e00000009"
branch_labels = None
depends_on = None

COLUMNS = {"invoices": ("subtotal", "tax", "total"),
           "invoice_line_items": ("tax", "line_total")}


def upgrade():
    for table, columns in COLUMNS.items():
        for column in columns:
            op.alter_column(table, column, existing_type=sa.Numeric(18, 2),
                            type_=sa.Numeric(20, 4))


def downgrade():
    # Refuse lossy rounding of extracted values.
    connection = op.get_bind()
    for table, columns in COLUMNS.items():
        for column in columns:
            if connection.execute(sa.text(
                f"SELECT EXISTS (SELECT 1 FROM {table} WHERE {column} <> round({column}, 2))"
            )).scalar():
                raise ValueError("Cannot downgrade money precision without losing values")
    for table, columns in COLUMNS.items():
        for column in columns:
            op.alter_column(table, column, existing_type=sa.Numeric(20, 4),
                            type_=sa.Numeric(18, 2))
