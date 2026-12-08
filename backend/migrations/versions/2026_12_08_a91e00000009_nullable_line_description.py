"""Allow missing invoice line descriptions without fabricated placeholders."""
from alembic import op
import sqlalchemy as sa

revision = "a91e00000009"
down_revision = "7dfcf9efb0f2"
branch_labels = None
depends_on = None


def upgrade():
    op.alter_column("invoice_line_items", "description", existing_type=sa.Text(), nullable=True)


def downgrade():
    # Refuse to silently replace missing descriptions on downgrade.
    op.alter_column("invoice_line_items", "description", existing_type=sa.Text(), nullable=False)
